"""主库与同步库的多目标同步。"""
from __future__ import annotations

import json
import subprocess

from baichuan.exporters.git import export_git
from baichuan.paths import Layout
from baichuan.sync import sync_knowledge


def test_sync_to_multiple_feishu_projects_with_independent_state(repo, make_entry):
    from conftest import FakeRouterClient

    make_entry(title="多库条目", body="同步正文", eid="kb_000000000101")
    repositories = [
        {"name": "main", "role": "primary", "type": "feishu",
         "space_id": "space-main", "project_id": "proj-main"},
        {"name": "mirror", "role": "sync", "type": "feishu",
         "space_id": "space-mirror", "project_id": "proj-mirror"},
    ]
    fakes = {"main": FakeRouterClient(space_id="space-main", project_id="proj-main"),
             "mirror": FakeRouterClient(space_id="space-mirror", project_id="proj-mirror")}

    def client_factory(repository):
        return fakes[repository["name"]]

    dry = sync_knowledge(repo, repositories=repositories, client_factory=client_factory)
    assert dry["ok"] and not fakes["main"].nodes and not fakes["mirror"].nodes

    result = sync_knowledge(repo, dry_run=False, repositories=repositories,
                            client_factory=client_factory)
    assert result["failed"] == 0
    for name in ("main", "mirror"):
        assert any(node["title"] == "多库条目"
                   for node in fakes[name].nodes.values())
        assert fakes[name].require_space() == repositories[0 if name == "main" else 1]["space_id"]
    state = json.loads(Layout(repo).sync_state.read_text(encoding="utf-8"))
    assert "kb_repo_main" in state and "kb_repo_mirror" in state

    again = sync_knowledge(repo, dry_run=False, repositories=repositories,
                           client_factory=client_factory)
    assert all(item["result"]["skipped"] == ["kb_000000000101"]
               for item in again["results"])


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
