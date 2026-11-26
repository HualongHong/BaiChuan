"""飞书开放平台 REST 客户端（httpx）。

用于注册表拉取、锚点校验与受控读写（SPEC v2.1 增补）。
事件回调路径上不调用本模块。
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, Iterator, List, Optional

import httpx


class ApiError(Exception):
    def __init__(self, message: str, code: int = -1, path: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.path = path


def bot_open_id_of(payload: Any) -> str:
    """从机器人信息响应里取 bot 的 open_id。

    真实返回体（/open-apis/bot/v3/info）：
        {"code":0,"msg":"ok","bot":{"activate_status":2,"app_name":...,"open_id":"ou_xxx"}}
    bot 对象挂在**顶层**的 bot 键下，**没有 data 包装层**。
    这里同时兼容 bot 平铺、{"bot": {...}} 与 {"data": {...}} 三种形状，
    调用方不必再判一次结构。
    """
    if not isinstance(payload, dict):
        return ""
    for candidate in (payload.get("bot"), payload.get("data"), payload):
        if isinstance(candidate, dict):
            open_id = candidate.get("open_id")
            if open_id:
                return str(open_id)
    return ""


class FeishuRest:
    def __init__(
        self,
        app_id: str,
        app_secret: str,
        domain: str = "https://open.feishu.cn",
        timeout: float = 10.0,
        http_client: Optional[Any] = None,
    ) -> None:
        self._app_id = app_id
        self._app_secret = app_secret
        self._timeout = timeout
        self._client = http_client or httpx.Client(base_url=domain, timeout=timeout)
        self._owns_client = http_client is None
        self._token = ""
        self._token_expire_at = 0.0
        self._lock = threading.Lock()

    # -- 生命周期 -------------------------------------------------------
    def close(self) -> None:
        if self._owns_client:
            try:
                self._client.close()
            except Exception:
                pass

    # -- 内部：token 与请求 ---------------------------------------------
    def tenant_access_token(self) -> str:
        with self._lock:
            now = time.time()
            if self._token and now < self._token_expire_at - 60:
                return self._token
            try:
                response = self._client.post(
                    "/open-apis/auth/v3/tenant_access_token/internal",
                    json={"app_id": self._app_id, "app_secret": self._app_secret},
                )
                payload = response.json()
            except Exception as exc:
                raise ApiError("获取 tenant_access_token 失败: %s" % exc) from exc
            if payload.get("code") != 0:
                raise ApiError(
                    "获取 tenant_access_token 失败: %s" % payload.get("msg", "unknown"),
                    code=payload.get("code", -1),
                )
            self._token = payload["tenant_access_token"]
            self._token_expire_at = now + float(payload.get("expire", 7200))
            return self._token

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[dict] = None,
        json_body: Optional[dict] = None,
    ) -> dict:
        token = self.tenant_access_token()
        headers = {"Authorization": "Bearer %s" % token}
        try:
            response = self._client.request(
                method, path, params=params, headers=headers, json=json_body
            )
            payload = response.json()
        except Exception as exc:
            raise ApiError("请求 %s 失败: %s" % (path, exc), path=path) from exc
        if payload.get("code") != 0:
            raise ApiError(
                "%s 返回错误: %s" % (path, payload.get("msg", "unknown")),
                code=payload.get("code", -1),
                path=path,
            )
        return payload.get("data") or {}

    def _get(self, path: str, params: Optional[dict] = None) -> dict:
        return self._request("GET", path, params)

    def _raw_get(self, path: str) -> dict:
        """GET 并返回**完整**响应体（不剥 data 层）。

        有些接口（/open-apis/bot/v3/info）把业务对象挂在顶层，没有 data 包装，
        走 _request() 会被整层剥掉，所以这类接口要用本方法。
        """
        token = self.tenant_access_token()
        headers = {"Authorization": "Bearer %s" % token}
        try:
            response = self._client.get(path, headers=headers)
            payload = response.json()
        except Exception as exc:
            raise ApiError("请求 %s 失败: %s" % (path, exc), path=path) from exc
        if payload.get("code") != 0:
            raise ApiError(
                "%s 返回错误: %s" % (path, payload.get("msg", "unknown")),
                code=payload.get("code", -1),
                path=path,
            )
        return payload

    # -- 注册表：记录全量拉取（分页 500/页）-----------------------------
    def list_records(
        self, app_token: str, table_id: str, page_size: int = 500
    ) -> Iterator[Dict[str, Any]]:
        page_token = ""
        while True:
            params: Dict[str, Any] = {"page_size": page_size}
            if page_token:
                params["page_token"] = page_token
            data = self._get(
                "/open-apis/bitable/v1/apps/%s/tables/%s/records" % (app_token, table_id),
                params,
            )
            for item in data.get("items") or []:
                yield item
            if not data.get("has_more"):
                return
            page_token = data.get("page_token") or ""
            if not page_token:
                return

    # -- 锚点校验用到的三个接口 -----------------------------------------
    def get_space(self, space_id: str) -> dict:
        return self._get("/open-apis/wiki/v2/spaces/%s" % space_id)

    def get_bitable_app(self, app_token: str) -> dict:
        return self._get("/open-apis/bitable/v1/apps/%s" % app_token)

    def list_tables(self, app_token: str) -> List[dict]:
        tables: List[dict] = []
        page_token = ""
        while True:
            params: Dict[str, Any] = {"page_size": 100}
            if page_token:
                params["page_token"] = page_token
            data = self._get("/open-apis/bitable/v1/apps/%s/tables" % app_token, params)
            tables.extend(data.get("items") or [])
            if not data.get("has_more"):
                return tables
            page_token = data.get("page_token") or ""
            if not page_token:
                return tables

    def get_bot_info(self) -> dict:
        """机器人信息（bot 对象）。

        /open-apis/bot/v3/info 的返回体是 {"code":0,"msg":...,"bot":{...}}：
        **没有 data 包装层**，bot 对象直接挂在顶层。所以这里不走只取 data 的
        _request()，而是取完整响应里的 bot 子对象。
        取 open_id 请用 bot_open_id_of()。
        """
        payload = self._raw_get("/open-apis/bot/v3/info")
        bot = payload.get("bot")
        return bot if isinstance(bot, dict) else payload

    # -- 受控读：项目语义表（SPEC v2.1 增补）--------------------------
    def list_table_records(
        self,
        app_token: str,
        table_id: str,
        page_size: int = 50,
        filter: Optional[dict] = None,
        view_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """读取一张表的记录。只允许 Router 内部按注册表反查出的 table_id 调用。"""
        params: Dict[str, Any] = {"page_size": int(page_size)}
        if filter:
            params["filter"] = json.dumps(filter, ensure_ascii=False)
        if view_id:
            params["view_id"] = view_id
        data = self._get(
            "/open-apis/bitable/v1/apps/%s/tables/%s/records" % (app_token, table_id),
            params,
        )
        return {
            "items": list(data.get("items") or []),
            "has_more": bool(data.get("has_more")),
            "page_token": data.get("page_token") or "",
            "total": data.get("total"),
        }

    # -- 受控写：项目语义表（SPEC v2.1 增补）--------------------------
    def create_records(
        self, app_token: str, table_id: str, records: List[Dict[str, Any]]
    ) -> List[str]:
        """批量新建记录（≤200/批由调用方保证）。返回新记录 id 列表。"""
        body = {"records": [{"fields": fields} for fields in records]}
        data = self._request(
            "POST",
            "/open-apis/bitable/v1/apps/%s/tables/%s/records/batch_create" % (app_token, table_id),
            json_body=body,
        )
        return self._record_ids(data)

    def update_records(
        self, app_token: str, table_id: str, records: List[Dict[str, Any]]
    ) -> List[str]:
        """批量更新记录。records = [{"record_id": ..., "fields": {...}}]。"""
        body = {
            "records": [
                {"record_id": item["record_id"], "fields": item["fields"]} for item in records
            ]
        }
        data = self._request(
            "POST",
            "/open-apis/bitable/v1/apps/%s/tables/%s/records/batch_update" % (app_token, table_id),
            json_body=body,
        )
        return self._record_ids(data)

    @staticmethod
    def _record_ids(data: Dict[str, Any]) -> List[str]:
        out: List[str] = []
        for item in data.get("records") or []:
            record_id = item.get("record_id") or item.get("id")
            if record_id:
                out.append(str(record_id))
        return out
