"""RouterClient 与 feishu_feedback 的 v2.2 语义（FakeRouterClient 替身）。

覆盖：feedback 推拉（项目 wiki 空间 feedback 子树）、防循环、脱敏、
RouterClient 的空间一致性校验与 project_id 必填（SPEC v2.2 §4）。
"""
from __future__ import annotations

import pytest

from conftest import FakeRouterClient
from baichuan import feedback as fbmod
from baichuan.carriers.router_client import FeishuError, RouterClient
from baichuan.feishu_feedback import (
    FEEDBACK_PARENT_TITLE,
    pull_feedback,
    push_feedback,
)


def _with_feedback_parent(fake: FakeRouterClient) -> str:
    """在假空间根级建 feedback 父节点（push 的既有行为），返回其 token。"""
    return fake.wiki_create_node(FEEDBACK_PARENT_TITLE)["node_token"]


def test_push_pending_and_idempotent(repo, make_feedback):
    make_feedback(scenario="第一条反馈")
    make_feedback(scenario="第二条反馈")
    fake = FakeRouterClient()
    cfg = {}

    dry = push_feedback(repo, fake, cfg, dry_run=True)
    assert len(dry["would_push"]) == 2
    assert fake.nodes == {}  # dry-run 不建父节点

    s = push_feedback(repo, fake, cfg, dry_run=False)
    assert len(s["pushed"]) == 2 and not s["failed"]
    assert s["space_id"] == fake.space_id
    statuses = {r.get("sync_status") for _, r in fbmod.iter_feedback(repo)}
    assert statuses == {"pushed"}
    # 结构：feedback 父节点 + 两个反馈文档 + 索引
    parent = fake.wiki_list_nodes("")
    assert len(parent) == 1 and parent[0]["title"] == FEEDBACK_PARENT_TITLE
    children = fake.wiki_list_nodes(parent[0]["node_token"])
    assert len(children) == 3
    assert sum(1 for n in children if n["title"].startswith("反馈索引")) == 1

    again = push_feedback(repo, fake, cfg, dry_run=False)
    assert again["pushed"] == [] and again["would_push"] == []


def test_pull_external_and_loop_prevention(repo):
    fake = FakeRouterClient()
    parent = _with_feedback_parent(fake)
    fake.add_external_doc(parent, "外部成员反馈", "知识库里没有覆盖如何配置代理的问题")
    cfg = {}

    dry = pull_feedback(repo, fake, cfg, dry_run=True)
    assert dry["would_pull"] == 1
    assert fbmod.iter_feedback(repo) == []

    s = pull_feedback(repo, fake, cfg, dry_run=False)
    assert len(s["pulled"]) == 1
    recs = fbmod.iter_feedback(repo)
    assert len(recs) == 1
    rec = recs[0][1]
    assert rec["source_agent"] == "feishu-external"
    assert rec["issue_type"] == "missing"  # 命中“没有”关键词
    assert rec["sync_status"] == "pulled"

    again = pull_feedback(repo, fake, cfg, dry_run=False)
    assert again["pulled"] == [] and again["would_pull"] == 0


def test_pull_skipped_when_parent_missing(repo):
    fake = FakeRouterClient()  # 无 feedback 父节点
    s = pull_feedback(repo, fake, {}, dry_run=False)
    assert s["pulled"] == []
    assert "skipped" in s


def test_pulled_never_repushed(repo):
    fake = FakeRouterClient()
    parent = _with_feedback_parent(fake)
    fake.add_external_doc(parent, "外部反馈", "缺少某个知识点")
    pull_feedback(repo, fake, {}, dry_run=False)
    s = push_feedback(repo, fake, {}, dry_run=False)
    assert s["would_push"] == []


def test_push_redacts_sensitive_feedback(repo, make_feedback):
    make_feedback(scenario="包含 token=scenario-secret 的反馈",
                  raw_context="api_key=context-secret")
    fake = FakeRouterClient()
    push_feedback(repo, fake, {}, dry_run=False)

    sent = "\n".join("\n".join(lines) for lines in fake.docs.values())
    assert "scenario-secret" not in sent
    assert "context-secret" not in sent
    assert "[REDACTED]" in sent


# ----------------------------------------------------------------------
# RouterClient 单元语义
# ----------------------------------------------------------------------

def test_router_client_requires_project_id():
    with pytest.raises(FeishuError):
        RouterClient({"name": "fs", "type": "feishu", "space_id": "sp1"})


def test_router_client_space_mismatch_rejected():
    class _Port:
        def resolve_route(self, project_id):
            return {"space_id": "sp_route"}

    client = RouterClient({"name": "fs", "project_id": "p1"},
                          port=_Port())
    assert client.space_id == "sp_route"  # 仓库未声明 → 走路由
    with pytest.raises(FeishuError):
        client.require_space("sp_other")


def test_router_client_delegates_wiki_ops():
    calls: list[tuple] = []

    class _Port:
        def wiki_create_node(self, project_id, title, parent_node_token="", obj_type="docx"):
            calls.append(("create", project_id, title, parent_node_token))
            return {"node": {"node_token": "nd1", "obj_token": "doc1"}}

        def docx_append_text(self, project_id, document_id, lines):
            calls.append(("append", document_id, tuple(lines)))

        def docx_read(self, project_id, document_id):
            return "内容"

    client = RouterClient({"name": "fs", "project_id": "p1"}, port=_Port())
    node = client.wiki_create_node("标题", parent_node_token="nd0")
    assert node["node_token"] == "nd1"
    client.docx_append_text("doc1", ["a"])
    assert client.docx_read("doc1") == "内容"
    assert calls == [("create", "p1", "标题", "nd0"), ("append", "doc1", ("a",))]


def test_bridge_port_call_is_loop_aware(monkeypatch):
    """BUG-002：MCP 服务端的事件循环线程里 _call 不得 asyncio.run 撞车。

    用替身 _with_client 隔离 router 连接，只验证循环检测 + 线程切换。
    """
    import asyncio

    from baichuan.carriers.feishu_bitable import BridgePort

    port = BridgePort.__new__(BridgePort)

    async def fake_with_client(operation):
        await asyncio.sleep(0)
        return "ok"

    monkeypatch.setattr(port, "_with_client", fake_with_client)

    async def main():
        return port._call(object())   # 事件循环运行中 → 必须切线程执行

    assert asyncio.run(main()) == "ok"
    assert port._call(object()) == "ok"  # 无循环 → 原路径


def _set_manifest(monkeypatch, manifest):
    import json as _json

    monkeypatch.setenv("BAICHUAN_KB_REPOSITORIES", _json.dumps(manifest))
    monkeypatch.setenv("FEISHU_ROUTER_ACCESS_KEY", "test-key")
    monkeypatch.delenv("BAICHUAN_KB_DEFAULT_REPO", raising=False)


def test_default_client_prefers_primary(monkeypatch):
    from baichuan.carriers.router_client import default_client

    _set_manifest(monkeypatch, [
        {"name": "proj-a", "type": "feishu", "project_id": "pa"},
        {"name": "proj-b", "role": "primary", "type": "feishu", "project_id": "pb"},
    ])
    assert default_client().repo_name == "proj-b"


def test_default_client_falls_back_to_first_enabled_without_primary(monkeypatch):
    from baichuan.carriers.router_client import default_client

    _set_manifest(monkeypatch, [
        {"name": "proj-a", "type": "feishu", "project_id": "pa"},
        {"name": "proj-b", "type": "feishu", "project_id": "pb"},
    ])
    assert default_client().repo_name == "proj-a"


def test_default_client_env_override_and_bad_name(monkeypatch):
    import pytest

    from baichuan.carriers.router_client import FeishuError, default_client

    _set_manifest(monkeypatch, [
        {"name": "proj-a", "type": "feishu", "project_id": "pa"},
        {"name": "proj-b", "type": "feishu", "project_id": "pb"},
    ])
    monkeypatch.setenv("BAICHUAN_KB_DEFAULT_REPO", "proj-b")
    assert default_client().repo_name == "proj-b"
    monkeypatch.setenv("BAICHUAN_KB_DEFAULT_REPO", "nope")
    with pytest.raises(FeishuError, match="未匹配"):
        default_client()


def test_bridge_port_endpoint_ignores_repo_url(monkeypatch):
    """反馈 ②：仓库 url 是知识库地址记录，不再被当作 router 端点。"""
    from baichuan.carriers.feishu_bitable import BridgePort

    monkeypatch.setenv("FEISHU_ROUTER_ENDPOINT", "http://127.0.0.1:8765")
    port = BridgePort({"name": "a", "url": "https://example.feishu.cn/wiki/741203"})
    assert port._endpoint == "http://127.0.0.1:8765"

    monkeypatch.delenv("FEISHU_ROUTER_ENDPOINT")
    port = BridgePort({"name": "a", "url": "https://example.feishu.cn/wiki/741203"})
    assert port._endpoint == ""  # 空端点 = stdio 拉起 router，而非把知识库 URL 当端点


def test_push_target_resolves_per_space_not_cache(repo, make_feedback):
    """新-D/L12：缓存的 parent_node 只作同空间加速，换空间必须重新解析。

    旧实现无条件信缓存：在 sa 推过一次后，推 sb 的 feedback 会落到 sa 的
    父节点下（通道被钉死）。本用例复刻该事故序列。
    """
    import json as _json

    from baichuan.paths import Layout

    make_feedback(scenario="第一条反馈")
    fa = FakeRouterClient(space_id="sa", project_id="pa")
    fb = FakeRouterClient(space_id="sb", project_id="pb")
    cfg = {}
    push_feedback(repo, fa, cfg)

    rec2 = make_feedback(scenario="第二条反馈")
    r = push_feedback(repo, fb, cfg)
    assert r["pushed"] == [rec2["feedback_id"]]

    parent_b = next(n for n in fb.nodes.values()
                    if n["title"] == FEEDBACK_PARENT_TITLE)["node_token"]
    child = next(n for n in fb.nodes.values() if rec2["feedback_id"] in n["title"])
    assert child["parent_node_token"] == parent_b
    # parent_b 在 fb 内被创建/解析：旧实现缓存优先时 fb 侧根本不会有父节点节点
    assert parent_b in fb.nodes

    state = _json.loads(Layout(repo).sync_state.read_text(encoding="utf-8"))
    assert set(state["feedback"]["spaces"]) == {"sa", "sb"}


def test_push_warns_on_legacy_flat_cache(repo, make_feedback):
    """旧格式 state（扁平 parent_node、无 spaces 桶）首次推送给出告警。"""
    import json as _json

    from baichuan.paths import Layout
    from baichuan.state_file import write_json_atomic

    make_feedback(scenario="遗留缓存")
    lay = Layout(repo)
    state = _json.loads(lay.sync_state.read_text(encoding="utf-8")) \
        if lay.sync_state.is_file() else {"version": 1, "feedback": {"pushed": {}, "pulled": {}, "index_doc": None}, "kb": {}}
    state["feedback"]["parent_node"] = "legacy-node-from-other-space"
    write_json_atomic(lay.sync_state, state)

    fake = FakeRouterClient(space_id="sa", project_id="pa")
    r = push_feedback(repo, fake, {}, dry_run=True)
    assert r["warnings"], "旧版扁平缓存应触发告警"


def test_bridge_port_selects_key_by_tenant(monkeypatch):
    """SPEC_D59 需求二：声明 tenant 的仓库用 FEISHU_ROUTER_ACCESS_KEY_<TENANT>。"""
    from baichuan.carriers.feishu_bitable import BridgePort

    monkeypatch.setenv("FEISHU_ROUTER_ACCESS_KEY", "global-key")
    monkeypatch.setenv("FEISHU_ROUTER_ACCESS_KEY_PROJ001", "branch-key")

    port = BridgePort({"name": "a", "tenant": "proj001"})
    assert port._key == "branch-key"      # 判据 6：按租户选 key
    port = BridgePort({"name": "b"})
    assert port._key == "global-key"      # 未声明 tenant：全局 key（旧行为）


def test_bridge_port_tenant_missing_key_fails_closed(monkeypatch):
    """判据 5：声明 tenant 但未配该租户 key -> 明确报错，不回退全局 key。"""
    import pytest

    from baichuan.carriers.feishu_bitable import BridgePort

    monkeypatch.setenv("FEISHU_ROUTER_ACCESS_KEY", "global-key")
    monkeypatch.delenv("FEISHU_ROUTER_ACCESS_KEY_PROJ001", raising=False)
    with pytest.raises(ValueError, match="FEISHU_ROUTER_ACCESS_KEY_PROJ001"):
        BridgePort({"name": "a", "tenant": "proj001"})
