"""主库与同步库的多目标同步。"""
from __future__ import annotations

import json
import subprocess

from baichuan.exporters.git import export_git
from baichuan.paths import Layout
from baichuan.sync import sync_knowledge


def test_sync_to_multiple_feishu_projects_with_independent_state(repo, make_entry):
    from conftest import FakeRouterClient

    make_entry(title="主库条目", body="同步正文", eid="kb_000000000101", project="proj-main")
    make_entry(title="镜像条目", body="同步正文", eid="kb_00000000010f", project="proj-mirror")
    repositories = [
        {"name": "main", "role": "primary", "type": "feishu",
         "space_id": "space-main", "project_id": "proj-main"},
        {"name": "mirror", "role": "sync", "type": "feishu",
         "space_id": "space-mirror", "project_id": "proj-mirror"},
    ]
    fakes = {"main": FakeRouterClient(space_id="space-main", project_id="proj-main"),
             "mirror": FakeRouterClient(space_id="space-mirror", project_id="proj-mirror")}

    def client_factory(repository):
        fake = fakes[repository["name"]]
        fake.repository = dict(repository)   # 与真实 RouterClient(repository) 契约一致
        return fake

    dry = sync_knowledge(repo, repositories=repositories, client_factory=client_factory)
    assert dry["ok"] and not fakes["main"].nodes and not fakes["mirror"].nodes

    result = sync_knowledge(repo, dry_run=False, repositories=repositories,
                            client_factory=client_factory)
    assert result["failed"] == 0
    # 反馈 ⑤：各项目仓库只收归属自己的条目
    expect = {"main": "主库条目", "mirror": "镜像条目"}
    for name, title in expect.items():
        titles = {n["title"] for n in fakes[name].nodes.values()}
        assert title in titles
        assert all(t not in titles for t in expect.values() if t != title)
        assert fakes[name].require_space() == repositories[0 if name == "main" else 1]["space_id"]
    state = json.loads(Layout(repo).sync_state.read_text(encoding="utf-8"))
    assert "kb_repo_main" in state and "kb_repo_mirror" in state

    again = sync_knowledge(repo, dry_run=False, repositories=repositories,
                           client_factory=client_factory)
    skipped = {item["name"]: item["result"]["skipped"] for item in again["results"]}
    assert skipped == {"main": ["kb_000000000101"], "mirror": ["kb_00000000010f"]}


def test_sync_to_multiple_ima_outboxes(repo, make_entry):
    make_entry(title="ima 主库", body="内容", eid="kb_000000000102")
    repositories = [
        {"name": "main", "role": "primary", "type": "ima", "outbox": "outbox/main"},
        {"name": "mirror", "role": "sync", "type": "ima", "outbox": "outbox/mirror"},
    ]
    result = sync_knowledge(repo, dry_run=False, repositories=repositories)
    assert result["ok"]
    for name in ("main", "mirror"):
        manifest = json.loads((repo / f"outbox/{name}/manifest.json").read_text(encoding="utf-8"))
        assert manifest[0]["id"] == "kb_000000000102"


def test_git_sync_mirrors_only_knowledge(repo, make_entry, tmp_path):
    make_entry(title="Git 同步", body="正文", eid="kb_000000000103")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    repository = {"name": "mirror", "role": "sync", "type": "git", "url": str(remote),
                  "branch": "main"}

    dry = export_git(repo, repository, dry_run=True)
    assert dry["status"] == "dry_run"
    result = export_git(repo, repository, dry_run=False)
    assert result["status"] == "synchronized"

    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--branch", "main", str(remote), str(clone)], check=True)
    entries = list((clone / "knowledge").rglob("*.md"))
    assert len(entries) == 1 and "Git 同步" in entries[0].read_text(encoding="utf-8")

    (clone / "KEEP.txt").write_text("目标仓库的自有文件\n", encoding="utf-8")
    subprocess.run(["git", "config", "user.name", "Sync Test"], cwd=clone, check=True)
    subprocess.run(["git", "config", "user.email", "sync-test@example.invalid"], cwd=clone, check=True)
    subprocess.run(["git", "add", "KEEP.txt"], cwd=clone, check=True)
    subprocess.run(["git", "commit", "-qm", "add target-owned file"], cwd=clone, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=clone, check=True)

    assert export_git(repo, repository, dry_run=False)["status"] == "unchanged"
    assert (clone / "KEEP.txt").read_text(encoding="utf-8") == "目标仓库的自有文件\n"


def test_one_target_failure_does_not_block_other_targets(repo, make_entry):
    make_entry(title="容错", body="正文", eid="kb_000000000104")
    repositories = [
        {"name": "main", "role": "primary", "type": "feishu",
         "space_id": "space-main", "project_id": "proj-main"},
        {"name": "mirror", "role": "sync", "type": "ima", "outbox": "outbox/mirror"},
    ]

    def failing_client(repository):
        raise RuntimeError("token=must-not-leak")

    result = sync_knowledge(repo, dry_run=False, repositories=repositories,
                            client_factory=failing_client)
    assert result["failed"] == 1 and not result["ok"]
    assert result["results"][0]["status"] == "failed"
    assert "must-not-leak" not in result["results"][0]["error"]
    assert result["results"][1]["status"] == "succeeded"
    assert (repo / "outbox/mirror/manifest.json").is_file()


def test_sync_without_primary_and_repo_filter(repo, make_entry):
    """反馈 ①：无 primary 清单合法；summary.primary 为空；repo= 只同步指定仓库。"""
    from conftest import FakeRouterClient

    make_entry(title="无primary条目", body="正文", eid="kb_000000000109")
    repositories = [
        {"name": "proj-a", "type": "feishu", "space_id": "sa", "project_id": "pa"},
        {"name": "proj-b", "type": "feishu", "space_id": "sb", "project_id": "pb"},
    ]
    fakes = {"proj-a": FakeRouterClient(space_id="sa", project_id="pa"),
             "proj-b": FakeRouterClient(space_id="sb", project_id="pb")}

    result = sync_knowledge(repo, dry_run=False, repositories=repositories,
                            client_factory=lambda r: fakes[r["name"]])
    assert result["primary"] == ""
    assert result["failed"] == 0
    assert {item["name"] for item in result["results"]} == {"proj-a", "proj-b"}

    again = sync_knowledge(repo, dry_run=False, repositories=repositories,
                           client_factory=lambda r: fakes[r["name"]], repo="proj-b")
    assert [item["name"] for item in again["results"]] == ["proj-b"]

    import pytest
    with pytest.raises(ValueError, match="不存在仓库"):
        sync_knowledge(repo, dry_run=False, repositories=repositories,
                       client_factory=lambda r: fakes[r["name"]], repo="nope")


def test_sync_filters_entries_by_ownership(repo, make_entry):
    """反馈 ⑤：A 项目仓库只收 A 的条目；无归属条目只进默认目标仓库。"""
    from conftest import FakeRouterClient

    make_entry(title="A条目", eid="kb_000000000110", project="proj-a")
    make_entry(title="B条目", eid="kb_000000000111", project="proj-b")
    make_entry(title="无归属条目", eid="kb_000000000112")
    repositories = [
        {"name": "proj-a", "type": "feishu", "space_id": "sa", "project_id": "proj-a"},
        {"name": "proj-b", "type": "feishu", "space_id": "sb", "project_id": "proj-b"},
    ]
    fakes = {"proj-a": FakeRouterClient(space_id="sa", project_id="proj-a"),
             "proj-b": FakeRouterClient(space_id="sb", project_id="proj-b")}

    def client_factory(r):
        fake = fakes[r["name"]]
        fake.repository = dict(r)   # 与真实 RouterClient(repository) 契约一致
        return fake

    result = sync_knowledge(repo, dry_run=False, repositories=repositories,
                            client_factory=client_factory)
    assert result["failed"] == 0

    titles_a = {n["title"] for n in fakes["proj-a"].nodes.values()}
    titles_b = {n["title"] for n in fakes["proj-b"].nodes.values()}
    # proj-a 是默认目标（第一个启用仓库）：收自己的 + 无归属的
    assert {"A条目", "无归属条目"} <= titles_a
    assert "B条目" not in titles_a
    # proj-b 只收自己的
    assert "B条目" in titles_b
    assert "A条目" not in titles_b
    assert "无归属条目" not in titles_b


def test_sync_repo_domains_declaration(repo, make_entry):
    """仓库声明 domains = 显式拥有这些 domain 的条目（优先于条目级归属）。"""
    from conftest import FakeRouterClient

    make_entry(title="编码条目", eid="kb_000000000113", project="proj-other")
    repositories = [
        {"name": "proj-a", "type": "feishu", "space_id": "sa", "project_id": "proj-a",
         "domains": ["coding"]},
        {"name": "proj-b", "type": "feishu", "space_id": "sb", "project_id": "proj-b"},
    ]
    fakes = {"proj-a": FakeRouterClient(space_id="sa", project_id="proj-a"),
             "proj-b": FakeRouterClient(space_id="sb", project_id="proj-b")}

    def client_factory(r):
        fake = fakes[r["name"]]
        fake.repository = dict(r)
        return fake

    sync_knowledge(repo, dry_run=False, repositories=repositories,
                   client_factory=client_factory)
    assert any(n["title"] == "编码条目" for n in fakes["proj-a"].nodes.values())
    assert not any(n["title"] == "编码条目" for n in fakes["proj-b"].nodes.values())
