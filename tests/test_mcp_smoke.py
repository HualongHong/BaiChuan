"""MCP 协议冒烟：真实 subprocess 启动两个 stdio server，走 JSON-RPC。"""
from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest

from baichuan.paths import Layout

ROOT = Path(__file__).resolve().parent.parent


class JsonRpcClient:
    def __init__(self, script: str, env_root: Path):
        env = os.environ.copy()
        env["BAICHUAN_ROOT"] = str(env_root)
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / script)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=env, text=True, bufsize=1,
        )
        self._id = 0

    def request(self, method: str, params: dict | None = None, timeout: float = 60.0) -> dict:
        self._id += 1
        mid = self._id
        msg: dict = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        deadline = time.time() + timeout
        while time.time() < deadline:
            ready, _, _ = select.select([self.proc.stdout], [], [], max(0.1, deadline - time.time()))
            if not ready:
                continue
            line = self.proc.stdout.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                m = json.loads(line)
            except json.JSONDecodeError:
                continue
            if m.get("id") == mid:
                return m
        raise TimeoutError(f"{method} 响应超时")

    def notify(self, method: str, params: dict | None = None) -> None:
        msg: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def close(self) -> None:
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def _handshake(client: JsonRpcClient) -> dict:
    init = client.request("initialize", {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "baichuan-test", "version": "0.1.0"},
    })
    assert "result" in init, init
    client.notify("notifications/initialized")
    return init["result"]


def test_kb_feedback_server(repo):
    client = JsonRpcClient("kb-feedback/server.py", repo)
    try:
        result = _handshake(client)
        instructions = result.get("instructions", "")
        assert "submit_feedback" in instructions and "不要直接修改知识库" in instructions

        tools = client.request("tools/list")["result"]["tools"]
        names = {t["name"] for t in tools}
        assert {"submit_feedback", "record_usage"} <= names

        r = client.request("tools/call", {
            "name": "submit_feedback",
            "arguments": {
                "issue_type": "missing",
                "scenario": "MCP 冒烟：遇到一个未被覆盖的问题",
                "suggested_fix": "记录这条经验",
            },
        })
        text = r["result"]["content"][0]["text"]
        assert "feedback 已受理" in text
        # 未配置飞书 → 仅本地暂存
        assert "未配置飞书" in text
        assert list(Layout(repo).feedback_inbox.glob("*.json"))

        r = client.request("tools/call", {
            "name": "record_usage",
            "arguments": {"entry_id": "kb_00000000dead", "event": "recalled"},
        })
        assert "已记录" in r["result"]["content"][0]["text"]
    finally:
        client.close()


def test_kb_steward_server(repo):
    client = JsonRpcClient("kb-steward/server.py", repo)
    try:
        result = _handshake(client)
        instructions = result.get("instructions", "")
        assert "steward_run" in instructions and "绝不直接写" in instructions

        tools = client.request("tools/list")["result"]["tools"]
        names = {t["name"] for t in tools}
        expected = {"steward_run", "steward_report", "steward_status", "steward_policy",
                    "steward_inbox", "steward_inbox_resolve", "verify_entry", "kb_import", "kb_export"}
        assert expected <= names

        r = client.request("tools/call", {"name": "steward_status", "arguments": {}})
        import json as _json
        status = _json.loads(r["result"]["content"][0]["text"])
        assert "candidates_待确认" in status

        r = client.request("tools/call", {
            "name": "steward_run",
            "arguments": {"scope": "candidates", "dry_run": True},
        })
        assert "steward_run 完成" in r["result"]["content"][0]["text"]

        r = client.request("tools/call", {
            "name": "kb_export",
            "arguments": {"target": "ima", "dry_run": True},
        })
        assert "[ima]" in r["result"]["content"][0]["text"]
    finally:
        client.close()


def test_steward_run_dry_false_returns_within_timeout(repo):
    """BUG-001 行为回归：MCP 宿主以 stdin=PIPE 起服务端（JsonRpcClient 即如此，
    写端常驻、永不 EOF）。修复前 git 子进程继承该管道死等 EOF，
    steward_run(dry_run=false) 挂死到宿主超时；修复后必须限时返回。"""
    client = JsonRpcClient("kb-steward/server.py", repo)
    try:
        _handshake(client)
        r = client.request("tools/call", {
            "name": "steward_run",
            "arguments": {"scope": "duplicates", "dry_run": False},
        }, timeout=30)
        text = r["result"]["content"][0]["text"]
        assert "steward_run 完成" in text and "dry_run=False" in text
    finally:
        client.close()
