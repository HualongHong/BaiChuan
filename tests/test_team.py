"""WP4 测试：团队配置校验、认领字段透传、feedback_query、队列竞争语义。"""
from __future__ import annotations

import json

import yaml

from baichuan import feedback as fbmod
from baichuan.feishu_queue import consume_router_queue
from baichuan.team import load_team, validate_team

from test_bitable_queue import FakePort


# ---------- team.py ----------

def test_team_template_is_valid_and_placeholder_only():
    data = yaml.safe_load(open("config/team.example.yaml", encoding="utf-8"))
    assert validate_team(data) == []
    for user in data["users"]:
        assert user["name"].endswith("占位")
        assert "KEY" in user["key_env"] and "=" not in user["key_env"]


def test_team_validation_rejects_bad_roles_and_key_forms():
    errs = validate_team({"schema_version": "team-v1", "users": [
        {"name": "x", "role": "boss"},
        {"name": "y", "role": "member", "key_env": "1BAD"},
        {"name": "z", "role": "member", "key_env": "A" * 80},
    ]})
    assert any("role" in e for e in errs)
    assert any("合法环境变量名" in e for e in errs)
    assert any("形态异常" in e for e in errs)


def test_team_validation_rejects_duplicate_key_env():
    errs = validate_team({"schema_version": "team-v1", "users": [
        {"name": "a", "role": "member", "key_env": "SAME"},
        {"name": "b", "role": "member", "key_env": "SAME"},
    ]})
    assert any("重复" in e for e in errs)


def test_load_team_missing_returns_default(ws):
    team = load_team(ws)
    assert team["schema_version"] == "team-v1"
    assert team["users"] == []


def test_load_team_from_runtime(ws):
    (ws / "team.yaml").write_text(yaml.safe_dump(
        {"schema_version": "team-v1", "team": "T", "users": [
            {"name": "n", "role": "pi", "key_env": "K"}]}, allow_unicode=True),
        encoding="utf-8")
    team = load_team(ws)
    assert team["users"][0]["key_env"] == "K"
    assert validate_team(team) == []


# ---------- 认领字段透传与竞争语义 ----------

def _repo():
    return {"name": "bt", "role": "sync", "type": "bitable", "space_id": "",
            "url": "", "vault": "", "managed_dir": "Baichuan", "enabled": True,
            "carriers": {"table_record": "both"}, "authority": [],
            "project_id": "proj_001"}


def test_queue_passes_assigned_and_claimed_fields(ws, tmp_path):
    port = FakePort()
    port.messages = [{"id": "m1", "text": "缺少内容",
                      "assigned_to": "张成员", "claimed_by": "张成员"}]
    report = consume_router_queue(ws, _repo(), port, dry_run=False)
    assert report["converted"] == ["m1"]
    feedbacks = [rec for _p, rec in fbmod.iter_feedback(ws)]
    assert feedbacks[0]["assigned_to"] == "张成员"
    assert feedbacks[0]["claimed_by"] == "张成员"


def test_queue_race_second_consumer_gets_nothing(ws, tmp_path):
    port = FakePort()
    port.messages = [{"id": "m1", "text": "只应被消费一次"}]
    repo = _repo()
    # 第一个消费者原子认领后，第二个消费者队列已空（router 语义：
    # get_pending_messages 将批次原子置为 processing）
    r1 = consume_router_queue(ws, repo, port, dry_run=False)
    r2 = consume_router_queue(ws, repo, port, dry_run=False)
    assert r1["converted"] == ["m1"]
    assert r2["converted"] == []
    assert [mid for mid, _s in port.status_log].count("m1") == 1


# ---------- feedback_query ----------

def test_feedback_query_filters_by_channel_and_assignee(ws, tmp_path):
    port = FakePort()
    port.messages = [
        {"id": "m1", "text": "甲的问题", "assigned_to": "甲"},
        {"id": "m2", "text": "乙的问题", "assigned_to": "乙"},
    ]
    consume_router_queue(ws, _repo(), port, dry_run=False)
    fbmod.write_feedback(ws, {"issue_type": "missing", "scenario": "本地渠道问题",
                              "source_agent": "kb-feedback", "channel": "local"})

    from baichuan.contract.fixtures import load_servers

    servers = load_servers(ws)
    query = servers["kb-feedback"].feedback_query

    all_router = json.loads(query(channel="router_queue"))
    assert all_router["count"] == 2
    jia = json.loads(query(assigned_to="甲"))
    assert jia["count"] == 1 and jia["items"][0]["assigned_to"] == "甲"
    local = json.loads(query(channel="local"))
    assert local["count"] == 1
    # raw_context 不在查询投影中
    assert "raw_context" not in jia["items"][0]
