"""SQLite 持久层（WAL）。

表结构遵循 SPEC §5（v2.0 原样，不增列不减列）：
project_registry / chat_binding / inbound_queue / sync_meta。

SPEC v2.1 增补新增三张表（不改动上面四张表的 DDL）：
tenant / access_policy / write_audit。

SPEC v2.3 增补：tenant 追加 feishu_app_secret 列；project_registry /
chat_binding / inbound_queue 追加 tenant_id 列（默认 'default'）；
新增 people 表。v2.0 四表冻结纪律保持（只追加、不改既有列语义）。
迁移幂等：启动时按 PRAGMA table_info 补列。
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS project_registry (
    project_id        TEXT NOT NULL,
    display_name      TEXT NOT NULL,
    space_id          TEXT NOT NULL,
    base_app_token    TEXT NOT NULL,
    registry_table_id TEXT NOT NULL,
    metric_table_id   TEXT NOT NULL,
    review_table_id   TEXT,
    project_chat_id   TEXT,
    status            TEXT NOT NULL DEFAULT 'active',
    synced_at         TEXT NOT NULL DEFAULT (datetime('now')),
    tenant_id         TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (tenant_id, project_id)
);

CREATE TABLE IF NOT EXISTS chat_binding (
    chat_id     TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL,
    tenant_id   TEXT NOT NULL DEFAULT 'default',
    bound_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS inbound_queue (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id   TEXT NOT NULL UNIQUE,
    chat_id      TEXT NOT NULL,
    project_id   TEXT,
    sender_id    TEXT,
    content      TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',
    retry_count  INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    locked_at    TEXT,
    tenant_id    TEXT NOT NULL DEFAULT 'default'
);

CREATE INDEX IF NOT EXISTS idx_queue_project_status
    ON inbound_queue(project_id, status);

CREATE TABLE IF NOT EXISTS sync_meta (
    key        TEXT PRIMARY KEY,
    value      TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ---------- SPEC v2.1 增补：新增三张表，原四表 DDL 不变 ----------

CREATE TABLE IF NOT EXISTS tenant (
    tenant_id            TEXT PRIMARY KEY,
    name                 TEXT NOT NULL DEFAULT '',
    feishu_app_id        TEXT NOT NULL DEFAULT '',
    feishu_app_secret    TEXT NOT NULL DEFAULT '',
    registry_app_token   TEXT NOT NULL DEFAULT '',
    registry_table_id    TEXT NOT NULL DEFAULT '',
    status               TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS access_policy (
    key_id         TEXT PRIMARY KEY,
    tenant_id      TEXT NOT NULL DEFAULT 'default',
    key_sha256     TEXT NOT NULL DEFAULT '',
    projects       TEXT NOT NULL DEFAULT '[]',
    read_roles     TEXT NOT NULL DEFAULT '[]',
    write_roles    TEXT NOT NULL DEFAULT '[]',
    disabled       INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS write_audit (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT NOT NULL DEFAULT (datetime('now')),
    key_id       TEXT NOT NULL DEFAULT '',
    tenant_id    TEXT NOT NULL DEFAULT 'default',
    project_id   TEXT NOT NULL DEFAULT '',
    table_role   TEXT NOT NULL DEFAULT '',
    action       TEXT NOT NULL DEFAULT '',
    record_id    TEXT NOT NULL DEFAULT '',
    result       TEXT NOT NULL DEFAULT '',
    error_code   TEXT NOT NULL DEFAULT '',
    duration_ms  INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_write_audit_project
    ON write_audit(project_id, ts);

CREATE INDEX IF NOT EXISTS idx_write_audit_key
    ON write_audit(key_id, ts);

-- ---------- SPEC v2.3 增补：sender 白名单（D3） ----------

CREATE TABLE IF NOT EXISTS people (
    sender_open_id TEXT PRIMARY KEY,
    tenant_id      TEXT NOT NULL DEFAULT 'default',
    projects       TEXT NOT NULL DEFAULT '[]',
    role           TEXT NOT NULL DEFAULT 'member',
    status         TEXT NOT NULL DEFAULT 'active',
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

#: SPEC v2.3 增补：对既有表的追加列迁移（幂等，PRAGMA table_info 检查）
COLUMN_MIGRATIONS = (
    ("tenant", "feishu_app_secret", "TEXT NOT NULL DEFAULT ''"),
    ("project_registry", "tenant_id", "TEXT NOT NULL DEFAULT 'default'"),
    ("chat_binding", "tenant_id", "TEXT NOT NULL DEFAULT 'default'"),
    ("inbound_queue", "tenant_id", "TEXT NOT NULL DEFAULT 'default'"),
)

SYNC_KEY_LAST_AT = "registry_last_sync_at"
SYNC_KEY_LAST_STATUS = "registry_last_sync_status"
SYNC_KEY_COUNT = "registry_last_sync_count"


def utc_now() -> str:
    """ISO-8601 UTC（毫秒精度），用于工具返回体里的时间戳。"""
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


class Database:
    """线程安全的 SQLite 包装：单连接 + 互斥锁 + WAL。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        if str(self.path) != ":memory:":
            parent = self.path.parent
            if str(parent):
                parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # isolation_level=None -> autocommit：写操作即时落盘；
        # 需要原子性时由 transaction() 显式 BEGIN IMMEDIATE / COMMIT 控制。
        self._conn = sqlite3.connect(
            str(self.path), timeout=10.0, check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=10000")
            self._conn.executescript(SCHEMA)
            self._migrate_columns()

    def _migrate_columns(self) -> None:
        """SPEC v2.3：对既有表幂等追加列（旧库升级路径）。"""
        for table, column, ddl in COLUMN_MIGRATIONS:
            cols = {row["name"] for row in self._conn.execute(
                "PRAGMA table_info(%s)" % table
            ).fetchall()}
            if column not in cols:
                self._conn.execute(
                    "ALTER TABLE %s ADD COLUMN %s %s" % (table, column, ddl)
                )
        self._migrate_registry_composite_pk()

    def _migrate_registry_composite_pk(self) -> None:
        """SPEC v2.4：project_registry 主键改复合 (tenant_id, project_id)。

        SQLite 不能 ALTER 改主键：新建复合主键表 → 拷贝 → 删旧 → 改名。
        幂等：pk 已是两列时直接返回。须在最后执行（依赖 v2.3 的 tenant_id 列）。
        """
        info = self._conn.execute(
            "PRAGMA table_info(project_registry)"
        ).fetchall()
        pk_cols = [row["name"] for row in sorted(info, key=lambda r: r["pk"]) if row["pk"]]
        if pk_cols == ["tenant_id", "project_id"]:
            return
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS project_registry_v24 (
                project_id        TEXT NOT NULL,
                display_name      TEXT NOT NULL,
                space_id          TEXT NOT NULL,
                base_app_token    TEXT NOT NULL,
                registry_table_id TEXT NOT NULL,
                metric_table_id   TEXT NOT NULL,
                review_table_id   TEXT,
                project_chat_id   TEXT,
                status            TEXT NOT NULL DEFAULT 'active',
                synced_at         TEXT NOT NULL DEFAULT (datetime('now')),
                tenant_id         TEXT NOT NULL DEFAULT 'default',
                PRIMARY KEY (tenant_id, project_id)
            );
            INSERT OR IGNORE INTO project_registry_v24(
                project_id, display_name, space_id, base_app_token,
                registry_table_id, metric_table_id, review_table_id,
                project_chat_id, status, synced_at, tenant_id)
            SELECT project_id, display_name, space_id, base_app_token,
                   registry_table_id, metric_table_id, review_table_id,
                   project_chat_id, status, synced_at, tenant_id
            FROM project_registry;
            DROP TABLE project_registry;
            ALTER TABLE project_registry_v24 RENAME TO project_registry;
            """
        )

    @contextmanager
    def cursor(self):
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
            finally:
                cur.close()

    @contextmanager
    def transaction(self):
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, tuple(params))

    def query(self, sql: str, params: Iterable[Any] = ()) -> List[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, tuple(params)).fetchall())

    def query_one(self, sql: str, params: Iterable[Any] = ()) -> Optional[sqlite3.Row]:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- sync_meta ------------------------------------------------------
    def set_meta(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO sync_meta(key, value, updated_at) VALUES(?,?,datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=datetime('now')",
            (key, value),
        )

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.query_one("SELECT value FROM sync_meta WHERE key=?", (key,))
        return row["value"] if row else default

    # -- write_audit（SPEC v2.1 增补）---------------------------------
    def insert_write_audit(
        self,
        key_id: str = "",
        tenant_id: str = "default",
        project_id: str = "",
        table_role: str = "",
        action: str = "",
        record_id: str = "",
        result: str = "",
        error_code: str = "",
        duration_ms: int = 0,
    ) -> int:
        """落一行写审计。只记元数据，不记字段值。"""
        cursor = self.execute(
            "INSERT INTO write_audit("
            "ts, key_id, tenant_id, project_id, table_role, action,"
            " record_id, result, error_code, duration_ms)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                utc_now(),
                key_id,
                tenant_id,
                project_id,
                table_role,
                action,
                record_id,
                result,
                error_code,
                int(duration_ms),
            ),
        )
        return int(cursor.lastrowid or 0)
