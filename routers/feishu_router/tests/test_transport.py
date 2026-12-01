"""§11.3 MCP 传输测试（2 条，逐条对应 SPEC §11.3）。"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[1]
#: 用当前解释器拉起被测 server：本地 venv 与 CI 的安装环境都能跑通
PYTHON = sys.executable

EXPECTED_TOOLS = [
    "append_record",
    "bind_chat_to_project",
    "docx_append_text",
    "docx_read",
    "docx_replace_text",
    "get_pending_messages",
    "get_project_by_chat",
    "list_projects",
    "list_records",
    "report_progress",  # SPEC v2.3 §6
    "resolve_route",
    "update_message_status",
    "update_record",
    "wiki_create_node",
    "wiki_list_nodes",
    "wiki_tree",
    "wiki_update_node_title",
]

ERROR_CODES = {
    "PROJECT_NOT_FOUND",
    "PROJECT_ARCHIVED",
    "BINDING_CONFLICT",
    "INVALID_STATUS",
    "ANCHOR_VALIDATION_FAILED",
    "REGISTRY_UNAVAILABLE",
    "DB_ERROR",
    "ACCESS_DENIED",
}


def _server_env(db_path: Path) -> dict:
    env = dict(os.environ)
    env["FEISHU_APP_ID"] = "cli_dummy_router_test"
    env["FEISHU_APP_SECRET"] = "dummy_secret_for_test"
    try:  # 包已安装时不需要 PYTHONPATH；未安装才指向仓库根
        import feishu_router as _feishu_router  # noqa: F401
    except ImportError:
        env["PYTHONPATH"] = str(REPO_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    env.pop("FEISHU_REGISTRY_BASE_TOKEN", None)
    env.pop("FEISHU_REGISTRY_TABLE_ID", None)
    return env


def _payload(result) -> dict:
    structured = getattr(result, "structuredContent", None)
    if structured:
        return structured.get("result", structured)
    return json.loads(result.content[0].text)


def _wait_for_port(host: str, port: int, timeout: float = 45.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1.0):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def test_stdio_lists_all_tools_and_calls_resolve_route(tmp_path):
    """stdio 模式下列出全部工具并成功调用 resolve_route。"""

    async def run():
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=PYTHON,
            args=[
                "-m",
                "feishu_router",
                "--db-path",
                str(tmp_path / "stdio.db"),
                "--registry-app-token",
                "bascn_dummy",
                "--registry-table-id",
                "tblDummy",
            ],
            env=_server_env(tmp_path / "stdio.db"),
            cwd=str(REPO_DIR),
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                assert sorted(t.name for t in listed.tools) == EXPECTED_TOOLS

                result = await session.call_tool("resolve_route", {"project_id": "proj_001"})
                payload = _payload(result)
                # 本地无注册表缓存、且远端不可达 -> 结构化错误（而不是抛异常）
                assert payload["ok"] is False
                assert payload["error"]["code"] in ERROR_CODES
                assert payload["error"]["message"]

    asyncio.run(run())


def test_http_client_calls_list_projects(tmp_path):
    """Streamable HTTP 模式下通过 MCP Client 连接 /mcp 完成一次 list_projects 调用。"""
    port = 8794
    process = subprocess.Popen(
        [
            PYTHON,
            "-m",
            "feishu_router",
            "--transport",
            "http",
            "--http-host",
            "127.0.0.1",
            "--http-port",
            str(port),
            "--db-path",
            str(tmp_path / "http.db"),
            "--registry-app-token",
            "bascn_dummy",
            "--registry-table-id",
            "tblDummy",
        ],
        cwd=str(REPO_DIR),
        env=_server_env(tmp_path / "http.db"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert _wait_for_port("127.0.0.1", port), "HTTP 服务未在超时内就绪"

        async def run():
            from mcp import ClientSession
            from mcp.client.streamable_http import streamablehttp_client

            url = "http://127.0.0.1:%d/mcp" % port
            async with streamablehttp_client(url) as (read, write, _get_session_id):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    assert sorted(t.name for t in listed.tools) == EXPECTED_TOOLS

                    result = await session.call_tool("list_projects", {})
                    payload = _payload(result)
                    assert payload["ok"] is True
                    assert "projects" in payload

        asyncio.run(run())
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()


def _policy_payload(access_key: str) -> dict:
    """ACL 策略文件内容：只存 access key 的 sha256，不存明文。"""
    import hashlib

    digest = hashlib.sha256(access_key.encode("utf-8")).hexdigest()
    return {
        "policies": [
            {
                "key_id": "team-http",
                "key_sha256": digest,
                "tenant_id": "default",
                "projects": ["proj_001"],
                "read_roles": ["artifact_registry", "metric_long"],
                "write_roles": ["metric_long"],
                "disabled": False,
            }
        ]
    }


def _spawn_http(tmp_path, port: int, access_key: str):
    policy_path = tmp_path / "access_policy.json"
    policy_path.write_text(
        json.dumps(_policy_payload(access_key), ensure_ascii=False), encoding="utf-8"
    )
    env = _server_env(tmp_path / "http-auth.db")
    env["FEISHU_ROUTER_ACCESS_KEY"] = access_key
    return subprocess.Popen(
        [
            PYTHON,
            "-m",
            "feishu_router",
            "--transport",
            "http",
            "--http-host",
            "127.0.0.1",
            "--http-port",
            str(port),
            "--db-path",
            str(tmp_path / "http-auth.db"),
            "--registry-app-token",
            "bascn_dummy",
            "--registry-table-id",
            "tblDummy",
            "--access-policy-file",
            str(policy_path),
        ],
        cwd=str(REPO_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def test_http_bearer_identity_is_accepted(tmp_path):
    """10. HTTP 带 Authorization: Bearer 头可正常调用（身份解析优先级 1）。"""
    access_key = "http-test-access-key"
    port = 8796
    process = _spawn_http(tmp_path, port, access_key)
    try:
        assert _wait_for_port("127.0.0.1", port), "HTTP 服务未在超时内就绪"

        async def run():
            from mcp import ClientSession
            from mcp.client.streamable_http import streamablehttp_client

            url = "http://127.0.0.1:%d/mcp" % port
            headers = {"Authorization": "Bearer %s" % access_key}
            async with streamablehttp_client(url, headers=headers) as (read, write, _sid):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    assert sorted(t.name for t in listed.tools) == EXPECTED_TOOLS

                    result = await session.call_tool("list_projects", {})
                    payload = _payload(result)
                    assert payload["ok"] is True, payload
                    assert "projects" in payload

        asyncio.run(run())
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()


def test_http_wrong_bearer_key_returns_access_denied(tmp_path):
    """11. 错误的 key -> ACCESS_DENIED。"""
    access_key = "http-test-access-key"
    port = 8797
    process = _spawn_http(tmp_path, port, access_key)
    try:
        assert _wait_for_port("127.0.0.1", port), "HTTP 服务未在超时内就绪"

        async def run():
            from mcp import ClientSession
            from mcp.client.streamable_http import streamablehttp_client

            url = "http://127.0.0.1:%d/mcp" % port
            headers = {"Authorization": "Bearer wrong-key"}
            async with streamablehttp_client(url, headers=headers) as (read, write, _sid):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool("list_projects", {})
                    payload = _payload(result)
                    assert payload["ok"] is False, payload
                    assert payload["error"]["code"] == "ACCESS_DENIED"

        asyncio.run(run())
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()


def test_stdio_transport_keeps_stdout_free_for_jsonrpc():
    """回归护栏：stdio 下 stdout 只允许承载 MCP 的 JSON-RPC，不能有日志写进去。

    背景：CI 上 4 个 Python 版本的 stdio 用例全挂在
    "ValidationError: 1 validation error for JSONRPCMessage"——
    lark_oapi 的 "[Lark] ... app_id is invalid" 写进了 stdout，
    MCP 客户端把它当 JSON-RPC 解析，抛 BrokenResourceError。
    """
    import logging

    import lark_oapi.core.log  # noqa: F401  确保 "Lark" logger 已初始化

    from feishu_router.config import RouterConfig
    from feishu_router.server import _build_logger

    config = RouterConfig(app_id="cli_x", app_secret="secret", transport="stdio")
    _build_logger(config)

    offenders = []
    for name, obj in list(logging.root.manager.loggerDict.items()):
        if not isinstance(obj, logging.Logger):
            continue
        for handler in obj.handlers:
            if getattr(handler, "stream", None) is sys.stdout:
                offenders.append(name)
    assert offenders == [], ("stdio 下不允许有日志 handler 指向 stdout：%s" % offenders)
