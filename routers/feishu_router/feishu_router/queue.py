"""入站消息队列（SPEC §5.3 / §7.2 / §7.4）。

- message_id 的 UNIQUE 约束是去重的第二道防线（第一道是内存 LRU）；
- 入队时按 chat_binding 解析 project_id；无绑定则 project_id 为 NULL，
  这类消息不会被任何 get_pending_messages 返回；
- get_pending_messages 原子领取：SELECT ... ORDER BY id ASC + UPDATE ... WHERE status='pending'；
- update_message_status 只接受 done / failed；置 failed 时 retry_count 加 1。
"""

from __future__ import annotations

from collections import OrderedDict
from typing import List, Optional, Sequence

from .db import Database
from .errors import INVALID_STATUS, RouterError
from .logs import StructuredLogger
from .models import PendingMessage

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_DONE = "done"
STATUS_FAILED = "failed"

#: update_message_status 只接受这两个终态（SPEC §7.4）
TERMINAL_STATUSES = (STATUS_DONE, STATUS_FAILED)

#: 允许被 update_message_status 改写的来源状态
UPDATABLE_FROM = (STATUS_PENDING, STATUS_PROCESSING)

LIMIT_DEFAULT = 10
LIMIT_MAX = 50

LRU_CAPACITY = 4096


class MessageQueue:
    def __init__(self, db: Database, logger: StructuredLogger) -> None:
        self._db = db
        self._log = logger
        self._seen: "OrderedDict[str, None]" = OrderedDict()

    # -- LRU 去重 -------------------------------------------------------
    def seen(self, message_id: str) -> bool:
        if message_id in self._seen:
            self._seen.move_to_end(message_id)
            return True
        return False

    def remember(self, message_id: str) -> None:
        self._seen[message_id] = None
        self._seen.move_to_end(message_id)
        while len(self._seen) > LRU_CAPACITY:
            self._seen.popitem(last=False)

    # -- 绑定查询（本地库，不触外部 API）--------------------------------
    def project_for_chat(self, chat_id: str) -> Optional[str]:
        row = self._db.query_one(
            "SELECT project_id FROM chat_binding WHERE chat_id=?", (chat_id,)
        )
        return row["project_id"] if row else None

    def binding_for_chat(self, chat_id: str) -> tuple:
        """SPEC v2.3：返回 (project_id, tenant_id)；无绑定 (None, 'default')。"""
        row = self._db.query_one(
            "SELECT project_id, tenant_id FROM chat_binding WHERE chat_id=?", (chat_id,)
        )
        if row is None:
            return None, "default"
        return row["project_id"], (row["tenant_id"] or "default")

    # -- 入队 -----------------------------------------------------------
    def enqueue(
        self,
        message_id: str,
        chat_id: str,
        content: str,
        sender_id: Optional[str] = None,
        project_id: Optional[str] = None,
        tenant_id: str = "default",
    ) -> bool:
        """返回 True 表示真正入队；命中 UNIQUE 约束则静默跳过。"""
        if not message_id:
            return False
        if self.seen(message_id):
            return False
        cursor = self._db.execute(
            "INSERT OR IGNORE INTO inbound_queue("
            "message_id, chat_id, project_id, sender_id, content, status, tenant_id)"
            " VALUES(?,?,?,?,?,?,?)",
            (message_id, chat_id, project_id, sender_id, content, STATUS_PENDING,
             tenant_id or "default"),
        )
        inserted = cursor.rowcount > 0
        if inserted:
            self.remember(message_id)
        return inserted

    # -- 领取待处理 -----------------------------------------------------
    def get_pending(
        self, project_id: str, limit: int = LIMIT_DEFAULT
    ) -> List[PendingMessage]:
        limit = max(1, min(int(limit), LIMIT_MAX))
        with self._db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM inbound_queue WHERE project_id=? AND status=?"
                " ORDER BY id ASC LIMIT ?",
                (project_id, STATUS_PENDING, limit),
            ).fetchall()
            ids = [row["id"] for row in rows]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                conn.execute(
                    "UPDATE inbound_queue SET status=?, locked_at=datetime('now')"
                    " WHERE id IN (%s) AND status=?" % placeholders,
                    [STATUS_PROCESSING] + ids + [STATUS_PENDING],
                )
        return [PendingMessage.from_row(row) for row in rows]

    # -- 状态更新 -------------------------------------------------------
    def update_status(self, message_ids: Sequence[str], status: str) -> List[PendingMessage]:
        target = (status or "").strip().lower()
        if target not in TERMINAL_STATUSES:
            raise RouterError(
                INVALID_STATUS,
                "非法状态 %r，只接受 %s" % (status, " / ".join(TERMINAL_STATUSES)),
            )
        updated: List[PendingMessage] = []
        for message_id in message_ids:
            row = self._db.query_one(
                "SELECT * FROM inbound_queue WHERE message_id=?", (message_id,)
            )
            if row is None:
                raise RouterError(
                    INVALID_STATUS, "消息 %s 不在队列中，无法更新状态" % message_id
                )
            current = row["status"] or STATUS_PENDING
            if current not in UPDATABLE_FROM:
                raise RouterError(
                    INVALID_STATUS,
                    "不允许的状态跃迁：%s -> %s" % (current, target),
                )
            if target == STATUS_FAILED:
                self._db.execute(
                    "UPDATE inbound_queue SET status=?, retry_count=retry_count+1"
                    " WHERE message_id=?",
                    (target, message_id),
                )
            else:
                self._db.execute(
                    "UPDATE inbound_queue SET status=? WHERE message_id=?",
                    (target, message_id),
                )
            fresh = self._db.query_one(
                "SELECT * FROM inbound_queue WHERE message_id=?", (message_id,)
            )
            updated.append(PendingMessage.from_row(fresh))
        return updated

    # -- 绑定后回填 -----------------------------------------------------
    def backfill_project(self, chat_id: str, project_id: str) -> int:
        cursor = self._db.execute(
            "UPDATE inbound_queue SET project_id=? WHERE chat_id=? AND project_id IS NULL",
            (project_id, chat_id),
        )
        return cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
