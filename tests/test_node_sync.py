"""WP5 测试：对等节点同步（双目录模拟双节点，经共享 git 仓与 host 目录交换）。"""
from __future__ import annotations

import subprocess

import yaml

from baichuan.entries import read_entry, write_entry
from baichuan.node import check_hosts, node_bootstrap

from conftest import WS_CONFIG, make_ws_entry


def _git_remote(tmp_path, name):
    target = tmp_path / name
    target.mkdir()
    subprocess.run(["git", "init", "-q", "--bare"], cwd=target, check=True)
    return target


def _ws_with_team(tmp_path, name, hosts=None):
    root = tmp_path / name
    (root / "knowledge" / "domain").mkdir(parents=True)
    (root / "kb-config.yaml").write_text(WS_CONFIG, encoding="utf-8")
    team = {"schema_version": "team-v1", "team": "T", "hosts": hosts or []}
    (root / "team.yaml").write_text(yaml.safe_dump(team, allow_unicode=True),
                                    encoding="utf-8")
    return root


def _repos(remote: str, hub: str):
    return [
        {"name": "hub", "role": "primary", "type": "host", "url": hub,
         "carriers": {"kb_entry": "both", "ledger_state": "both"},
         "authority": ["kb_entry"]},
        {"name": "mirror", "role": "sync", "type": "git", "url": remote,
         "carriers": {"kb_entry": "both", "ledger_state": "both"}},
    ]


def _seed_entry(root, eid, title, body="正文"):
    fm, text = make_ws_entry(eid, title, body)
    write_entry(root / "knowledge" / "domain" / f"{eid}_{title}.md", fm, text)


def test_two_nodes_converge_via_shared_repos(tmp_path):
    remote = _git_remote(tmp_path, "remote.git")
    hub = tmp_path / "hubdir"
    hub.mkdir()
    repos = _repos(str(remote), str(hub))

    node_a = _ws_with_team(tmp_path, "nodeA")
    _seed_entry(node_a, "kb_aaaaaaaaaaaa", "甲的条目", "甲写的内容")
    (node_a / ".steward").mkdir(exist_ok=True)
    (node_a / ".steward" / "ledger.jsonl").write_text('{"a": 1}\n', encoding="utf-8")

    # A 首同步：推送全量
    res_a1 = node_bootstrap(node_a, repos, dry_run=False)
    assert res_a1["ok"] and res_a1["failed"] == 0

    # B 上线（空库）：bootstrap 拉取 A 的条目与台账
    node_b = _ws_with_team(tmp_path, "nodeB")
    res_b1 = node_bootstrap(node_b, repos, dry_run=False)
    assert res_b1["ok"]
    pulled = (node_b / "knowledge" / "domain" / "kb_aaaaaaaaaaaa_甲的条目.md")
    assert pulled.is_file()
    assert "甲写的内容" in read_entry(pulled)[1]
    assert '"a": 1' in (node_b / ".steward" / "ledger.jsonl").read_text(encoding="utf-8")

    # B 新增 → 再对齐；A 拉回 B 的条目（双向对等）
    _seed_entry(node_b, "kb_bbbbbbbbbbbb", "乙的条目", "乙写的内容")
    res_b2 = node_bootstrap(node_b, repos, dry_run=False)
    assert res_b2["ok"]
    res_a2 = node_bootstrap(node_a, repos, dry_run=False)
    assert res_a2["ok"]
    a_has_b = (node_a / "knowledge" / "domain" / "kb_bbbbbbbbbbbb_乙的条目.md")
    assert a_has_b.is_file() and "乙写的内容" in read_entry(a_has_b)[1]


def test_dual_node_edit_reports_conflict_both_sides_intact(tmp_path):
    remote = _git_remote(tmp_path, "remote.git")
    hub = tmp_path / "hubdir"
    hub.mkdir()
    repos = _repos(str(remote), str(hub))

    node_a = _ws_with_team(tmp_path, "nodeA")
    _seed_entry(node_a, "kb_aaaaaaaaaaaa", "共享条目", "初始内容")
    node_bootstrap(node_a, repos, dry_run=False)

    node_b = _ws_with_team(tmp_path, "nodeB")
    node_bootstrap(node_b, repos, dry_run=False)

    # 双方各自离线修改同一条目
    fa = node_a / "knowledge" / "domain" / "kb_aaaaaaaaaaaa_共享条目.md"
    fm_a, body_a = read_entry(fa)
    fm_a["updated"] = "2026-02-02"
    write_entry(fa, fm_a, body_a + "（A 的修改）")
    fb = node_b / "knowledge" / "domain" / "kb_aaaaaaaaaaaa_共享条目.md"
    fm_b, body_b = read_entry(fb)
    fm_b["updated"] = "2026-03-03"
    write_entry(fb, fm_b, body_b + "（B 的修改）")

    # A 先推（此时远端未变，正常推进）；B 再对齐 → 冲突报告
    res_a = node_bootstrap(node_a, repos, dry_run=False)
    assert res_a["ok"]
    res_b = node_bootstrap(node_b, repos, dry_run=False)
    assert not res_b["ok"]  # 冲突计入 failed
    conflict_repos = [r["name"] for r in res_b["results"] if r["conflicts"]]
    assert "hub" in conflict_repos or "mirror" in conflict_repos
    # 两侧内容均保留未被覆盖
    assert "A 的修改" in read_entry(fa)[1]
    assert "B 的修改" in read_entry(fb)[1]


def test_check_hosts_owner_uniqueness(ws):
    assert check_hosts(ws)["ok"]  # 无 hosts 段视为通过（单节点场景）
    (ws / "team.yaml").write_text(yaml.safe_dump(
        {"schema_version": "team-v1",
         "hosts": [{"node_id": "n1", "role": "owner"}]}, allow_unicode=True),
        encoding="utf-8")
    one = check_hosts(ws)
    assert one["ok"] and one["owners"] == 1
    (ws / "team.yaml").write_text(yaml.safe_dump(
        {"schema_version": "team-v1",
         "hosts": [{"node_id": "n1", "role": "owner"},
                   {"node_id": "n2", "role": "owner"}]}, allow_unicode=True),
        encoding="utf-8")
    two = check_hosts(ws)
    assert not two["ok"] and "warning" in two  # 双 owner：报告，不自动选主


def test_bootstrap_dry_run_changes_nothing(ws, tmp_path):
    remote = _git_remote(tmp_path, "remote.git")
    hub = tmp_path / "hub"
    hub.mkdir()
    _seed_entry(ws, "kb_aaaaaaaaaaaa", "条目", "内容")
    repos = _repos(str(remote), str(hub))
    res = node_bootstrap(ws, repos, dry_run=True)
    assert res["dry_run"] and res["failed"] == 0
    assert not (hub / "knowledge").exists()  # dry_run 无落盘
