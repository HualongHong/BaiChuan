"""调用方身份与 ACL（SPEC v2.1 增补 §1）。

身份来源按优先级：
    1. HTTP 每请求 `Authorization: Bearer <access_key>`
    2. stdio 会话级 `--access-key` / `FEISHU_ROUTER_ACCESS_KEY`
    3. 兜底：MCP `clientInfo.name` 映射到 `access_policy.key_id`（自报，非强认证）

开闭模型：
    * `access_policy` 表为空且未配置会话 key -> **开放模式**，不做身份判定；
    * 否则 -> **受限模式**，每个工具调用都必须解析出合法 principal，否则 ACCESS_DENIED。

受限模式一律失败关闭（fail-closed）：解析不出身份即拒绝，不回退到开放模式。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

from .db import Database
from .errors import ACCESS_DENIED, RouterError
from .logs import StructuredLogger
from .models import TABLE_ROLES, WIKI_ROLE

DEFAULT_TENANT = "default"

SOURCE_HEADER = "header"
SOURCE_SESSION_KEY = "session_key"
SOURCE_CLIENT_INFO = "client_info"
SOURCE_OPEN = "open"

#: 系统字段：任何角色都不允许写入
RESERVED_FIELDS = frozenset(
    {
        "record_id",
        "id",
        "created_time",
        "last_modified_time",
        "created_by",
        "last_modified_by",
    }
)

#: 字段白名单在 sync_meta 中的键前缀（借用既有表的键值空间，不新增表）
FIELD_META_PREFIX = "policy_fields:"


def hash_key(raw: str) -> str:
    """access key -> sha256 十六进制小写。库里只存哈希，不存明文。"""
    return hashlib.sha256((raw or "").encode("utf-8")).hexdigest()


def _json_list(raw: Any) -> List[str]:
    if isinstance(raw, (list, tuple)):
        return [str(item) for item in raw]
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return []
        if isinstance(data, list):
            return [str(item) for item in data]
    return []


@dataclass(frozen=True)
class Principal:
    """一次工具调用解析出的调用方身份。"""

    key_id: str = ""
    tenant_id: str = DEFAULT_TENANT
    projects: FrozenSet[str] = frozenset()
    read_roles: FrozenSet[str] = frozenset()
    write_roles: FrozenSet[str] = frozenset()
    source: str = SOURCE_OPEN
    unrestricted: bool = False

    def can_see_project(self, project_id: str) -> bool:
        if self.unrestricted:
            return True
        return bool(project_id) and project_id in self.projects

    def roles_for(self, mode: str) -> FrozenSet[str]:
        if self.unrestricted:
            # 开放模式 principal 拥有全部能力，含 v2.2 的 wiki 虚拟角色
            return frozenset(TABLE_ROLES) | {WIKI_ROLE}
        return self.read_roles if mode == "read" else self.write_roles


class AccessController:
    """身份解析 + ACL 闸门。"""

    def __init__(
        self,
        db: Database,
        logger: StructuredLogger,
        session_key: str = "",
        read_only: bool = False,
    ) -> None:
        self._db = db
        self._log = logger
        self._session_key = session_key or ""
        self._read_only = bool(read_only)
        self._field_allow: Dict[str, Dict[str, Set[str]]] = {}

    # -- 配置 -----------------------------------------------------------
    @property
    def read_only(self) -> bool:
        return self._read_only

    @property
    def session_key_configured(self) -> bool:
        return bool(self._session_key)

    def enabled(self) -> bool:
        """ACL 是否处于受限模式。"""
        return self.policy_count() > 0 or bool(self._session_key)

    def policy_count(self) -> int:
        row = self._db.query_one("SELECT COUNT(*) AS n FROM access_policy")
        return int(row["n"]) if row else 0

    def open_principal(self) -> Principal:
        """开放模式下的 principal：可见全部项目与角色。"""
        return Principal(source=SOURCE_OPEN, unrestricted=True)

    # -- 装载 -----------------------------------------------------------
    def load_policy_file(self, path: str) -> int:
        """幂等导入/合并 ACL JSON 文件。返回本次导入的策略条数。

        明文 access key 不入库；`key_sha256` 直接取文件里的哈希值。
        可选的 `field_allow` 随文件装载，并持久化到 `sync_meta`。
        """
        if not path:
            return 0
        raw = Path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
        policies = data.get("policies") if isinstance(data, dict) else data
        if not isinstance(policies, list):
            raise ValueError("access policy 文件格式错误：期望 {\"policies\": [...]}")

        imported = 0
        for item in policies:
            if not isinstance(item, dict):
                continue
            key_id = str(item.get("key_id") or "").strip()
            if not key_id:
                continue
            self._db.execute(
                "INSERT INTO access_policy("
                "key_id, tenant_id, key_sha256, projects, read_roles, write_roles, disabled)"
                " VALUES(?,?,?,?,?,?,?)"
                " ON CONFLICT(key_id) DO UPDATE SET"
                " tenant_id=excluded.tenant_id,"
                " key_sha256=excluded.key_sha256,"
                " projects=excluded.projects,"
                " read_roles=excluded.read_roles,"
                " write_roles=excluded.write_roles,"
                " disabled=excluded.disabled",
                (
                    key_id,
                    str(item.get("tenant_id") or DEFAULT_TENANT),
                    str(item.get("key_sha256") or "").strip().lower(),
                    json.dumps(_json_list(item.get("projects"))),
                    json.dumps(_json_list(item.get("read_roles"))),
                    json.dumps(_json_list(item.get("write_roles"))),
                    1 if item.get("disabled") else 0,
                ),
            )
            imported += 1

            field_allow = item.get("field_allow")
            if isinstance(field_allow, dict) and field_allow:
                normalized = {
                    str(role): [str(name) for name in (names or [])]
                    for role, names in field_allow.items()
                }
                self._db.set_meta(
                    FIELD_META_PREFIX + key_id, json.dumps(normalized, ensure_ascii=False)
                )
                self._field_allow[key_id] = {
                    role: set(names) for role, names in normalized.items()
                }

        self._log.info(
            "access_policy_loaded",
            path=str(path),
            imported=imported,
            policies=self.policy_count(),
        )
        return imported

    # -- 身份解析 -------------------------------------------------------
    def resolve(self, ctx: Any = None) -> Principal:
        """把一次工具调用解析成 principal；失败抛 RouterError(ACCESS_DENIED)。"""
        if not self.enabled():
            return self.open_principal()

        token = self._header_token(ctx)
        if token is not None:
            principal = self._lookup_by_hash(token)
            if principal is None:
                raise RouterError(ACCESS_DENIED, "访问凭据无效")
            return principal

        if self._session_key:
            principal = self._lookup_by_hash(self._session_key)
            if principal is None:
                raise RouterError(ACCESS_DENIED, "访问凭据无效")
            return principal

        client_name = self._client_info_name(ctx)
        if client_name:
            principal = self._lookup_by_key_id(client_name)
            if principal is not None:
                return principal

        raise RouterError(ACCESS_DENIED, "缺少有效身份：未提供 access key")

    def _header_token(self, ctx: Any) -> Optional[str]:
        request = getattr(getattr(ctx, "request_context", None), "request", None)
        headers = getattr(request, "headers", None)
        if headers is None:
            return None
        auth = headers.get("authorization")
        if not auth:
            return None
        parts = str(auth).split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
            # 出现 Authorization 头却不是 Bearer -> 失败关闭
            raise RouterError(ACCESS_DENIED, "Authorization 头格式非法")
        return parts[1].strip()

    def _client_info_name(self, ctx: Any) -> Optional[str]:
        session = getattr(getattr(ctx, "request_context", None), "session", None)
        params = getattr(session, "client_params", None)
        info = getattr(params, "clientInfo", None)
        name = getattr(info, "name", None)
        return (name or "").strip() or None

    def principal_for_token(self, token: str) -> Optional[Principal]:
        """按明文 access key 取 principal（给嵌入式调用方与测试用）。"""
        return self._lookup_by_hash(token)

    def principal_for_key_id(self, key_id: str) -> Optional[Principal]:
        """按 key_id 取 principal（clientInfo.name 兜底路径）。"""
        return self._lookup_by_key_id(key_id)

    def _lookup_by_hash(self, token: str) -> Optional[Principal]:
        digest = hash_key(token)
        row = self._db.query_one(
            "SELECT * FROM access_policy WHERE key_sha256=? AND key_sha256<>''",
            (digest,),
        )
        return self._to_principal(row, SOURCE_HEADER)

    def _lookup_by_key_id(self, key_id: str) -> Optional[Principal]:
        row = self._db.query_one("SELECT * FROM access_policy WHERE key_id=?", (key_id,))
        return self._to_principal(row, SOURCE_CLIENT_INFO)

    def _to_principal(self, row: Any, source: str) -> Optional[Principal]:
        if row is None:
            return None
        if int(row["disabled"] or 0):
            return None
        return Principal(
            key_id=row["key_id"],
            tenant_id=row["tenant_id"] or DEFAULT_TENANT,
            projects=frozenset(_json_list(row["projects"])),
            read_roles=frozenset(_json_list(row["read_roles"])),
            write_roles=frozenset(_json_list(row["write_roles"])),
            source=source,
            unrestricted=False,
        )

    # -- 闸门 -----------------------------------------------------------
    def require_project(self, principal: Principal, project_id: str) -> None:
        if not principal.can_see_project(project_id):
            raise RouterError(ACCESS_DENIED, "无权访问项目 %s" % project_id)

    def require_role(
        self, principal: Principal, project_id: str, role: str, mode: str = "read"
    ) -> None:
        self.require_project(principal, project_id)
        if role not in principal.roles_for(mode):
            raise RouterError(
                ACCESS_DENIED, "无权访问角色 %s（%s）" % (role, "读" if mode == "read" else "写")
            )

    def require_write(self, principal: Principal, project_id: str, role: str) -> None:
        if self._read_only:
            raise RouterError(ACCESS_DENIED, "服务以只读模式运行（--read-only）")
        self.require_role(principal, project_id, role, "write")

    def visible_projects(self, principal: Principal, projects: List[Any]) -> List[Any]:
        return [p for p in projects if principal.can_see_project(getattr(p, "project_id", ""))]

    # -- 字段白名单 -----------------------------------------------------
    def field_allow_for(self, key_id: str, role: str) -> Optional[Set[str]]:
        """返回该 key 在该角色上的可写字段名集合；None 表示未配置（不限）。"""
        if not key_id:
            return None
        cached = self._field_allow.get(key_id)
        if cached is None:
            raw = self._db.get_meta(FIELD_META_PREFIX + key_id, "")
            data: Dict[str, Any] = {}
            if raw:
                try:
                    loaded = json.loads(raw)
                    if isinstance(loaded, dict):
                        data = loaded
                except (ValueError, TypeError):
                    data = {}
            cached = {str(r): set(str(n) for n in (names or [])) for r, names in data.items()}
            self._field_allow[key_id] = cached
        names = cached.get(role)
        return set(names) if names is not None else None

    def filter_fields(
        self, principal: Principal, role: str, fields: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], List[str]]:
        """按白名单过滤字段。返回 (保留的字段, 被剔除的字段名列表)。"""
        allow = self.field_allow_for(principal.key_id, role)
        kept: Dict[str, Any] = {}
        dropped: List[str] = []
        for name, value in (fields or {}).items():
            field_name = str(name)
            if field_name.lower() in RESERVED_FIELDS:
                dropped.append(field_name)
                continue
            if allow is not None and field_name not in allow:
                dropped.append(field_name)
                continue
            kept[field_name] = value
        return kept, dropped
