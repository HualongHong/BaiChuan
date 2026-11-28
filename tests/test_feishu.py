"""飞书 feedback 推送/拉取（fake transport）。"""
from __future__ import annotations

import pytest

from hongyan import feedback as fbmod
from hongyan.config import load_config
from hongyan.feishu import FeishuClient, FeishuError
from hongyan.feishu_feedback import pull_feedback, push_feedback

SID = "space_feedback"


def _cfg(repo):
    cfg = load_config(repo)
    cfg["feishu"]["feedback_space_id"] = SID
    return cfg


def test_push_pending_and_idempotent(repo, make_feedback):
    make_feedback(scenario="第一条反馈")
    make_feedback(scenario="第二条反馈")
    from conftest import FakeFeishu

    fake = FakeFeishu()
    client = FeishuClient(app_id="fake", app_secret="fake", transport=fake)
    cfg = _cfg(repo)

    dry = push_feedback(repo, client, cfg, dry_run=True)
    assert len(dry["would_push"]) == 2

    s = push_feedback(repo, client, cfg, dry_run=False)
    assert len(s["pushed"]) == 2 and not s["failed"]
    # 本地记录已标 pushed；远端有文档 + 索引
    statuses = {r.get("sync_status") for _, r in fbmod.iter_feedback(repo)}
    assert statuses == {"pushed"}
    assert fake.docs  # 两个反馈文档 + 索引
    index = [n for n in fake.nodes.values() if n["title"].startswith("反馈索引")]
    assert len(index) == 1

    again = push_feedback(repo, client, cfg, dry_run=False)
    assert again["pushed"] == [] and again["would_push"] == []


def test_pull_external_and_loop_prevention(repo):
    from conftest import FakeFeishu

    fake = FakeFeishu()
    node = fake.add_external_doc(SID, "外部成员反馈", "知识库里没有覆盖如何配置代理的问题")
    client = FeishuClient(app_id="fake", app_secret="fake", transport=fake)
    cfg = _cfg(repo)

    dry = pull_feedback(repo, client, cfg, dry_run=True)
    assert dry["would_pull"] == 1
    assert fbmod.iter_feedback(repo) == []

    s = pull_feedback(repo, client, cfg, dry_run=False)
    assert len(s["pulled"]) == 1
    recs = fbmod.iter_feedback(repo)
    assert len(recs) == 1
    rec = recs[0][1]
    assert rec["source_agent"] == "feishu-external"
    assert rec["issue_type"] == "missing"  # 命中“没有”关键词
    assert rec["sync_status"] == "pulled"

    again = pull_feedback(repo, client, cfg, dry_run=False)
    assert again["pulled"] == [] and again["would_pull"] == 0


def test_missing_space_config_raises(repo, make_feedback):
    from conftest import FakeFeishu

    make_feedback(scenario="x")
    cfg = load_config(repo)  # 未配 feedback_space_id
    with pytest.raises(FeishuError):
        push_feedback(repo, FeishuClient(transport=FakeFeishu()), cfg)


def test_pulled_never_repushed(repo):
    from conftest import FakeFeishu

    fake = FakeFeishu()
    fake.add_external_doc(SID, "外部反馈", "缺少某个知识点")
    cfg = _cfg(repo)
    pull_feedback(repo, FeishuClient(app_id="fake", app_secret="fake", transport=fake), cfg, dry_run=False)
    s = push_feedback(repo, FeishuClient(app_id="fake", app_secret="fake", transport=fake), cfg, dry_run=False)
    assert s["would_push"] == []


def test_tenant_token_from_environment_skips_auth_request(monkeypatch):
    from conftest import FakeFeishu

    fake = FakeFeishu()
    monkeypatch.setenv("FEISHU_TENANT_ACCESS_TOKEN", "temporary-test-token")
    client = FeishuClient(transport=fake)
    assert client.tenant_token() == "temporary-test-token"
    assert fake.calls == []


def test_push_redacts_sensitive_feedback(repo, make_feedback):
    from conftest import FakeFeishu

    make_feedback(scenario="包含 token=scenario-secret 的反馈",
                  raw_context="api_key=context-secret")
    fake = FakeFeishu()
    client = FeishuClient(app_id="fake", app_secret="fake", transport=fake)
    push_feedback(repo, client, _cfg(repo), dry_run=False)

    sent = "\n".join("\n".join(lines) for lines in fake.docs.values())
    assert "scenario-secret" not in sent
    assert "context-secret" not in sent
    assert "[REDACTED]" in sent
    assert "[REDACTED]" in sent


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
                                             "name": "鸿雁测试空间 HongYan-Test"}],
                                  "has_more": False}}}

    client = FeishuClient(app_id="a", app_secret="b", transport=fake)
    created = client.wiki_create_space("鸿雁测试空间 HongYan-Test", "测试专用")
    assert created["space"]["space_id"] == "sp_test"
    assert calls[1][0] == "POST" and calls[1][1].endswith("/wiki/v2/spaces")
    assert calls[1][2]["name"] == "鸿雁测试空间 HongYan-Test"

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
