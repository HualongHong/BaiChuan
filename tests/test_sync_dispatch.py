"""sync_knowledge 双轨分派：旧式清单走 legacy 导出器，显式 carriers 走引擎。"""
from __future__ import annotations

import json
import subprocess

from conftest import FakeFeishu
from hongyan.feishu import FeishuClient
from hongyan.repositories import parse_repositories
from hongyan.sync import sync_knowledge


def _legacy_git(tmp_path):
    target = tmp_path / "legacy.git"
    target.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "--bare"], cwd=target, check=True)
    return target


def test_parse_marks_carriers_explicit(ws, tmp_path):
    legacy = parse_repositories([
        {"name": "p", "role": "primary", "type": "git", "url": str(_legacy_git(tmp_path))},
        {"name": "s", "role": "sync", "type": "git", "url": str(_legacy_git(tmp_path / "b"))},
    ])
    assert legacy[0]["carriers"] == {"kb_entry": "push"}
    assert legacy[0]["carriers_explicit"] is False

    explicit = parse_repositories([
        {"name": "p", "role": "primary", "type": "git", "url": str(_legacy_git(tmp_path / "c"))},
        {"name": "s", "role": "sync", "type": "git", "url": str(_legacy_git(tmp_path / "d")),
         "carriers": {"kb_entry": "both"}},
    ])
    assert explicit[1]["carriers_explicit"] is True


def test_legacy_list_uses_exporter_path(ws, tmp_path, monkeypatch):
    called = []

    def fake_export_git(root, repository, dry_run=True):
        called.append(repository["name"])
        return {"status": "dry_run", "files": [], "branch": "", "dry_run": dry_run}

    import hongyan.sync as syncmod

    monkeypatch.setattr(syncmod, "export_git", fake_export_git)
    repos = [
        {"name": "p", "role": "primary", "type": "git", "url": str(_legacy_git(tmp_path / "p"))},
        {"name": "s", "role": "sync", "type": "git", "url": str(_legacy_git(tmp_path / "s"))},
    ]
    res = sync_knowledge(ws, repositories=repos, dry_run=True)
    assert sorted(called) == ["p", "s"]  # legacy 导出器被调用
    statuses = {r["name"]: r["status"] for r in res["results"]}
    assert statuses == {"p": "planned", "s": "planned"}


def test_explicit_carriers_use_engine_path(ws, tmp_path):
    hub = tmp_path / "hub"
    hub.mkdir()
    repos = [
        {"name": "p", "role": "primary", "type": "git", "url": str(_legacy_git(tmp_path / "p"))},
        {"name": "s", "role": "sync", "type": "host", "url": str(hub),
         "carriers": {"kb_entry": "both"}},
    ]
    res = sync_knowledge(ws, repositories=repos, dry_run=False)
    by_name = {r["name"]: r for r in res["results"]}
    assert by_name["s"]["status"] == "succeeded"
    carriers = by_name["s"]["result"]["carriers"]
    assert carriers[0]["pushed"] == ["kb_111111111111"]
    # legacy primary 仍可用（本地空 git 仓库镜像成功）
    assert by_name["p"]["status"] == "succeeded"


def test_host_repo_always_engine_even_without_explicit_carriers(ws, tmp_path):
    hub = tmp_path / "hub"
    hub.mkdir()
    repos = [
        {"name": "p", "role": "primary", "type": "git", "url": str(_legacy_git(tmp_path / "p"))},
        {"name": "s", "role": "sync", "type": "host", "url": str(hub)},
    ]
    res = sync_knowledge(ws, repositories=repos, dry_run=False)
    by_name = {r["name"]: r for r in res["results"]}
    assert "carriers" in by_name["s"]["result"]


def test_legacy_feishu_repo_still_exports(ws, tmp_path):
    fake = FakeFeishu()
    repos = [
        {"name": "p", "role": "primary", "type": "git", "url": str(_legacy_git(tmp_path / "p"))},
        {"name": "s", "role": "sync", "type": "feishu", "space_id": "space_kb", "url": ""},
    ]
    res = sync_knowledge(ws, repositories=repos, dry_run=False,
                         client_factory=lambda: FeishuClient(
                             app_id="fake", app_secret="fake", transport=fake))
    by_name = {r["name"]: r for r in res["results"]}
    assert by_name["s"]["status"] == "succeeded"
    assert by_name["s"]["result"]["created"] == ["kb_111111111111"]
    assert len(fake.nodes) == 2
