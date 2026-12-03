"""业务层：9 个工具的实现（SPEC §7 + SPEC v2.1 增补 §4）。

返回体是**扁平**的：成功含 "ok": true 与业务字段，失败含 "ok": false 与 error{code,message}；
不向 MCP 框架抛未捕获异常。

v2.1 的数据层隔离：
    * 数据层真实标识（base_app_token / table_id）**永不**外泄，只给不透明 ref 句柄；
    * 每个工具调用先解析 principal，再过 ACL 闸门（身份 → 租户 → 项目 → 能力 → 角色 → 字段）；
    * 越权统一返回 ACCESS_DENIED，且与「项目不存在」**不可区分**。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .acl import AccessController, Principal
from .anchors import AnchorValidator
from .db import Database, utc_now
from .errors import (
    ACCESS_DENIED,
    ANCHOR_VALIDATION_FAILED,
    BINDING_CONFLICT,
    DB_ERROR,
    INVALID_STATUS,
    PROJECT_ARCHIVED,
    PROJECT_NOT_FOUND,
    REGISTRY_UNAVAILABLE,
    RouterError,
    fail,
)
from .handles import project_refs, resolve_role
from .logs import StructuredLogger
from .models import ROLE_METRIC_LONG, TABLE_ROLES, WIKI_ROLE, Project
from .queue import MessageQueue
from .registry import Registry

#: 受控写入纪律（SPEC v2.1 增补 §5）
BATCH_MAX = 200
BATCH_INTERVAL_SECONDS = 0.5

#: 受控读的分页
PAGE_SIZE_DEFAULT = 50
PAGE_SIZE_MAX = 500

#: v2.2：wiki/docx 写上限（SPEC v2.2 §3.3）
DOCS_LINE_MAX = 500

#: 上游报错里表示「记录不存在」的关键词 -> INVALID_STATUS
_NOT_FOUND_HINTS = ("not found", "not exist", "不存在", "找不到")


class BackfillScheduler:
    """绑定后的 project_id 回填：异步执行，不阻塞工具返回（SPEC §7.3）。

    有事件循环时用 asyncio 任务，否则退回守护线程（单元测试场景）。
    """

    def __init__(self, queue: MessageQueue, logger: StructuredLogger) -> None:
        self._queue = queue
        self._log = logger
        self._lock = threading.Lock()
        self._jobs: List[Any] = []

    def schedule(self, chat_id: str, project_id: str) -> None:
        with self._lock:
            self._jobs.append((chat_id, project_id))
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            thread = threading.Thread(
                target=self._apply, args=(chat_id, project_id), daemon=True
            )
            thread.start()
            return
        loop.create_task(self._apply_async(chat_id, project_id))

    async def _apply_async(self, chat_id: str, project_id: str) -> None:
        await asyncio.to_thread(self._apply, chat_id, project_id)

    def _apply(self, chat_id: str, project_id: str) -> None:
        try:
            count = self._queue.backfill_project(chat_id, project_id)
            self._log.info(
                "binding_backfilled",
                chat_id=chat_id,
                project_id=project_id,
                messages=count,
            )
        except Exception as exc:
            self._log.warning(
                "binding_backfill_failed",
                chat_id=chat_id,
                project_id=project_id,
                reason=str(exc),
            )


class RouterService:
    def __init__(
        self,
        db: Database,
        registry: Registry,
        anchors: AnchorValidator,
        queue: MessageQueue,
        config: Any,
        logger: StructuredLogger,
        backfill: Optional[BackfillScheduler] = None,
        acl: Optional[AccessController] = None,
        rest_pool: Any = None,
    ) -> None:
        self._db = db
        self._registry = registry
        self._anchors = anchors
        self._queue = queue
        self._config = config
        self._log = logger
        self._backfill = backfill or BackfillScheduler(queue, logger)
        self._rest_pool = rest_pool
        self._acl = acl or AccessController(
            db,
            logger,
            session_key=getattr(config, "access_key", "") or "",
            read_only=bool(getattr(config, "read_only", False)),
        )

    @property
    def acl(self) -> AccessController:
        return self._acl

    @property
    def rest(self) -> Any:
        return self._registry.rest

    def _rest_for_tenant(self, tenant_id: str) -> Any:
        """SPEC v2.3：按 tenant 选 REST 客户端（per-app token 缓存）。

        tenant 无凭据时回退 default rest——API 层的锚点校验失败关闭，
        不会把 A 应用的凭据错用到 B 应用的资源上。
        """
        if self._rest_pool is not None:
            try:
                return self._rest_pool.for_tenant(tenant_id or "default")
            except KeyError:
                pass
        return self.rest

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------
    def _principal(self, principal: Optional[Principal]) -> Principal:
        """未显式传入 principal 时：受限模式失败关闭，开放模式放行。"""
        if principal is not None:
            return principal
        if self._acl.enabled():
            raise RouterError(ACCESS_DENIED, "缺少有效身份")
        return self._acl.open_principal()

    def _sync_tenant_registry(self, tenant_id: str):
        """同步指定 tenant 的注册表（SPEC v2.4：分支 tenant 查不到项目时
        同步它自己的项目级注册表，而不是 default 的汇总注册表）。"""
        tid = (tenant_id or "default").strip() or "default"
        row = self._db.query_one("SELECT * FROM tenant WHERE tenant_id=?", (tid,))
        if row is None:
            return self._registry.sync()
        return self._registry.sync_for(
            row["registry_app_token"] or self._config.registry_app_token,
            row["registry_table_id"] or self._config.registry_table_id,
            tid,
            self._rest_for_tenant(tid),
        )

    def _load_project(
        self, project_id: str, tenant_id: str = ""
    ) -> Tuple[Optional[Project], Optional[Dict[str, Any]]]:
        """取项目（SPEC v2.4：按调用方 tenant 过滤）；本地没有就先同步一次。"""
        tid = (tenant_id or "default").strip() or "default"
        project = self._registry.get_project(project_id, tid)
        if project is None:
            result = self._sync_tenant_registry(tid)
            if not result.ok and not self._registry.has_any_project():
                return None, fail(
                    REGISTRY_UNAVAILABLE,
                    "项目注册表不可用且本地缓存为空：%s" % result.error,
                )
            project = self._registry.get_project(project_id, tid)
        if project is None:
            return None, fail(PROJECT_NOT_FOUND, "项目 %s 不在注册表中" % project_id)
        if project.archived:
            return None, fail(PROJECT_ARCHIVED, "项目 %s 已归档" % project_id)
        return project, None

    def _audit(
        self,
        principal: Optional[Principal],
        project_id: str,
        table_role: str,
        action: str,
        record_id: str,
        result: str,
        error_code: str,
        started: float,
    ) -> None:
        """落一行写审计 + 一条结构化日志。只记元数据，不记字段值。"""
        duration_ms = int((time.perf_counter() - started) * 1000)
        key_id = principal.key_id if principal else ""
        tenant_id = principal.tenant_id if principal else "default"
        try:
            self._db.insert_write_audit(
                key_id=key_id,
                tenant_id=tenant_id,
                project_id=project_id or "",
                table_role=table_role or "",
                action=action or "",
                record_id=record_id or "",
                result=result or "",
                error_code=error_code or "",
                duration_ms=duration_ms,
            )
        except Exception as exc:
            self._log.warning("write_audit_insert_failed", reason=str(exc))
        self._log.info(
            "write_audit",
            key_id=key_id,
            tenant_id=tenant_id,
            project_id=project_id or "",
            table_role=table_role or "",
            action=action or "",
            record_id=record_id or "",
            result=result or "",
            error_code=error_code or "",
            duration_ms=duration_ms,
        )

    @staticmethod
    def _upstream_code(exc: Exception) -> str:
        """上游飞书报错 -> 固定错误码。

        「记录不存在」映射为 INVALID_STATUS（参数问题），其余映射为
        ANCHOR_VALIDATION_FAILED（目标资源不可用）。
        """
        message = str(getattr(exc, "message", "") or exc)
        lowered = message.lower()
        if any(hint in lowered for hint in _NOT_FOUND_HINTS):
            return INVALID_STATUS
        return ANCHOR_VALIDATION_FAILED

    def _resolve_role(self, project: Project, table_role: str) -> str:
        """把角色名或 ref 句柄解析成角色名；解析不出来返回空串。"""
        return resolve_role(project, table_role)

    # ------------------------------------------------------------------
    # 7.1 resolve_route（v2.1：句柄化 + 能力集）
    # ------------------------------------------------------------------
    def resolve_route(
        self, project_id: str, principal: Optional[Principal] = None
    ) -> Dict[str, Any]:
        try:
            principal = self._principal(principal)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        project_id = (project_id or "").strip()
        if not project_id:
            return fail(PROJECT_NOT_FOUND, "project_id 不能为空")

        # ACL 先判：越权与「项目不存在」不可区分
        try:
            self._acl.require_project(principal, project_id)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        project, error = self._load_project(project_id, principal.tenant_id)
        if error is not None:
            return error
        assert project is not None

        valid, detail = self._anchors.validate(project)
        if not valid:
            # 锚点校验失败 -> 触发一次项目注册表同步后重试一次（SPEC §4.4）
            self._sync_tenant_registry(principal.tenant_id)
            refreshed = self._registry.get_project(project_id, principal.tenant_id)
            if refreshed is None:
                return fail(PROJECT_NOT_FOUND, "项目 %s 不在注册表中" % project_id)
            if refreshed.archived:
                return fail(PROJECT_ARCHIVED, "项目 %s 已归档" % project_id)
            self._anchors.invalidate(project_id)
            valid, detail = self._anchors.validate(refreshed, use_cache=False)
            if not valid:
                return fail(ANCHOR_VALIDATION_FAILED, detail)
            project = refreshed

        capabilities: List[str] = []
        for role in project.roles_present():
            if role in principal.roles_for("read"):
                capabilities.append("read:%s" % role)
            if role in principal.roles_for("write"):
                capabilities.append("write:%s" % role)
        # v2.2：wiki 虚拟角色的能力声明（SPEC v2.2 §2）
        if WIKI_ROLE in principal.roles_for("read"):
            capabilities.append("wiki:read")
        if WIKI_ROLE in principal.roles_for("write"):
            capabilities.append("wiki:write")

        refs = project_refs(project)
        tables: Dict[str, Any] = {}
        for role in TABLE_ROLES:
            if role in refs:
                tables[role] = {"role": role, "ref": refs[role]}
            else:
                tables[role] = None

        return {
            "ok": True,
            "project_id": project.project_id,
            "display_name": project.display_name,
            # SPEC v2.3：bot 归属感知（不含任何新增资源标识）
            "tenant_id": project.tenant_id,
            # L1 协作层标识仍然返回（协作隔离依赖飞书原生成员权限）
            "space_id": project.space_id,
            "chat_id": project.project_chat_id or None,
            "capabilities": capabilities,
            # L2 数据层：只给不透明句柄，不给 base_app_token / table_id
            "tables": tables,
            "resolved_at": utc_now(),
        }

    # ------------------------------------------------------------------
    # 7.2 get_pending_messages
    # ------------------------------------------------------------------
    def get_pending_messages(
        self,
        project_id: str,
        limit: int = 10,
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        try:
            principal = self._principal(principal)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        project_id = (project_id or "").strip()
        if not project_id:
            return fail(PROJECT_NOT_FOUND, "project_id 不能为空")
        try:
            self._acl.require_project(principal, project_id)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        try:
            messages = self._queue.get_pending(project_id, limit=limit)
        except Exception as exc:
            self._log.error("get_pending_failed", project_id=project_id, reason=str(exc))
            return fail(DB_ERROR, "读取待处理消息失败: %s" % exc)
        return {
            "ok": True,
            "count": len(messages),
            "messages": [m.to_dict() for m in messages],
        }

    # ------------------------------------------------------------------
    # 7.3 bind_chat_to_project
    # ------------------------------------------------------------------
    def bind_chat_to_project(
        self,
        chat_id: str,
        project_id: str,
        overwrite: bool = False,
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        try:
            principal = self._principal(principal)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        chat_id = (chat_id or "").strip()
        project_id = (project_id or "").strip()
        if not chat_id or not project_id:
            return fail(PROJECT_NOT_FOUND, "chat_id 与 project_id 均不能为空")

        try:
            self._acl.require_project(principal, project_id)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        _, error = self._load_project(project_id, principal.tenant_id)
        if error is not None:
            return error

        existing = self._db.query_one(
            "SELECT * FROM chat_binding WHERE chat_id=?", (chat_id,)
        )
        if existing is not None and not overwrite:
            return fail(
                BINDING_CONFLICT,
                "会话 %s 已绑定到项目 %s（绑定于 %s）；如需改绑请显式传入 overwrite=true"
                % (chat_id, existing["project_id"], existing["bound_at"]),
            )

        if existing is None:
            self._db.execute(
                "INSERT INTO chat_binding(chat_id, project_id, tenant_id, bound_at)"
                " VALUES(?,?,?,datetime('now'))",
                (chat_id, project_id, principal.tenant_id),
            )
            overwritten = False
        else:
            self._db.execute(
                "UPDATE chat_binding SET project_id=?, tenant_id=?,"
                " bound_at=datetime('now') WHERE chat_id=?",
                (project_id, principal.tenant_id, chat_id),
            )
            overwritten = True

        row = self._db.query_one(
            "SELECT * FROM chat_binding WHERE chat_id=?", (chat_id,)
        )
        self._log.info(
            "chat_bound",
            chat_id=chat_id,
            project_id=project_id,
            overwritten=overwritten,
        )
        # 回填由后台执行，不阻塞工具返回（SPEC §7.3）
        self._backfill.schedule(chat_id, project_id)
        return {
            "ok": True,
            "chat_id": chat_id,
            "project_id": project_id,
            "bound_at": row["bound_at"] if row else "",
            "overwritten": overwritten,
        }

    # ------------------------------------------------------------------
    # 7.4 update_message_status
    # ------------------------------------------------------------------
    def update_message_status(
        self,
        message_ids: List[str],
        status: str,
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        try:
            principal = self._principal(principal)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        ids = [m for m in (message_ids or []) if m]
        if not ids:
            return fail(INVALID_STATUS, "message_ids 不能为空")

        # 受限模式：不可见的消息一律 ACCESS_DENIED（与「不存在」不可区分）
        if self._acl.enabled():
            for message_id in ids:
                row = self._db.query_one(
                    "SELECT project_id FROM inbound_queue WHERE message_id=?", (message_id,)
                )
                if row is None:
                    return fail(ACCESS_DENIED, "无权操作该消息")
                if not principal.can_see_project(row["project_id"] or ""):
                    return fail(ACCESS_DENIED, "无权操作该消息")

        try:
            updated = self._queue.update_status(ids, status)
        except RouterError as exc:
            return fail(exc.code, exc.message)
        except Exception as exc:
            self._log.error("update_status_failed", reason=str(exc))
            return fail(DB_ERROR, "更新消息状态失败: %s" % exc)
        return {
            "ok": True,
            "count": len(updated),
            "updated": [
                {
                    "message_id": m.message_id,
                    "status": m.status,
                    "retry_count": m.retry_count,
                }
                for m in updated
            ],
        }

    # ------------------------------------------------------------------
    # 7.5 list_projects（v2.1：只返回本 principal 可见的项目）
    # ------------------------------------------------------------------
    def list_projects(
        self, status: str = "active", principal: Optional[Principal] = None
    ) -> Dict[str, Any]:
        try:
            principal = self._principal(principal)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        target = (status or "active").strip().lower()
        if target not in ("active", "archived", "all"):
            return fail(INVALID_STATUS, "status 只接受 active / archived / all")
        try:
            projects = self._registry.list_projects(target, principal.tenant_id)
        except Exception as exc:
            self._log.error("list_projects_failed", reason=str(exc))
            return fail(DB_ERROR, "读取项目列表失败: %s" % exc)
        visible = self._acl.visible_projects(principal, projects)
        return {
            "ok": True,
            "count": len(visible),
            # 只返回标识与状态，不返回 space_id / app_token / table_id（SPEC §7.5）
            "projects": [p.summary() for p in visible],
        }

    # ------------------------------------------------------------------
    # 7.6 get_project_by_chat
    # ------------------------------------------------------------------
    def get_project_by_chat(
        self, chat_id: str, principal: Optional[Principal] = None
    ) -> Dict[str, Any]:
        try:
            principal = self._principal(principal)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        chat_id = (chat_id or "").strip()
        if not chat_id:
            return {"ok": True, "project": None}
        row = self._db.query_one(
            "SELECT * FROM chat_binding WHERE chat_id=?", (chat_id,)
        )
        if row is None:
            return {"ok": True, "project": None}
        project_id = row["project_id"] or ""
        try:
            self._acl.require_project(principal, project_id)
        except RouterError as exc:
            return fail(exc.code, exc.message)
        project = self._registry.get_project(project_id, principal.tenant_id)
        return {
            "ok": True,
            "project": project.summary() if project else None,
        }

    # ------------------------------------------------------------------
    # v2.1 增补 §4.3 list_records（受控读）
    # ------------------------------------------------------------------
    def list_records(
        self,
        project_id: str,
        table_role: str,
        page_size: int = PAGE_SIZE_DEFAULT,
        filter: Optional[Dict[str, Any]] = None,
        view_id: Optional[str] = None,
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        started = time.perf_counter()
        try:
            principal = self._principal(principal)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        project_id = (project_id or "").strip()
        if not project_id:
            return fail(PROJECT_NOT_FOUND, "project_id 不能为空")

        role = ""
        try:
            self._acl.require_project(principal, project_id)
            project, error = self._load_project(project_id, principal.tenant_id)
            if error is not None:
                return error
            assert project is not None
            role = self._resolve_role(project, table_role)
            if not role:
                return fail(
                    INVALID_STATUS,
                    "table_role 必须是 %s 之一，或该项目对应的 ref 句柄"
                    % " / ".join(TABLE_ROLES),
                )
            self._acl.require_role(principal, project_id, role, "read")
            size = max(1, min(int(page_size or PAGE_SIZE_DEFAULT), PAGE_SIZE_MAX))
            rest = self._rest_for_tenant(principal.tenant_id)
            data = rest.list_table_records(
                project.base_app_token,
                project.table_id_for_role(role),
                page_size=size,
                filter=filter,
                view_id=view_id,
            )
        except RouterError as exc:
            self._audit(principal, project_id, role, "read", "", "denied", exc.code, started)
            return fail(exc.code, exc.message)
        except Exception as exc:
            code = self._upstream_code(exc)
            self._log.error("list_records_failed", project_id=project_id, reason=str(exc))
            self._audit(principal, project_id, role, "read", "", "error", code, started)
            return fail(code, "读取 %s 记录失败: %s" % (role, exc))

        items = data.get("items") or []
        self._audit(principal, project_id, role, "read", "", "ok", "", started)
        return {
            "ok": True,
            "project_id": project_id,
            "table_role": role,
            "count": len(items),
            "has_more": bool(data.get("has_more")),
            "records": [
                {
                    "record_id": str(item.get("record_id") or item.get("id") or ""),
                    "fields": item.get("fields") or {},
                }
                for item in items
            ],
        }

    # ------------------------------------------------------------------
    # v2.1 增补 §4.4 append_record（受控写）
    # ------------------------------------------------------------------
    def append_record(
        self,
        project_id: str,
        table_role: str,
        fields: Any,
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        started = time.perf_counter()
        try:
            principal = self._principal(principal)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        project_id = (project_id or "").strip()
        if not project_id:
            return fail(PROJECT_NOT_FOUND, "project_id 不能为空")

        role = ""
        record_id = ""
        try:
            self._acl.require_project(principal, project_id)
            project, error = self._load_project(project_id, principal.tenant_id)
            if error is not None:
                return error
            assert project is not None
            role = self._resolve_role(project, table_role)
            if not role:
                return fail(
                    INVALID_STATUS,
                    "table_role 必须是 %s 之一，或该项目对应的 ref 句柄"
                    % " / ".join(TABLE_ROLES),
                )
            self._acl.require_write(principal, project_id, role)

            payload = fields if isinstance(fields, list) else [fields]
            if not payload:
                return fail(INVALID_STATUS, "fields 不能为空")

            cleaned: List[Dict[str, Any]] = []
            dropped: List[str] = []
            for record in payload:
                if not isinstance(record, dict):
                    return fail(INVALID_STATUS, "fields 必须是字段字典或字段字典的列表")
                kept, removed = self._acl.filter_fields(principal, role, record)
                dropped.extend(removed)
                cleaned.append(kept)

            table_id = project.table_id_for_role(role)
            record_ids = self._write_in_batches(
                project.base_app_token, table_id, cleaned, "create",
                rest=self._rest_for_tenant(principal.tenant_id),
            )
        except RouterError as exc:
            self._audit(
                principal, project_id, role, "append", record_id, "denied", exc.code, started
            )
            return fail(exc.code, exc.message)
        except Exception as exc:
            code = self._upstream_code(exc)
            self._log.error("append_record_failed", project_id=project_id, reason=str(exc))
            self._audit(principal, project_id, role, "append", record_id, "error", code, started)
            return fail(code, "追加 %s 记录失败: %s" % (role, exc))

        record_id = record_ids[0] if record_ids else ""
        self._audit(principal, project_id, role, "append", record_id, "ok", "", started)
        return {
            "ok": True,
            "project_id": project_id,
            "table_role": role,
            "count": len(record_ids),
            "record_ids": record_ids,
            "fields_dropped": sorted(set(dropped)),
        }

    # ------------------------------------------------------------------
    # v2.1 增补 §4.5 update_record（受控写）
    # ------------------------------------------------------------------
    def update_record(
        self,
        project_id: str,
        table_role: str,
        record_id: str,
        fields: Dict[str, Any],
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        started = time.perf_counter()
        try:
            principal = self._principal(principal)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        project_id = (project_id or "").strip()
        record_id = (record_id or "").strip()
        if not project_id:
            return fail(PROJECT_NOT_FOUND, "project_id 不能为空")
        if not record_id:
            return fail(INVALID_STATUS, "record_id 不能为空")

        role = ""
        try:
            self._acl.require_project(principal, project_id)
            project, error = self._load_project(project_id, principal.tenant_id)
            if error is not None:
                return error
            assert project is not None
            role = self._resolve_role(project, table_role)
            if not role:
                return fail(
                    INVALID_STATUS,
                    "table_role 必须是 %s 之一，或该项目对应的 ref 句柄"
                    % " / ".join(TABLE_ROLES),
                )
            self._acl.require_write(principal, project_id, role)
            if not isinstance(fields, dict):
                return fail(INVALID_STATUS, "fields 必须是字段字典")

            kept, dropped = self._acl.filter_fields(principal, role, fields)
            if not kept:
                return fail(INVALID_STATUS, "fields 为空：没有可写字段")

            table_id = project.table_id_for_role(role)
            record_ids = self._write_in_batches(
                project.base_app_token,
                table_id,
                [(record_id, kept)],
                "update",
                rest=self._rest_for_tenant(principal.tenant_id),
            )
        except RouterError as exc:
            self._audit(
                principal, project_id, role, "update", record_id, "denied", exc.code, started
            )
            return fail(exc.code, exc.message)
        except Exception as exc:
            code = self._upstream_code(exc)
            self._log.error("update_record_failed", project_id=project_id, reason=str(exc))
            self._audit(
                principal, project_id, role, "update", record_id, "error", code, started
            )
            return fail(code, "更新 %s 记录失败: %s" % (role, exc))

        self._audit(principal, project_id, role, "update", record_id, "ok", "", started)
        return {
            "ok": True,
            "project_id": project_id,
            "table_role": role,
            "count": len(record_ids),
            "record_ids": record_ids,
            "fields_dropped": sorted(set(dropped)),
        }

    # ------------------------------------------------------------------
    # v2.2 wiki/docx 受控工具（SPEC v2.2 §3）
    # ------------------------------------------------------------------
    def _wiki_run(
        self,
        project_id: str,
        principal: Optional[Principal],
        mode: str,
        action: str,
        table_role: str,
        record_id: str,
        op,
    ) -> Dict[str, Any]:
        """v2.2 工具公共骨架：身份→项目→wiki 角色闸门 → op(project) → 审计。

        op 返回业务字段 dict；越权统一 ACCESS_DENIED（与项目不存在不可区分），
        读/写都落审计（table_role 记 wiki / docx 语义层，只记元数据）。
        """
        started = time.perf_counter()
        try:
            principal = self._principal(principal)
            project_id = (project_id or "").strip()
            if not project_id:
                raise RouterError(PROJECT_NOT_FOUND, "project_id 不能为空")
            self._acl.require_project(principal, project_id)
            project, error = self._load_project(project_id, principal.tenant_id)
            if error is not None:
                err = (error.get("error") or {})
                raise RouterError(
                    err.get("code", PROJECT_NOT_FOUND), err.get("message", "")
                )
            if mode == "write":
                self._acl.require_write(principal, project_id, WIKI_ROLE)
            else:
                self._acl.require_role(principal, project_id, WIKI_ROLE, "read")
            result = op(project)
        except RouterError as exc:
            self._audit(
                principal, project_id, table_role, action, record_id,
                "denied", exc.code, started,
            )
            return fail(exc.code, exc.message)
        except Exception as exc:
            code = self._upstream_code(exc)
            self._log.error(
                "wiki_tool_failed", action=action, project_id=project_id,
                reason=str(exc),
            )
            self._audit(
                principal, project_id, table_role, action, record_id,
                "error", code, started,
            )
            return fail(code, "%s 失败: %s" % (action, exc))
        self._audit(
            principal, project_id, table_role, action, record_id, "ok", "", started
        )
        out: Dict[str, Any] = {"ok": True, "project_id": project_id}
        out.update(result)
        return out

    @staticmethod
    def _check_doc_lines(lines: Any) -> List[str]:
        if not isinstance(lines, list) or not all(isinstance(l, str) for l in lines):
            raise RouterError(INVALID_STATUS, "lines 必须是字符串数组")
        if len(lines) > DOCS_LINE_MAX:
            raise RouterError(
                INVALID_STATUS, "lines 超过单次上限 %d 行" % DOCS_LINE_MAX
            )
        return lines

    def wiki_list_nodes(
        self,
        project_id: str,
        parent_node_token: str = "",
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        def op(project: Project) -> Dict[str, Any]:
            nodes = self._rest_for_tenant(project.tenant_id).wiki_list_nodes(project.space_id, parent_node_token)
            return {"nodes": nodes, "count": len(nodes)}

        return self._wiki_run(
            project_id, principal, "read", "list_nodes", WIKI_ROLE, "", op
        )

    def wiki_create_node(
        self,
        project_id: str,
        title: str,
        parent_node_token: str = "",
        obj_type: str = "docx",
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        def op(project: Project) -> Dict[str, Any]:
            node = self._rest_for_tenant(project.tenant_id).wiki_create_node(
                project.space_id, title, parent_node_token, obj_type
            )
            return {"node": node}

        return self._wiki_run(
            project_id, principal, "write", "create_node", WIKI_ROLE,
            parent_node_token, op,
        )

    def wiki_update_node_title(
        self,
        project_id: str,
        node_token: str,
        title: str,
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        return self._wiki_run(
            project_id, principal, "write", "update_node_title", WIKI_ROLE,
            node_token,
            lambda p: {"node": self._rest_for_tenant(p.tenant_id).wiki_update_node_title(
                p.space_id, node_token, title)},
        )

    def wiki_tree(
        self,
        project_id: str,
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        def op(project: Project) -> Dict[str, Any]:
            nodes = self._rest_for_tenant(project.tenant_id).wiki_tree(project.space_id)
            return {"nodes": nodes, "count": len(nodes)}

        return self._wiki_run(
            project_id, principal, "read", "tree", WIKI_ROLE, "", op
        )

    def docx_read(
        self,
        project_id: str,
        document_id: str,
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        return self._wiki_run(
            project_id, principal, "read", "docx_read", "docx", document_id,
            lambda p: {"content": self._rest_for_tenant(p.tenant_id).docx_raw_content(document_id)},
        )

    def docx_append_text(
        self,
        project_id: str,
        document_id: str,
        lines: Any,
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        # 校验放在 op 内：越权时 ACCESS_DENIED 优先于参数错误，不泄露有效性信息
        def op(project: Project) -> Dict[str, Any]:
            checked = self._check_doc_lines(lines)
            appended = self._rest_for_tenant(project.tenant_id).docx_append_text(document_id, checked)
            return {"document_id": document_id, "appended": appended}

        return self._wiki_run(
            project_id, principal, "write", "docx_append", "docx",
            document_id, op,
        )

    def docx_replace_text(
        self,
        project_id: str,
        document_id: str,
        lines: Any,
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        def op(project: Project) -> Dict[str, Any]:
            checked = self._check_doc_lines(lines)
            self._rest_for_tenant(project.tenant_id).docx_replace_text(document_id, checked)
            return {"document_id": document_id, "replaced": True}

        return self._wiki_run(
            project_id, principal, "write", "docx_replace", "docx",
            document_id, op,
        )

    # ------------------------------------------------------------------
    # SPEC v2.3 §6：report_progress（项目 bot → 元 bot 的进展汇报通道）
    # ------------------------------------------------------------------
    def report_progress(
        self,
        project_id: str,
        summary: str,
        metrics: Any = None,
        principal: Optional[Principal] = None,
    ) -> Dict[str, Any]:
        """把结构化进展写入项目 metric_long 表（元 bot 用 list_records 聚合）。

        字段约定（field_allow 可覆盖）：日期 / 类别=进展汇报 / 摘要(≤2000) /
        metrics(JSON，≤2000)。只记元数据审计。
        """
        started = time.perf_counter()
        try:
            principal = self._principal(principal)
        except RouterError as exc:
            return fail(exc.code, exc.message)

        project_id = (project_id or "").strip()
        if not project_id:
            return fail(PROJECT_NOT_FOUND, "project_id 不能为空")

        role = ROLE_METRIC_LONG
        record_id = ""
        dropped: List[str] = []
        try:
            self._acl.require_project(principal, project_id)
            project, error = self._load_project(project_id, principal.tenant_id)
            if error is not None:
                return error
            assert project is not None
            self._acl.require_write(principal, project_id, role)

            summary_text = str(summary or "").strip()
            if not summary_text:
                raise RouterError(INVALID_STATUS, "summary 不能为空")
            if len(summary_text) > 2000:
                raise RouterError(INVALID_STATUS, "summary 超过 2000 字符上限")

            fields: Dict[str, Any] = {
                "日期": datetime.now(timezone.utc).date().isoformat(),
                "类别": "进展汇报",
                "摘要": summary_text,
            }
            if metrics is not None:
                blob = json.dumps(metrics, ensure_ascii=False)
                if len(blob) > 2000:
                    raise RouterError(INVALID_STATUS, "metrics 序列化超过 2000 字符上限")
                fields["metrics"] = blob
            kept, dropped = self._acl.filter_fields(principal, role, fields)
            if not kept:
                raise RouterError(INVALID_STATUS, "fields 为空：没有可写字段")

            table_id = project.table_id_for_role(role)
            if not table_id:
                raise RouterError(
                    ANCHOR_VALIDATION_FAILED,
                    "项目未登记 metric_long 表（wiki_only 项目无汇报通道）",
                )
            rest = self._rest_for_tenant(principal.tenant_id)
            ids = self._write_in_batches(
                project.base_app_token, table_id, [kept], "create", rest=rest
            )
            record_id = ids[0] if ids else ""
        except RouterError as exc:
            self._audit(principal, project_id, role, "report_progress",
                        record_id, "denied", exc.code, started)
            return fail(exc.code, exc.message)
        except Exception as exc:
            self._audit(principal, project_id, role, "report_progress",
                        record_id, "error", DB_ERROR, started)
            return fail(DB_ERROR, "report_progress 失败: %s" % exc)

        self._audit(principal, project_id, role, "report_progress", record_id, "ok", "", started)
        return {"ok": True, "project_id": project_id, "record_id": record_id,
                "fields_dropped": dropped}

    # ------------------------------------------------------------------
    # 受控写入纪律（单表串行、批 ≤200、批间 0.5–1s）
    # ------------------------------------------------------------------
    def _write_in_batches(
        self, app_token: str, table_id: str, rows: List[Any], action: str,
        rest: Any = None,
    ) -> List[str]:
        """单表串行写；每批 ≤200 条；相邻两批之间间隔 BATCH_INTERVAL_SECONDS。"""
        rest = rest or self.rest
        record_ids: List[str] = []
        batches = [rows[i : i + BATCH_MAX] for i in range(0, len(rows), BATCH_MAX)]
        for index, batch in enumerate(batches):
            if index:
                time.sleep(BATCH_INTERVAL_SECONDS)
            if action == "create":
                created = rest.create_records(
                    app_token, table_id, [dict(fields) for fields in batch]
                )
                record_ids.extend(created)
            else:
                updated = rest.update_records(
                    app_token,
                    table_id,
                    [{"record_id": item[0], "fields": item[1]} for item in batch],
                )
                record_ids.extend(updated or [str(batch[0][0])])
        return record_ids
