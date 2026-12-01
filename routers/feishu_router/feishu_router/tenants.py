"""多身份接线（SPEC v2.3 §2/§5）：tenant 凭据表、RestPool、sender 白名单。

- tenant 表 = 一 tenant 一飞书应用；default tenant 永远存在（启动参数）。
- RestPool：tenant_id -> FeishuRest，token 缓存天然按 app 分键。
- people 表 = sender 白名单（D3），与 access key 授权正交。
- 文件装载模式与 --access-policy-file 相同：secret 只经文件/管道进进程，
  不进 argv。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import RouterConfig
from .db import Database
from .logs import StructuredLogger
from .rest import FeishuRest

DEFAULT_TENANT = "default"
ROLES = ("admin", "member", "viewer")


class RestPool:
    """tenant_id -> FeishuRest；每个实例独立做 token 缓存（60s 提前量策略不变）。"""

    def __init__(self, db: Database, config: RouterConfig) -> None:
        self._db = db
        self._config = config
        self._pool: Dict[str, FeishuRest] = {}
        # default tenant 始终在位：没有 tenants-file 时它是唯一 tenant
        self._pool[DEFAULT_TENANT] = FeishuRest(config.app_id, config.app_secret)

    def for_tenant(self, tenant_id: str) -> FeishuRest:
        tid = (tenant_id or DEFAULT_TENANT).strip() or DEFAULT_TENANT
        rest = self._pool.get(tid)
        if rest is None:
            row = self._db.query_one(
                "SELECT feishu_app_id, feishu_app_secret FROM tenant"
                " WHERE tenant_id=? AND status='active'",
                (tid,),
            )
            if row is None or not row["feishu_app_id"]:
                raise KeyError("tenant %s 未登记或无凭据" % tid)
            rest = FeishuRest(row["feishu_app_id"], row["feishu_app_secret"])
            self._pool[tid] = rest
        return rest

    def close(self) -> None:
        for rest in self._pool.values():
            rest.close()


class TenantStore:
    """tenant 表的装载与查询。"""

    def __init__(self, db: Database, config: RouterConfig, logger: StructuredLogger) -> None:
        self._db = db
        self._config = config
        self._log = logger
        self._ensure_default()

    def _ensure_default(self) -> None:
        self._db.execute(
            "INSERT INTO tenant(tenant_id, name, feishu_app_id, feishu_app_secret,"
            " registry_app_token, registry_table_id, status)"
            " VALUES(?,?,?,?,?,?, 'active')"
            " ON CONFLICT(tenant_id) DO UPDATE SET"
            " name=excluded.name,"
            " feishu_app_id=excluded.feishu_app_id,"
            " feishu_app_secret=excluded.feishu_app_secret,"
            " registry_app_token=excluded.registry_app_token,"
            " registry_table_id=excluded.registry_table_id,"
            " status='active'",
            (
                DEFAULT_TENANT,
                "default",
                self._config.app_id,
                self._config.app_secret,
                self._config.registry_app_token,
                self._config.registry_table_id,
            ),
        )

    def load_tenants_file(self, path: str) -> int:
        """幂等导入 tenants JSON。返回导入条数。"""
        if not path:
            return 0
        raw = Path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
        items = data.get("tenants") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise ValueError("tenants 文件格式错误：期望 {\"tenants\": [...]}")

        imported = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            tenant_id = str(item.get("tenant_id") or "").strip()
            if not tenant_id:
                continue
            self._db.execute(
                "INSERT INTO tenant(tenant_id, name, feishu_app_id, feishu_app_secret,"
                " registry_app_token, registry_table_id, status)"
                " VALUES(?,?,?,?,?,?,?)"
                " ON CONFLICT(tenant_id) DO UPDATE SET"
                " name=excluded.name,"
                " feishu_app_id=excluded.feishu_app_id,"
                " feishu_app_secret=excluded.feishu_app_secret,"
                " registry_app_token=excluded.registry_app_token,"
                " registry_table_id=excluded.registry_table_id,"
                " status=excluded.status",
                (
                    tenant_id,
                    str(item.get("name") or ""),
                    str(item.get("feishu_app_id") or ""),
                    str(item.get("feishu_app_secret") or ""),
                    str(item.get("registry_app_token") or ""),
                    str(item.get("registry_table_id") or ""),
                    str(item.get("status") or "active"),
                ),
            )
            imported += 1
        self._log.info("tenants_loaded", path=str(path), imported=imported)
        return imported

    def active_tenants(self) -> List[Dict[str, Any]]:
        rows = self._db.query(
            "SELECT * FROM tenant WHERE status='active' ORDER BY tenant_id"
        )
        return [dict(row) for row in rows]

    def tenant_for(self, tenant_id: str) -> Optional[Dict[str, Any]]:
        row = self._db.query_one("SELECT * FROM tenant WHERE tenant_id=?", (tenant_id,))
        return dict(row) if row else None


class PeopleStore:
    """sender 白名单（D3）：入队前裁决谁能驱动 bot。"""

    def __init__(self, db: Database, logger: StructuredLogger) -> None:
        self._db = db
        self._log = logger

    def load_people_file(self, path: str) -> int:
        if not path:
            return 0
        raw = Path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
        items = data.get("people") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise ValueError("people 文件格式错误：期望 {\"people\": [...]}")

        imported = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            open_id = str(item.get("open_id") or "").strip()
            if not open_id:
                continue
            role = str(item.get("role") or "member").strip()
            if role not in ROLES:
                raise ValueError("people[%s] 的 role 必须是 %s 之一" % (open_id, list(ROLES)))
            projects = item.get("projects") or []
            if not isinstance(projects, list):
                raise ValueError("people[%s] 的 projects 必须是数组" % open_id)
            self._db.execute(
                "INSERT INTO people(sender_open_id, tenant_id, projects, role, status)"
                " VALUES(?,?,?,?,?)"
                " ON CONFLICT(sender_open_id) DO UPDATE SET"
                " tenant_id=excluded.tenant_id,"
                " projects=excluded.projects,"
                " role=excluded.role,"
                " status=excluded.status",
                (
                    open_id,
                    str(item.get("tenant_id") or DEFAULT_TENANT),
                    json.dumps([str(p) for p in projects], ensure_ascii=False),
                    role,
                    str(item.get("status") or "active"),
                ),
            )
            imported += 1
        self._log.info("people_loaded", path=str(path), imported=imported)
        return imported

    def enabled(self) -> bool:
        row = self._db.query_one(
            "SELECT COUNT(*) AS n FROM people WHERE status='active'"
        )
        return bool(row and row["n"])

    def check(self, sender_open_id: str, project_id: str = "") -> Optional[Dict[str, Any]]:
        """白名单命中返回人员记录（含角色）；未命中/未启用返回 None。"""
        if not self.enabled():
            return None
        row = self._db.query_one(
            "SELECT * FROM people WHERE sender_open_id=? AND status='active'",
            (sender_open_id,),
        )
        if row is None:
            return None
        try:
            projects = json.loads(row["projects"] or "[]")
        except (ValueError, TypeError):
            projects = []
        if projects and project_id and project_id not in projects:
            return None
        return {"sender_open_id": sender_open_id, "role": row["role"],
                "projects": projects, "tenant_id": row["tenant_id"]}
