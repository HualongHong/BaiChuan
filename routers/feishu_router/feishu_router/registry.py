"""项目注册表同步（SPEC §4.2 / §4.5 / §8）。

事实源是飞书「项目注册表」多维表格；本地 SQLite 只是缓存。
- 全量同步，分页 500 条/页；
- 单条记录解析失败 -> 跳过该条并 WARNING，不中断整批；
- 飞书侧已不存在但本地仍 active 的项目 -> status 置为 archived（不删除）；
- 同步失败 -> 继续用本地缓存并 WARNING；缓存为空时由上层返回 REGISTRY_UNAVAILABLE。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .db import (
    SYNC_KEY_COUNT,
    SYNC_KEY_LAST_AT,
    SYNC_KEY_LAST_STATUS,
    Database,
)
from .logs import StructuredLogger
from .models import STATUS_ACTIVE, STATUS_ARCHIVED, Project

PAGE_SIZE = 500

#: 必填字段（SPEC §8.2；v2.3 反馈③拆分）：project_id/space_id 恒必填，
#: 三个 Base 表字段在 mode=wiki_only 时允许缺失（纯 wiki 项目）。
REQUIRED_FIELDS = (
    "project_id",
    "space_id",
)
ON_DEMAND_FIELDS = (
    "base_app_token",
    "registry_table_id",
    "metric_table_id",
)

_FIELD_ALIASES: Dict[str, str] = {
    "projectid": "project_id",
    "项目id": "project_id",
    "项目编号": "project_id",
    "项目标识": "project_id",
    "displayname": "display_name",
    "项目名称": "display_name",
    "名称": "display_name",
    "name": "display_name",
    "spaceid": "space_id",
    "空间id": "space_id",
    "知识空间id": "space_id",
    "baseapptoken": "base_app_token",
    "apptoken": "base_app_token",
    "basetoken": "base_app_token",
    "多维表格token": "base_app_token",
    "registrytableid": "registry_table_id",
    "tableartifactregistry": "registry_table_id",
    "artifactregistry": "registry_table_id",
    "artifactregistry表id": "registry_table_id",
    "产物登记表": "registry_table_id",
    "metrictableid": "metric_table_id",
    "tablemetriclong": "metric_table_id",
    "metriclong": "metric_table_id",
    "metriclong表id": "metric_table_id",
    "指标长表": "metric_table_id",
    "reviewtableid": "review_table_id",
    "tablereviewtable": "review_table_id",
    "reviewtable": "review_table_id",
    "reviewtable表id": "review_table_id",
    "评审表": "review_table_id",
    "projectchatid": "project_chat_id",
    "项目群": "project_chat_id",
    "项目群chatid": "project_chat_id",
    "status": "status",
    "状态": "status",
    "项目状态": "status",
    "mode": "mode",
    "模式": "mode",
}


def _normalize_key(key: str) -> str:
    return "".join(
        ch for ch in str(key).lower() if ch.isalnum() or "\u4e00" <= ch <= "\u9fff"
    )


def _scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        for item in value:
            text = _scalar(item)
            if text:
                return text
        return ""
    if isinstance(value, dict):
        for key in ("text", "name", "id", "value", "app_token", "table_id"):
            if key in value:
                text = _scalar(value[key])
                if text:
                    return text
        return ""
    return str(value)


@dataclass
class SyncResult:
    ok: bool
    count: int = 0
    skipped: int = 0
    archived: int = 0
    error: str = ""


class Registry:
    def __init__(
        self,
        db: Database,
        rest: Any,
        config: Any,
        logger: StructuredLogger,
    ) -> None:
        self._db = db
        self._rest = rest
        self._config = config
        self._log = logger
        self._last_ok = True
        self._last_error = ""

    @property
    def rest(self) -> Any:
        return self._rest

    @property
    def last_ok(self) -> bool:
        return self._last_ok

    @property
    def last_error(self) -> str:
        return self._last_error

    # -- 同步 -----------------------------------------------------------
    def sync(self) -> SyncResult:
        """默认 tenant 的一次全量同步（兼容 v2.2 调用路径）。"""
        return self.sync_for(
            self._config.registry_app_token,
            self._config.registry_table_id,
            "default",
            self._rest,
        )

    def sync_all(self, tenants: List[Dict[str, Any]], rest_pool: Any) -> List[SyncResult]:
        """SPEC v2.3（D4 两级注册表）：所有 active tenant 各拉各的注册表。

        项目级注册表 = tenant 行的 registry_app_token/table_id；
        汇总级注册表 = default tenant（v2.3 起同样落 tenant 表）。
        """
        results: List[SyncResult] = []
        for tenant in tenants:
            tenant_id = str(tenant.get("tenant_id") or "default")
            try:
                rest = rest_pool.for_tenant(tenant_id)
            except Exception as exc:
                self._log.warning(
                    "registry_tenant_skipped", tenant_id=tenant_id, reason=str(exc)
                )
                results.append(SyncResult(ok=False, error=str(exc)))
                continue
            results.append(self.sync_for(
                str(tenant.get("registry_app_token") or self._config.registry_app_token),
                str(tenant.get("registry_table_id") or self._config.registry_table_id),
                tenant_id,
                rest,
            ))
        return results

    def sync_for(
        self, app_token: str, table_id: str, tenant_id: str, rest: Any
    ) -> SyncResult:
        """单 tenant 全量同步。失败不抛异常，按 SPEC §4.5 降级。"""
        try:
            records = list(
                rest.list_records(app_token, table_id, page_size=PAGE_SIZE)
            )
        except Exception as exc:
            self._last_ok = False
            self._last_error = str(exc)
            self._db.set_meta(SYNC_KEY_LAST_STATUS, "failed")
            self._log.warning("registry_sync_failed", tenant=tenant_id, reason=str(exc))
            return SyncResult(ok=False, error=str(exc))

        projects: List[Project] = []
        skipped = 0
        seen_ids = set()
        duplicates = []
        for record in records:
            project = self._to_project(record)
            if project is None:
                skipped += 1
                continue
            if project.project_id in seen_ids:
                # SPEC v2.4：同租户批次内重复声明即报错，不静默合并
                duplicates.append(project.project_id)
                continue
            seen_ids.add(project.project_id)
            project.tenant_id = tenant_id
            projects.append(project)
        if duplicates:
            error = "租户 %s 的注册表存在重复 project_id: %s" % (
                tenant_id, ",".join(sorted(duplicates)))
            self._last_ok = False
            self._last_error = error
            self._db.set_meta(SYNC_KEY_LAST_STATUS, "failed")
            self._log.warning(
                "registry_duplicate_project", tenant=tenant_id,
                projects=",".join(sorted(duplicates)),
            )
            return SyncResult(ok=False, error=error)

        remote_ids = {p.project_id for p in projects}
        archived = 0
        with self._db.transaction() as conn:
            for project in projects:
                # SPEC v2.4：复合主键 upsert——跨租户同 project_id 两行并存，
                # 不再 INSERT OR REPLACE 整行覆盖（行归属漂移的根因）
                conn.execute(
                    "INSERT INTO project_registry("
                    "project_id, display_name, space_id, base_app_token, registry_table_id,"
                    " metric_table_id, review_table_id, project_chat_id, status, synced_at,"
                    " tenant_id)"
                    " VALUES(?,?,?,?,?,?,?,?,?,datetime('now'),?)"
                    " ON CONFLICT(tenant_id, project_id) DO UPDATE SET"
                    " display_name=excluded.display_name,"
                    " space_id=excluded.space_id,"
                    " base_app_token=excluded.base_app_token,"
                    " registry_table_id=excluded.registry_table_id,"
                    " metric_table_id=excluded.metric_table_id,"
                    " review_table_id=excluded.review_table_id,"
                    " project_chat_id=excluded.project_chat_id,"
                    " status=excluded.status,"
                    " synced_at=datetime('now')",
                    (
                        project.project_id,
                        project.display_name,
                        project.space_id,
                        project.base_app_token,
                        project.registry_table_id,
                        project.metric_table_id,
                        project.review_table_id,
                        project.project_chat_id,
                        project.status,
                        tenant_id,
                    ),
                )
            stale = conn.execute(
                "SELECT project_id FROM project_registry WHERE status=? AND tenant_id=?",
                (STATUS_ACTIVE, tenant_id),
            ).fetchall()
            for row in stale:
                if row["project_id"] in remote_ids:
                    continue
                conn.execute(
                    "UPDATE project_registry SET status=? WHERE project_id=? AND tenant_id=?",
                    (STATUS_ARCHIVED, row["project_id"], tenant_id),
                )
                archived += 1
                # SPEC v2.4 §4：归档动作留痕（只记元数据，不新增表）
                self._db.insert_write_audit(
                    tenant_id=tenant_id,
                    project_id=row["project_id"],
                    table_role="registry",
                    action="registry_archive",
                    result="ok",
                )

        self._last_ok = True
        self._last_error = ""
        self._db.set_meta(SYNC_KEY_LAST_AT, _now())
        self._db.set_meta(SYNC_KEY_LAST_STATUS, "ok")
        self._db.set_meta(SYNC_KEY_COUNT, str(len(projects)))
        self._log.info(
            "registry_synced",
            tenant=tenant_id,
            projects=len(projects),
            skipped=skipped,
            archived=archived,
        )
        return SyncResult(
            ok=True, count=len(projects), skipped=skipped, archived=archived
        )

    # -- 读取 -----------------------------------------------------------
    def get_project(self, project_id: str, tenant_id: str = "") -> Optional[Project]:
        """按 project_id 取项目；SPEC v2.4 起可带 tenant 过滤（服务层必传）。

        tenant_id 为空 = 旧行为（不过滤，default 行优先）——供既有测试与
        运维脚本；多租户并存时不过滤的读取是歧义的，调用方应显式传 tenant。
        """
        if tenant_id:
            row = self._db.query_one(
                "SELECT * FROM project_registry WHERE project_id=? AND tenant_id=?",
                (project_id, tenant_id),
            )
        else:
            row = self._db.query_one(
                "SELECT * FROM project_registry WHERE project_id=?"
                " ORDER BY CASE WHEN tenant_id='default' THEN 0 ELSE 1 END LIMIT 1",
                (project_id,),
            )
        return Project.from_row(row) if row else None

    def list_projects(self, status: str = STATUS_ACTIVE,
                      tenant_id: str = "") -> List[Project]:
        status = (status or STATUS_ACTIVE).strip().lower()
        clauses = []
        params: List[str] = []
        if status != "all":
            clauses.append("status=?")
            params.append(status)
        if tenant_id:
            clauses.append("tenant_id=?")
            params.append(tenant_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._db.query(
            "SELECT * FROM project_registry%s ORDER BY project_id" % where, params
        )
        return [Project.from_row(row) for row in rows]

    def has_any_project(self) -> bool:
        row = self._db.query_one("SELECT COUNT(*) AS n FROM project_registry")
        return bool(row and row["n"])

    # -- 记录 -> 项目 ---------------------------------------------------
    def _to_project(self, record: Dict[str, Any]) -> Optional[Project]:
        raw_fields = record.get("fields") or {}
        mapped: Dict[str, str] = {}
        for key, value in raw_fields.items():
            canonical = _FIELD_ALIASES.get(_normalize_key(key))
            if canonical and canonical not in mapped:
                mapped[canonical] = _scalar(value)

        missing = [f for f in REQUIRED_FIELDS if not mapped.get(f)]
        mode = (mapped.get("mode") or "").strip().lower()
        if mode != "wiki_only":
            # 反馈③：未显式声明 wiki_only 的项目保持旧行为（Base 三字段必填）
            missing += [f for f in ON_DEMAND_FIELDS if not mapped.get(f)]
        if missing:
            self._log.warning(
                "registry_record_skipped",
                project_id=mapped.get("project_id", ""),
                reason="缺少必填字段: %s" % ",".join(missing),
            )
            return None

        status = (mapped.get("status") or STATUS_ACTIVE).strip().lower()
        if status not in (STATUS_ACTIVE, STATUS_ARCHIVED):
            status = STATUS_ACTIVE
        return Project(
            project_id=mapped["project_id"],
            display_name=mapped.get("display_name", ""),
            space_id=mapped["space_id"],
            base_app_token=mapped.get("base_app_token", ""),
            registry_table_id=mapped.get("registry_table_id", ""),
            metric_table_id=mapped.get("metric_table_id", ""),
            review_table_id=mapped.get("review_table_id", ""),
            project_chat_id=mapped.get("project_chat_id", ""),
            status=status,
        )


def _now() -> str:
    from .db import utc_now

    return utc_now()
