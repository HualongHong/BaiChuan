"""git 平台驱动的端到端测试（本地裸路径仓库；http 克隆路径留待真机）。"""
from __future__ import annotations

import subprocess

import pytest

from baichuan.carriers import engine
from baichuan.entries import read_entry, write_entry

from conftest import WS_CONFIG, make_ws_entry as _entry


def _git_repo(tmp_path, ws, name="gitremote", **carriers):
    target = tmp_path / name
    target.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=target, check=True)
    if carriers is None or not carriers:
        carriers = {"kb_entry": "both", "ledger_state": "both"}
    return {"name": name, "role": "sync", "type": "git", "url": str(target),
            "space_id": "", "vault": "", "managed_dir": "Baichuan", "enabled": True,
            "carriers": carriers, "authority": []}


def _commit_all(target, msg="init"):
    subprocess.run(["git", "add", "-A"], cwd=target, check=True)
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@t",
                    "commit", "-qm", msg], cwd=target, check=True)


def test_git_first_push_and_baseline(ws, tmp_path):
    repo = _git_repo(tmp_path, ws)
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "ok" and kb["created"] == 1
    remote_file = tmp_path / "gitremote" / "knowledge" / "domain" / "kb_111111111111_条目一.md"
    assert remote_file.is_file()
    log = subprocess.run(["git", "log", "--oneline"], cwd=tmp_path / "gitremote",
                         capture_output=True, text=True).stdout
    assert "baichuan sync" in log


def test_git_pull_brings_remote_changes(ws, tmp_path):
    repo = _git_repo(tmp_path, ws)
    engine.sync_repository(ws, repo, dry_run=False)
    remote_file = tmp_path / "gitremote" / "knowledge" / "domain" / "kb_111111111111_条目一.md"
    fm, body = read_entry(remote_file)
    fm["title"] = "远端修订"
    fm["updated"] = "2026-02-02"
    write_entry(remote_file, fm, body + "（修订）")
    _commit_all(tmp_path / "gitremote", "外部修订")
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "ok" and kb["pulled"] == ["kb_111111111111"]
    local_fm, local_body = read_entry(
        ws / "knowledge" / "domain" / "kb_111111111111_条目一.md")
    assert local_fm["title"] == "远端修订" and "修订" in local_body


def test_git_dual_change_conflict(ws, tmp_path):
    repo = _git_repo(tmp_path, ws)
    engine.sync_repository(ws, repo, dry_run=False)
    remote_file = tmp_path / "gitremote" / "knowledge" / "domain" / "kb_111111111111_条目一.md"
    fm, body = read_entry(remote_file)
    fm["updated"] = "2026-02-02"
    write_entry(remote_file, fm, body + "（远端）")
    _commit_all(tmp_path / "gitremote")
    local_file = ws / "knowledge" / "domain" / "kb_111111111111_条目一.md"
    fm_l, body_l = read_entry(local_file)
    fm_l["updated"] = "2026-03-03"
    write_entry(local_file, fm_l, body_l + "（本地）")
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "conflict" and kb["conflicts"] == ["kb_111111111111"]
    assert "本地" in read_entry(local_file)[1]


def test_git_ledger_state_push_and_pull(ws, tmp_path):
    repo = _git_repo(tmp_path, ws)
    (ws / ".steward").mkdir(parents=True)
    (ws / ".steward" / "ledger.jsonl").write_text('{"e": 1}\n', encoding="utf-8")
    res = engine.sync_repository(ws, repo, dry_run=False)
    ledger_rec = next(r for r in res["results"] if r["carrier"] == "ledger_state")
    assert ledger_rec["status"] == "ok"
    remote_ledger = tmp_path / "gitremote" / ".baichuan-state" / "ledger.jsonl"
    assert remote_ledger.is_file()
    remote_ledger.write_text('{"e": 2}\n', encoding="utf-8")
    _commit_all(tmp_path / "gitremote")
    res2 = engine.sync_repository(ws, repo, dry_run=False)
    ledger_rec2 = next(r for r in res2["results"] if r["carrier"] == "ledger_state")
    assert ledger_rec2["pulled"] == ["ledger.jsonl"]


def test_git_idempotent_second_run(ws, tmp_path):
    repo = _git_repo(tmp_path, ws)
    engine.sync_repository(ws, repo, dry_run=False)
    res2 = engine.sync_repository(ws, repo, dry_run=False)
    kb2 = next(r for r in res2["results"] if r["carrier"] == "kb_entry")
    assert kb2["skipped"] == 1


def test_git_batch_push_single_commit(ws, tmp_path, monkeypatch):
    """多条目一次同步：批量通道只产生一个 sync 提交，且不走单条 push。"""
    from baichuan.carriers.git_remote import GitDriver

    for eid, title in (("kb_222222222222", "条目二"), ("kb_333333333333", "条目三")):
        fm, body = _entry(eid, title)
        write_entry(ws / "knowledge" / "domain" / f"{eid}_{title}.md", fm, body)
    repo = _git_repo(tmp_path, ws)

    def forbidden_push(*a, **k):
        raise AssertionError("引擎应走 push_many 批量通道")

    monkeypatch.setattr(GitDriver, "push", forbidden_push)
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "ok" and kb["created"] == 3 and not kb.get("item_errors")
    assert sorted(kb["pushed"]) == ["kb_111111111111", "kb_222222222222", "kb_333333333333"]
    log = subprocess.run(["git", "log", "--oneline"], cwd=tmp_path / "gitremote",
                         capture_output=True, text=True).stdout
    assert log.count("baichuan sync") == 1  # 批量：单次提交


def test_git_batch_push_isolates_item_error(ws, tmp_path):
    """批量内单项失败（未声明 domain）不阻断其他条目，且该键记入 item_errors。"""
    fm, body = _entry("kb_444444444444", "条目四")
    fm["domain"] = "ghost"  # ws 配置未声明
    write_entry(ws / "knowledge" / "domain" / "kb_444444444444_条目四.md", fm, body)
    repo = _git_repo(tmp_path, ws)
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "failed"
    assert "kb_444444444444" in kb["item_errors"]
    assert (tmp_path / "gitremote" / "knowledge" / "domain"
            / "kb_111111111111_条目一.md").is_file()  # 正常项已推送


def test_git_batch_pull_brings_multiple_changes(ws, tmp_path, monkeypatch):
    from baichuan.carriers.git_remote import GitDriver

    repo = _git_repo(tmp_path, ws)
    engine.sync_repository(ws, repo, dry_run=False)
    for eid, title in (("kb_555555555555", "条目五"), ("kb_666666666666", "条目六")):
        fm, body = _entry(eid, title)
        write_entry(tmp_path / "gitremote" / "knowledge" / "domain" / f"{eid}_{title}.md",
                    fm, body)
    _commit_all(tmp_path / "gitremote", "外部新增两条")

    def forbidden_pull(*a, **k):
        raise AssertionError("引擎应走 pull_many 批量通道")

    monkeypatch.setattr(GitDriver, "pull", forbidden_pull)
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "ok"
    assert sorted(kb["pulled"]) == ["kb_555555555555", "kb_666666666666"]
    for eid, title in (("kb_555555555555", "条目五"), ("kb_666666666666", "条目六")):
        assert (ws / "knowledge" / "domain" / f"{eid}_{title}.md").is_file()
