"""飞书 OpenAPI 客户端（仅依赖标准库；transport 可注入以便测试）。

覆盖本套件用到的最小接口集：
- tenant_access_token 获取
- wiki 空间节点：列举 / 创建（docx）/ 更新标题
- docx：raw_content 读取 / 追加文本块
- 云文档导入（markdown → docx）：upload_all + import_tasks + 轮询
鉴权：环境变量 FEISHU_APP_ID / FEISHU_APP_SECRET，或可选短期 FEISHU_TENANT_ACCESS_TOKEN。
注意：个别字段（如导入 point 结构）以真实租户联调为准，见 connectors/README.md。
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
import uuid
from pathlib import Path

BASE = "https://open.feishu.cn/open-apis"


class FeishuError(RuntimeError):
    pass


def default_transport(method: str, url: str, payload: dict | None = None,
                      headers: dict | None = None, timeout: int = 30,
                      raw: bytes | None = None) -> dict:
    data: bytes | None
    hdrs = {"Content-Type": "application/json; charset=utf-8"}
    hdrs.update(headers or {})
    if raw is not None:
        data = raw
    elif payload is not None:
        data = json.dumps(payload).encode("utf-8")
    else:
        data = None
    req = urllib.request.Request(url, method=method, data=data, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return {"status": r.status, "json": json.loads(r.read().decode("utf-8"))}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            return {"status": e.code, "json": json.loads(body)}
        except json.JSONDecodeError:
            return {"status": e.code, "json": {"code": e.code, "msg": body}}


class FeishuClient:
    def __init__(self, app_id: str | None = None, app_secret: str | None = None,
                 transport=default_transport, tenant_token: str | None = None,
                 base: str | None = None):
        self.app_id = app_id or os.environ.get("FEISHU_APP_ID", "")
        self.app_secret = app_secret or os.environ.get("FEISHU_APP_SECRET", "")
        self._t = transport
        self._token = tenant_token or os.environ.get("FEISHU_TENANT_ACCESS_TOKEN") or None
        # 私有部署 / Lark 国际版 / 本地 mock 可经 FEISHU_BASE_URL 改 API 根
        self._base = (base or os.environ.get("FEISHU_BASE_URL") or BASE).rstrip("/")

    # ---- auth ----
    def tenant_token(self) -> str:
        if self._token:
            return self._token
        if not (self.app_id and self.app_secret):
            raise FeishuError("缺少 FEISHU_APP_ID / FEISHU_APP_SECRET 环境变量")
        r = self._t("POST", f"{self._base}/auth/v3/tenant_access_token/internal",
                    {"app_id": self.app_id, "app_secret": self.app_secret})
        code = r["json"].get("code", -1)
        if code != 0:
            raise FeishuError(f"获取 tenant_access_token 失败: code={code} msg={r['json'].get('msg')}")
        self._token = r["json"]["tenant_access_token"]
        return self._token

    def request(self, method: str, path: str, payload: dict | None = None) -> dict:
        token = self.tenant_token()
        r = self._t(method, f"{self._base}{path}", payload, {"Authorization": f"Bearer {token}"})
        code = r["json"].get("code", -1)
        if code != 0:
            raise FeishuError(f"{method} {path} 失败: code={code} msg={r['json'].get('msg')}")
        return r["json"].get("data", {})

    # ---- wiki ----
    def wiki_create_space(self, name: str, description: str = "") -> dict:
        return self.request("POST", "/wiki/v2/spaces",
                            {"name": name, "description": description})

    def wiki_list_spaces(self) -> list[dict]:
        items: list[dict] = []
        page_token = ""
        while True:
            q = "?page_size=50"
            if page_token:
                q += f"&page_token={page_token}"
            data = self.request("GET", f"/wiki/v2/spaces{q}")
            items.extend(data.get("items") or [])
            if not data.get("has_more"):
                return items
            page_token = data.get("page_token", "")

    def wiki_list_nodes(self, space_id: str, parent_node_token: str = "") -> list[dict]:
        items: list[dict] = []
        page_token = ""
        while True:
            q = f"?page_size=50&parent_node_token={parent_node_token}"
            if page_token:
                q += f"&page_token={page_token}"
            data = self.request("GET", f"/wiki/v2/spaces/{space_id}/nodes{q}")
            items.extend(data.get("items") or [])
            if not data.get("has_more"):
                return items
            page_token = data.get("page_token", "")

    def wiki_tree(self, space_id: str) -> list[dict]:
        out: list[dict] = []

        def walk(parent: str) -> None:
            for node in self.wiki_list_nodes(space_id, parent):
                out.append(node)
                if node.get("has_child"):
                    walk(node["node_token"])

        walk("")
        return out

    def wiki_create_node(self, space_id: str, title: str, obj_type: str = "docx",
                         obj_token: str = "", parent_node_token: str = "") -> dict:
        # node_type 必填：该租户隐式缺省报 99992402（2026-11-27 实机确认）；
        # 本客户端只创建实体节点，shortcut 不在支持范围
        payload: dict = {"obj_type": obj_type, "title": title, "node_type": "origin"}
        if obj_token:
            payload["obj_token"] = obj_token
        if parent_node_token:
            payload["parent_node_token"] = parent_node_token
        return self.request("POST", f"/wiki/v2/spaces/{space_id}/nodes", payload)

    def wiki_update_node_title(self, space_id: str, node_token: str, title: str) -> dict:
        return self.request("PUT", f"/wiki/v2/spaces/{space_id}/nodes/{node_token}",
                            {"title": title})

    # ---- docx ----
    def docx_raw_content(self, document_id: str) -> str:
        data = self.request("GET", f"/docx/v1/documents/{document_id}/raw_content")
        return data.get("content", "")

    def docx_append_text(self, document_id: str, lines: list[str]) -> None:
        blocks = [{
            "block_type": 2,
            "text": {"elements": [{"text_run": {"content": line[:2000]}}]},
        } for line in lines if line.strip()]
        if not blocks:
            return
        self.request("POST",
                     f"/docx/v1/documents/{document_id}/blocks/{document_id}/children",
                     {"children": blocks, "index": -1})

    def docx_replace_text(self, document_id: str, lines: list[str]) -> None:
        """整文替换：先批量删除根块下全部子块，再追加新行。"""
        data = self.request(
            "GET", f"/docx/v1/documents/{document_id}/blocks/{document_id}/children?page_size=500")
        count = len(data.get("items") or [])
        if count:
            self.request(
                "DELETE",
                f"/docx/v1/documents/{document_id}/blocks/{document_id}/children/batch_delete",
                {"start_index": 0, "end_index": count})
        self.docx_append_text(document_id, lines)

    # ---- drive import（markdown → docx）----
    def upload_media(self, file_name: str, content: bytes) -> str:
        boundary = uuid.uuid4().hex
        fields = {
            "file_name": file_name,
            "parent_type": "ccm_import_open",
            "parent_node": "",
            "size": str(len(content)),
        }
        body = b""
        for k, v in fields.items():
            body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n"
                     ).encode()
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                 f"filename=\"{file_name}\"\r\nContent-Type: application/octet-stream\r\n\r\n"
                 ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
        token = self.tenant_token()
        r = self._t("POST", f"{self._base}/drive/v1/medias/upload_all", None,
                    {"Authorization": f"Bearer {token}",
                     "Content-Type": f"multipart/form-data; boundary={boundary}"},
                    raw=body)
        j = r["json"]
        if j.get("code", -1) != 0:
            raise FeishuError(f"upload_all 失败: code={j.get('code')} msg={j.get('msg')}")
        return j["data"]["file_token"]

    def import_markdown(self, file_token: str, title: str,
                        wiki_space_id: str = "", parent_node_token: str = "") -> str:
        payload: dict = {
            "file_extension": "md",
            "file_token": file_token,
            "type": "docx",
            "file_name": title,
        }
        if wiki_space_id:
            payload["point"] = {"mount_type": "WIKI", "mount_key": wiki_space_id}
            if parent_node_token:
                payload["point"]["parent_node_token"] = parent_node_token
        data = self.request("POST", "/drive/v1/import_tasks", payload)
        ticket = data["ticket"]
        for _ in range(30):
            result = self.request("GET", f"/drive/v1/import_tasks/{ticket}")
            status = result.get("result", {}).get("status", "")
            if status == "done":
                return result["result"]["token"]
            if status == "failed":
                raise FeishuError(f"导入任务失败: {result}")
            time.sleep(1)
        raise FeishuError("导入任务轮询超时")
