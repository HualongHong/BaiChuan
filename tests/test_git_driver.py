"""git 平台驱动的端到端测试（本地裸路径仓库；http 克隆路径留待真机）。"""
from __future__ import annotations

import subprocess

import pytest

from hongyan.carriers import engine
from hongyan.entries import read_entry, write_entry

from conftest import WS_CONFIG, make_ws_entry as _entry


def _git_repo(tmp_path, ws, name="gitremote", **carriers):
    target = tmp_path / name
    target.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=target, check=True)
    if carriers is None or not carriers:
        carriers = {"kb_entry": "both", "ledger_state": "both"}
    return {"name": name, "role": "sync", "type": "git", "url": str(target),
            "space_id": "", "vault": "", "managed_dir": "HongYan", "enabled": True,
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
    assert "hongyan sync" in log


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
    remote_ledger = tmp_path / "gitremote" / ".hongyan-state" / "ledger.jsonl"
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
