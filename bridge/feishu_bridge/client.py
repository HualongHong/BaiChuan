"""MCP 客户端适配器 —— 「插件当 MCP 客户端」这条路线的现成实现。

把 RouterBackend 的九个语义方法，转成对 feishu_router 的 MCP 工具调用。

本模块**只依赖标准库**；需要 MCP SDK 时才在 connect_* 里导入，
因此它可以被直接拷进任何插件仓，不会引入额外依赖。

身份：
- stdio 传输：把 access key 放进子进程环境变量 FEISHU_ROUTER_ACCESS_KEY；
- http 传输：走 Authorization: Bearer <access key> 头。
两种方式都由 router 的 AccessController 解析成 Principal（见契约 identity.v2.1.json）。
"""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from typing import Any, Dict, Mapping, Optional, Sequence

from .contract import TOOL_NAMES, validate_envelope
from .errors import ContractViolation
from .types import Envelope


def extract_payload(result: Any) -> Any:
    """从 MCP 的调用结果里取出业务信封。

    兼容三种形状：
    - structuredContent（SDK 会把字典结果放这里）
    - content[0].text 里的 JSON 字符串
    - 直接就是字典
    """
    if result is None:
        raise ContractViolation("MCP 返回为空")

    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, Mapping) and structured:
        if set(structured.keys()) == {"result"} and isinstance(
            structured["result"], Mapping
        ):
            return structured["result"]
        return structured

    content = getattr(result, "content", None)
    if content:
        first = content[0]
        text = getattr(first, "text", None)
        if text is None and isinstance(first, Mapping):
            text = first.get("text")
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                raise ContractViolation("工具返回不是合法 JSON：%r" % str(text)[:200])

    if isinstance(result, Mapping):
        return result

    raise ContractViolation(
        "无法从 MCP 结果里提取返回体：%r" % type(result).__name__
    )


class McpRouterClient:
    """以 MCP 客户端身份调用 feishu_router。

    用法::

        async with McpRouterClient.connect_stdio(
            "python", ["-m", "feishu_router", "--transport", "stdio"],
            env={"FEISHU_ROUTER_ACCESS_KEY": key},
        ) as client:
            env = await client.resolve_route("proj_001")
            data = env.raise_for_status()
    """

    def __init__(self, session: Any, *, strict: bool = True) -> None:
        self._session = session
        self._strict = strict

    # -- 底层 ----------------------------------------------------------
    async def call(
        self, tool: str, arguments: Optional[Mapping[str, Any]] = None
    ) -> Envelope:
        """调用一个工具，返回信封（不抛异常，除非信封本身违规）。"""
        if tool not in TOOL_NAMES:
            raise ContractViolation("契约里没有这个工具：%s" % tool)
        raw = await self._session.call_tool(tool, dict(arguments or {}))
        envelope = Envelope.from_payload(extract_payload(raw))
        if self._strict:
            validate_envelope(envelope.payload)
        return envelope

    def tool_names(self) -> Sequence[str]:
        return tuple(TOOL_NAMES)

    # -- 九个语义方法 ---------------------------------------------------
    async def resolve_route(self, project_id: str) -> Envelope:
        return await self.call("resolve_route", {"project_id": project_id})

    async def get_pending_messages(self, project_id: str, limit: int = 10) -> Envelope:
        return await self.call(
            "get_pending_messages", {"project_id": project_id, "limit": limit}
        )

    async def bind_chat_to_project(
        self, chat_id: str, project_id: str, overwrite: bool = False
    ) -> Envelope:
        return await self.call(
            "bind_chat_to_project",
            {
                "chat_id": chat_id,
                "project_id": project_id,
                "overwrite": overwrite,
            },
        )

    async def update_message_status(
        self, message_ids: Sequence[str], status: str
    ) -> Envelope:
        return await self.call(
            "update_message_status",
            {"message_ids": list(message_ids), "status": status},
        )

    async def list_projects(self, status: str = "active") -> Envelope:
        return await self.call("list_projects", {"status": status})

    async def get_project_by_chat(self, chat_id: str) -> Envelope:
        return await self.call("get_project_by_chat", {"chat_id": chat_id})

    async def list_records(
        self,
        project_id: str,
        table_role: str,
        page_size: int = 50,
        filter: Optional[Mapping[str, Any]] = None,
        view_id: Optional[str] = None,
    ) -> Envelope:
        arguments: Dict[str, Any] = {
            "project_id": project_id,
            "table_role": table_role,
            "page_size": page_size,
        }
        if filter is not None:
            arguments["filter"] = filter
        if view_id is not None:
            arguments["view_id"] = view_id
        return await self.call("list_records", arguments)

    async def append_record(
        self, project_id: str, table_role: str, fields: Any
    ) -> Envelope:
        return await self.call(
            "append_record",
            {"project_id": project_id, "table_role": table_role, "fields": fields},
        )

    async def update_record(
        self,
        project_id: str,
        table_role: str,
        record_id: str,
        fields: Mapping[str, Any],
    ) -> Envelope:
        return await self.call(
            "update_record",
            {
                "project_id": project_id,
                "table_role": table_role,
                "record_id": record_id,
                "fields": dict(fields),
            },
        )

    # -- v2.2：wiki/docx 受控工具（SPEC v2.2 §3）------------------------
    async def wiki_list_nodes(
        self, project_id: str, parent_node_token: str = ""
    ) -> Envelope:
        return await self.call(
            "wiki_list_nodes",
            {"project_id": project_id, "parent_node_token": parent_node_token},
        )

    async def wiki_create_node(
        self,
        project_id: str,
        title: str,
        parent_node_token: str = "",
        obj_type: str = "docx",
    ) -> Envelope:
        return await self.call(
            "wiki_create_node",
            {
                "project_id": project_id,
                "title": title,
                "parent_node_token": parent_node_token,
                "obj_type": obj_type,
            },
        )

    async def wiki_update_node_title(
        self, project_id: str, node_token: str, title: str
    ) -> Envelope:
        return await self.call(
            "wiki_update_node_title",
            {"project_id": project_id, "node_token": node_token, "title": title},
        )

    async def wiki_tree(self, project_id: str) -> Envelope:
        return await self.call("wiki_tree", {"project_id": project_id})

    async def docx_read(self, project_id: str, document_id: str) -> Envelope:
        return await self.call(
            "docx_read", {"project_id": project_id, "document_id": document_id}
        )

    async def docx_append_text(
        self, project_id: str, document_id: str, lines: Sequence[str]
    ) -> Envelope:
        return await self.call(
            "docx_append_text",
            {
                "project_id": project_id,
                "document_id": document_id,
                "lines": list(lines),
            },
        )

    async def docx_replace_text(
        self, project_id: str, document_id: str, lines: Sequence[str]
    ) -> Envelope:
        return await self.call(
            "docx_replace_text",
            {
                "project_id": project_id,
                "document_id": document_id,
                "lines": list(lines),
            },
        )

    # -- 连接方式 -------------------------------------------------------
    @classmethod
    @asynccontextmanager
    async def connect_stdio(
        cls,
        command: str,
        args: Sequence[str] = (),
        env: Optional[Mapping[str, str]] = None,
    ):
        """以 stdio 方式连到 router 进程。"""
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        merged = dict(os.environ)
        merged.update({k: str(v) for k, v in (env or {}).items()})
        params = StdioServerParameters(
            command=command, args=list(args), env=merged
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield cls(session)

    @classmethod
    @asynccontextmanager
    async def connect_http(
        cls,
        url: str,
        headers: Optional[Mapping[str, str]] = None,
    ):
        """以 Streamable HTTP 方式连到 router。"""
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        async with streamablehttp_client(url, headers=dict(headers or {})) as (
            read,
            write,
            _,
        ):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield cls(session)
