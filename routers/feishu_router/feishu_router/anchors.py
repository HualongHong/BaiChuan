"""锚点校验（SPEC §4.4）。

resolve_route 返回资源标识前必须通过校验：
- 知识空间元信息接口确认 space_id 存在且可访问；
- 多维表格元信息接口确认 base_app_token 存在，且 registry_table_id / metric_table_id 可访问。

校验失败 -> 返回 ANCHOR_VALIDATION_FAILED 并触发一次注册表同步；
校验成功结果在内存缓存（TTL 由 --anchor-cache-ttl 指定，默认 60 秒）。
"""

from __future__ import annotations

import time
from typing import Any, Tuple

from .logs import StructuredLogger
from .models import Project


class AnchorValidator:
    def __init__(
        self,
        rest: Any = None,
        logger: StructuredLogger = None,
        ttl_seconds: int = 60,
        rest_provider: Any = None,
    ) -> None:
        # SPEC v2.3：多身份下按项目归属 tenant 选 REST 客户端；
        # rest_provider(tenant_id) -> FeishuRest；缺省用单一 rest（v2.2 形态）。
        self._rest = rest
        self._rest_provider = rest_provider
        self._log = logger
        self._ttl = int(ttl_seconds)
        self._cache = {}

    def _rest_for(self, tenant_id: str) -> Any:
        if self._rest_provider is not None:
            try:
                return self._rest_provider(tenant_id or "default")
            except Exception:
                pass
        return self._rest

    @property
    def ttl_seconds(self) -> int:
        return self._ttl

    def invalidate(self, project_id: str = "") -> None:
        if project_id:
            self._cache.pop(project_id, None)
        else:
            self._cache.clear()

    def validate(self, project: Project, use_cache: bool = True) -> Tuple[bool, str]:
        now = time.time()
        if use_cache:
            entry = self._cache.get(project.project_id)
            if entry and entry[0] > now:
                return entry[1], entry[2]
        ok, detail = self._check(project)
        if ok:
            self._cache[project.project_id] = (now + self._ttl, ok, detail)
        else:
            # 失败结果不入缓存：下一次调用必须重新校验
            self._cache.pop(project.project_id, None)
            self._log.warning(
                "anchor_validation_failed",
                project_id=project.project_id,
                reason=detail,
            )
        return ok, detail

    # -- 具体校验 -------------------------------------------------------
    def _check(self, project: Project) -> Tuple[bool, str]:
        if not project.space_id:
            return False, "space_id 为空"
        if not project.base_app_token:
            return False, "base_app_token 为空"
        required = {
            "registry_table_id": project.registry_table_id,
            "metric_table_id": project.metric_table_id,
        }
        missing_ids = [name for name, value in required.items() if not value]
        if missing_ids:
            return False, "注册表缺少表标识: %s" % ",".join(missing_ids)

        try:
            space = self._rest_for(project.tenant_id).get_space(project.space_id)
        except Exception as exc:
            return False, "知识空间不可达: %s" % exc
        if not space or not (space.get("space") or {}).get("space_id"):
            return False, "知识空间不存在或无权访问"

        try:
            app = self._rest_for(project.tenant_id).get_bitable_app(project.base_app_token)
        except Exception as exc:
            return False, "多维表格不可达: %s" % exc
        if not app or not (app.get("app") or {}).get("app_token"):
            return False, "多维表格不存在或无权访问"

        try:
            tables = self._rest_for(project.tenant_id).list_tables(project.base_app_token)
        except Exception as exc:
            return False, "表清单不可达: %s" % exc
        existing = {t.get("table_id") for t in tables or []}

        missing = [name for name, value in required.items() if value not in existing]
        if missing:
            return False, "多维表格缺少表: %s" % ",".join(missing)
        # review_table 属可选项：注册表填了就必须真实存在，
        # 否则不得把失效标识返回给 Agent。
        if project.review_table_id and project.review_table_id not in existing:
            return False, "多维表格缺少表: review_table_id"
        return True, "ok"
