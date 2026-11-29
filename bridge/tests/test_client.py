"""客户端适配器测试：用假 MCP 会话，不连真 router。"""

from __future__ import annotations

import asyncio
import json

import pytest

from feishu_bridge.client import McpRouterClient, extract_payload
from feishu_bridge.errors import ContractViolation, RouterCallError
from feishu_bridge.types import Envelope


class _Text:
    def __init__(self, text):
        self.text = text


class _Result:
    """模拟 MCP 的 CallToolResult。"""

    def __init__(self, payload, structured=None):
        self.content = [_Text(json.dumps(payload, ensure_ascii=False))]
        self._structured = structured

    @property
    def structuredContent(self):
        return self._structured


class _StructuredOnly:
    def __init__(self, structured):
        self.content = []
        self.structuredContent = structured


class FakeSession:
    def __init__(self, payload=None, error=None):
        self.calls = []
        self.payload = payload if payload is not None else {"ok": True}
        self.error = error

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.error is not None:
            return _Result(self.error)
        return _Result(self.payload)


def _run(coro):
    return asyncio.run(coro)


def test_call_passes_tool_and_arguments():
    session = FakeSession({"ok": True, "project_id": "proj_001"})
    client = McpRouterClient(session)
    env = _run(client.resolve_route("proj_001"))
    assert session.calls == [("resolve_route", {"project_id": "proj_001"})]
    assert env.ok
    assert env.data["project_id"] == "proj_001"


def test_nine_semantic_methods_map_to_contract_tools():
    session = FakeSession({"ok": True})
    client = McpRouterClient(session)
    _run(client.resolve_route("p"))
    _run(client.get_pending_messages("p", 5))
    _run(client.bind_chat_to_project("c", "p", True))
    _run(client.update_message_status(["m1"], "done"))
    _run(client.list_projects("all"))
    _run(client.get_project_by_chat("c"))
    _run(client.list_records("p", "metric_long"))
    _run(client.append_record("p", "metric_long", {"a": 1}))
    _run(client.update_record("p", "metric_long", "rec1", {"a": 1}))
    names = [name for name, _ in session.calls]
    assert names == [
        "resolve_route",
        "get_pending_messages",
        "bind_chat_to_project",
        "update_message_status",
        "list_projects",
        "get_project_by_chat",
        "list_records",
        "append_record",
        "update_record",
    ]
    # v2.1 的九个语义方法仍一一映射契约工具（全集已扩到 16 个）
    assert set(names) < set(client.tool_names())


def test_wiki_semantic_methods_map_to_contract_tools():
    """v2.2：七个 wiki/docx 方法映射契约工具（SPEC v2.2 §5）。"""
    session = FakeSession({"ok": True})
    client = McpRouterClient(session)
    _run(client.wiki_list_nodes("p"))
    _run(client.wiki_create_node("p", "标题"))
    _run(client.wiki_update_node_title("p", "nd_1", "新标题"))
    _run(client.wiki_tree("p"))
    _run(client.docx_read("p", "doc_1"))
    _run(client.docx_append_text("p", "doc_1", ["a"]))
    _run(client.docx_replace_text("p", "doc_1", ["b"]))
    names = [name for name, _ in session.calls]
    assert names == [
        "wiki_list_nodes",
        "wiki_create_node",
        "wiki_update_node_title",
        "wiki_tree",
        "docx_read",
        "docx_append_text",
        "docx_replace_text",
    ]
    assert set(names) < set(client.tool_names())


def test_error_envelope_raise_for_status():
    session = FakeSession(
        {"ok": False, "error": {"code": "ACCESS_DENIED", "message": "越权"}}
    )
    client = McpRouterClient(session)
    env = _run(client.resolve_route("p"))
    assert not env.ok
    assert env.error.code == "ACCESS_DENIED"
    with pytest.raises(RouterCallError) as excinfo:
        env.raise_for_status()
    assert excinfo.value.code == "ACCESS_DENIED"


def test_unknown_tool_is_rejected():
    client = McpRouterClient(FakeSession())
    with pytest.raises(ContractViolation):
        _run(client.call("no_such_tool", {}))


def test_strict_mode_rejects_bad_envelope():
    session = FakeSession({"project_id": "p"})
    client = McpRouterClient(session)
    with pytest.raises(ContractViolation):
        _run(client.resolve_route("p"))


def test_extract_payload_variants():
    assert extract_payload({"ok": True}) == {"ok": True}
    assert extract_payload(_StructuredOnly({"ok": True})) == {"ok": True}
    assert extract_payload(_StructuredOnly({"result": {"ok": True}})) == {"ok": True}
    assert extract_payload(_Result({"ok": True})) == {"ok": True}
    with pytest.raises(ContractViolation):
        extract_payload(None)
    with pytest.raises(ContractViolation):
        extract_payload(_Text("not json"))
