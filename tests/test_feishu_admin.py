"""scripts/feishu_admin.py 运维直连客户端测试（fake transport）。

该客户端不属于插件运行时（SPEC v2.2 §4.7），仅服务 live 引导/巡检脚本。
feedback 推拉语义见 test_router_client.py。
"""
from __future__ import annotations

import pytest

import sys as _sys; from pathlib import Path as _P
_sys.path.insert(0, str(_P(__file__).resolve().parent.parent / "scripts"))
from feishu_admin import FeishuClient, FeishuError
from baichuan.feishu_feedback import pull_feedback, push_feedback

def test_tenant_token_from_environment_skips_auth_request(monkeypatch):
    from conftest import FakeFeishu

    fake = FakeFeishu()
    monkeypatch.setenv("FEISHU_TENANT_ACCESS_TOKEN", "temporary-test-token")
    client = FeishuClient(transport=fake)
    assert client.tenant_token() == "temporary-test-token"
    assert fake.calls == []


def test_wiki_create_and_list_spaces():
    calls: list[tuple[str, str, dict | None]] = []

    def fake(method, url, payload=None, headers=None, timeout=30, raw=None):
        calls.append((method, url, payload))
        if "tenant_access_token/internal" in url:
            return {"status": 200,
                    "json": {"code": 0, "tenant_access_token": "t", "expire": 7200}}
        if method == "POST":
            return {"status": 200,
                    "json": {"code": 0, "data": {"space": {"space_id": "sp_test"}}}}
        return {"status": 200,
                "json": {"code": 0,
                         "data": {"items": [{"space_id": "sp_test",
                                             "name": "百川测试空间 Baichuan-Test"}],
                                  "has_more": False}}}

    client = FeishuClient(app_id="a", app_secret="b", transport=fake)
    created = client.wiki_create_space("百川测试空间 Baichuan-Test", "测试专用")
    assert created["space"]["space_id"] == "sp_test"
    assert calls[1][0] == "POST" and calls[1][1].endswith("/wiki/v2/spaces")
    assert calls[1][2]["name"] == "百川测试空间 Baichuan-Test"

    spaces = client.wiki_list_spaces()
    assert spaces[0]["space_id"] == "sp_test"
    assert calls[2][0] == "GET" and "/wiki/v2/spaces?" in calls[2][1]


def test_wiki_create_node_sends_explicit_node_type():
    # 该租户隐式缺省 node_type 报 99992402（2026-11-27 实机确认），必须显式 origin
    calls: list[tuple[str, str, dict | None]] = []

    def fake(method, url, payload=None, headers=None, timeout=30, raw=None):
        calls.append((method, url, payload))
        if "tenant_access_token/internal" in url:
            return {"status": 200,
                    "json": {"code": 0, "tenant_access_token": "t", "expire": 7200}}
        return {"status": 200,
                "json": {"code": 0, "data": {"node": {"node_token": "nd_t"}}}}

    client = FeishuClient(app_id="a", app_secret="b", transport=fake)
    node = client.wiki_create_node("sp_test", "测试节点")
    assert node["node"]["node_token"] == "nd_t"
    create = calls[1]
    assert create[0] == "POST" and create[1].endswith("/wiki/v2/spaces/sp_test/nodes")
    assert create[2]["node_type"] == "origin"
    assert create[2]["obj_type"] == "docx"
    assert create[2]["title"] == "测试节点"
    assert "parent_node_token" not in create[2]


# ---- 部署加固：token 缓存 / 失效重鉴 / 瞬态重试 ----

def _auth_then(handler, auth_calls: dict):
    """fake transport 骨架：auth 成功，其余交给 handler。"""
    def fake(method, url, payload=None, headers=None, timeout=30, raw=None):
        if "tenant_access_token/internal" in url:
            auth_calls["n"] += 1
            return {"status": 200,
                    "json": {"code": 0, "tenant_access_token": f"t{auth_calls['n']}",
                             "expire": 7200}}
        return handler(method, url, payload, headers or {})
    return fake


def test_tenant_token_cached_until_expiry(monkeypatch):
    import time as _t

    auth = {"n": 0}
    client = FeishuClient(app_id="a", app_secret="b",
                          transport=_auth_then(lambda *a: {"status": 200, "json": {"code": 0, "data": {}}}, auth))
    monkeypatch.setattr(_t, "sleep", lambda s: None)
    client.request("GET", "/x")
    client.request("GET", "/x")
    assert auth["n"] == 1  # 缓存命中，不再换取

    real = _t.time()
    monkeypatch.setattr(_t, "time", lambda: real + 8000)  # 越过 expire-60 窗口
    client.request("GET", "/x")
    assert auth["n"] == 2  # 过期后自动重取


def test_reauth_once_on_token_invalid():
    auth = {"n": 0}
    seen_tokens: list[str] = []

    def handler(method, url, payload, headers):
        seen_tokens.append(headers.get("Authorization", ""))
        if headers.get("Authorization") == "Bearer t1":
            return {"status": 200, "json": {"code": 99991668, "msg": "token invalid"}}
        return {"status": 200, "json": {"code": 0, "data": {"ok": 1}}}

    client = FeishuClient(app_id="a", app_secret="b", transport=_auth_then(handler, auth))
    data = client.request("GET", "/x")
    assert data == {"ok": 1}
    assert auth["n"] == 2            # 重鉴了一次
    assert seen_tokens == ["Bearer t1", "Bearer t2"]


def test_retry_on_transient_status_then_success(monkeypatch):
    import time as _t

    auth = {"n": 0}
    attempts = {"n": 0}
    responses = iter([
        {"status": 429, "json": {"code": 99991400, "msg": "rate limit"}},
        {"status": 200, "json": {"code": 0, "data": {"ok": 1}}},
    ])

    def handler(method, url, payload, headers):
        attempts["n"] += 1
        return next(responses)

    monkeypatch.setattr(_t, "sleep", lambda s: None)
    client = FeishuClient(app_id="a", app_secret="b", transport=_auth_then(handler, auth))
    assert client.request("GET", "/x") == {"ok": 1}
    assert attempts["n"] == 2


def test_no_retry_on_business_error():
    auth = {"n": 0}
    attempts = {"n": 0}

    def handler(method, url, payload, headers):
        attempts["n"] += 1
        return {"status": 200, "json": {"code": 99991672, "msg": "no permission"}}

    client = FeishuClient(app_id="a", app_secret="b", transport=_auth_then(handler, auth))
    with pytest.raises(FeishuError):
        client.request("GET", "/x")
    assert attempts["n"] == 1  # 权限类错误不重试


def test_connection_error_retried_then_success(monkeypatch):
    import time as _t

    auth = {"n": 0}
    attempts = {"n": 0}

    def handler(method, url, payload, headers):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise OSError("connection reset")
        return {"status": 200, "json": {"code": 0, "data": {"ok": 1}}}

    monkeypatch.setattr(_t, "sleep", lambda s: None)
    client = FeishuClient(app_id="a", app_secret="b", transport=_auth_then(handler, auth))
    assert client.request("GET", "/x") == {"ok": 1}
    assert attempts["n"] == 2


def test_connection_error_exhausts_attempts(monkeypatch):
    import time as _t

    auth = {"n": 0}
    attempts = {"n": 0}

    def handler(method, url, payload, headers):
        attempts["n"] += 1
        raise OSError("conn refused")

    monkeypatch.setattr(_t, "sleep", lambda s: None)
    client = FeishuClient(app_id="a", app_secret="b", transport=_auth_then(handler, auth))
    with pytest.raises(OSError):
        client.request("GET", "/x")
    assert attempts["n"] == 3  # MAX_ATTEMPTS 封顶
