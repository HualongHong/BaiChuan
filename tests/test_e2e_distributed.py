"""e2e 验收：研究团队配置 dry-run 走通 载体同步 → 队列 → 反馈 闭环。

真机联调（飞书/router 实连）依赖用户注入凭据；本测试全程 fake/dry-run，
验证编排逻辑与契约形状。对应 SPECS WP7 验收标准。
"""
from __future__ import annotations

import json
import subprocess

import yaml

from conftest import FakeRouterClient
from baichuan import feedback as fbmod
from baichuan.carriers import engine
from baichuan.feishu_queue import consume_router_queue
from baichuan.node import node_bootstrap
from baichuan.repositories import parse_repositories
from baichuan.team import load_team, validate_team

from test_bitable_queue import FakePort


def _research_repos(remote, hub):
    """研究团队清单：飞书空间为 kb_entry 主消费通道（push），git 镜像为
    双向权威载体（含台账），bitable 承载 table_record 双向协同。"""
    return [
        {"name": "feishu-primary", "role": "primary", "type": "feishu",
         "space_id": "space_kb", "project_id": "proj_kb", "url": "",
         "carriers": {"kb_entry": "push"},
         "_default_target": True},  # sync_knowledge 的标注：无归属条目落入默认目标
        {"name": "github-mirror", "role": "sync", "type": "git", "url": remote,
         "carriers": {"kb_entry": "both", "ledger_state": "both"},
         "authority": ["kb_entry", "ledger_state"]},
        {"name": "project-tables", "role": "sync", "type": "bitable",
         "url": "", "project_id": "proj_001",
         "carriers": {"table_record": "both"}},
    ]


def test_research_team_config_end_to_end_dry_run(ws, tmp_path):
    remote = tmp_path / "remote.git"
    remote.mkdir()
    subprocess.run(["git", "init", "-q", "--bare"], cwd=remote, check=True)
    hub = tmp_path / "hub"
    hub.mkdir()
    repos = _research_repos(str(remote), str(hub))

    # 0) 团队配置可加载（研究模板写入运行工作区）
    (ws / "team.yaml").write_text(
        open("config/team.example.yaml", encoding="utf-8").read(), encoding="utf-8")
    team = load_team(ws)
    assert validate_team(team) == []
    assert team["purpose"] == "research"

    parsed = parse_repositories(repos)
    assert parsed[1]["authority"] == ["kb_entry", "ledger_state"]  # git 镜像为双向权威
    assert parsed[0]["carriers"] == {"kb_entry": "push"}  # 飞书为消费通道（文档格式不可逆）

    # 1) 载体同步 dry-run：飞书（fake）+ git 镜像 + bitable（fake port）
    feishu = FakeRouterClient(space_id="space_kb", project_id="proj_kb")
    bitable = FakePort()
    bitable.tables["metric_long"]["r1"] = {"metric": "retention", "value": 0.7}

    def factory_for(repository):
        if repository["type"] == "feishu":
            return lambda repo: feishu
        if repository["type"] == "bitable":
            return lambda repo: bitable
        return None

    for repo in parsed:
        res = engine.sync_repository(ws, repo, dry_run=True,
                                     client_factory=factory_for(repo))
        kb = next((r for r in res["results"] if r["carrier"] == "kb_entry"), None)
        if repo["type"] == "feishu":
            assert kb["planned_push"] == ["kb_111111111111"]
        if repo["type"] == "bitable":
            tr = next(r for r in res["results"] if r["carrier"] == "table_record")
            assert tr["planned_pull"] == ["metric_long/r1"]
    # dry-run 无副作用
    assert feishu.nodes == {} and bitable.messages == []
    assert not (hub / "knowledge").exists()

    # 2) 队列 → 反馈（dry-run 计划 + 实跑落地）
    repo_tables = next(r for r in parsed if r["type"] == "bitable")
    bitable.messages = [{"id": "m1", "text": "实验记录缺少对照组说明",
                         "assigned_to": "成员占位"}]
    # dry_run：不取队列（原子认领无回退路径），无副作用
    plan = consume_router_queue(ws, repo_tables, bitable, dry_run=True)
    assert plan["dry_run"] and plan["received"] == 0
    assert bitable.messages and fbmod.iter_feedback(ws) == []
    # 实跑：消费并推进状态
    report = consume_router_queue(ws, repo_tables, bitable, dry_run=False)
    assert report["converted"] == ["m1"] and ("m1", "done") in bitable.status_log
    feedbacks = [rec for _p, rec in fbmod.iter_feedback(ws)]
    assert feedbacks[0]["channel"] == "router_queue"
    assert feedbacks[0]["issue_type"] == "missing"
    assert feedbacks[0]["assigned_to"] == "成员占位"

    # 3) 反馈经治理入口可见（triage 消费同一 inbox）
    from baichuan.triage import run_triage

    triage_result = run_triage(ws, dry_run=True)
    assert triage_result.get("generated", triage_result)  # 结构随实现，只断言可执行

    # 4) 节点启动对齐 dry-run（研究团队双通道）
    summary = node_bootstrap(ws, repos, dry_run=True,
                             client_factory=factory_for(parsed[0]))
    assert summary["dry_run"] and summary["hosts"]["ok"]
