"""obsidian / ima 平台驱动测试。"""
from __future__ import annotations

import json

from baichuan.carriers import engine
from baichuan.entries import read_entry, write_entry


def _obsidian_repo(vault, carriers=None):
    if carriers is None:
        carriers = {"kb_entry": "both"}
    return {"name": "ob", "role": "sync", "type": "obsidian", "space_id": "",
            "url": "", "vault": str(vault), "managed_dir": "Baichuan",
            "enabled": True, "carriers": carriers, "authority": []}


def _ima_repo(tmp_path, carriers=None):
    if carriers is None:
        carriers = {"kb_entry": "push"}
    return {"name": "ima", "role": "sync", "type": "ima", "space_id": "",
            "url": str(tmp_path / "outbox"), "vault": "", "managed_dir": "Baichuan",
            "enabled": True, "carriers": carriers, "authority": []}


# ---------- obsidian ----------

def test_obsidian_first_push_writes_vault_and_manifest(ws, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    repo = _obsidian_repo(vault)
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "ok" and kb["created"] == 1
    managed = vault / "Baichuan"
    files = list(managed.rglob("*.md"))
    assert len(files) == 1
    manifest = json.loads((managed / ".baichuan-manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["files"]) == 1
    # 二次同步 skip
    res2 = engine.sync_repository(ws, repo, dry_run=False)
    kb2 = next(r for r in res2["results"] if r["carrier"] == "kb_entry")
    assert kb2["skipped"] == 1


def test_obsidian_manual_edit_blocks_push_with_item_error(ws, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    repo = _obsidian_repo(vault)
    engine.sync_repository(ws, repo, dry_run=False)
    managed = vault / "Baichuan"
    target = next(managed.rglob("*.md"))
    target.write_text(target.read_text(encoding="utf-8") + "\n手工注记\n", encoding="utf-8")
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "conflict"
    assert kb["conflicts"] == ["kb_111111111111"]
    # 手工内容未被覆盖
    assert "手工注记" in target.read_text(encoding="utf-8")


def test_obsidian_unregistered_file_blocks_push(ws, tmp_path):
    vault = tmp_path / "vault"
    managed = vault / "Baichuan" / "domain"
    managed.mkdir(parents=True)
    # 预置一个"非 Baichuan 管理"的同名文件（manifest 无记录）
    (managed / "kb_111111111111_条目一.md").write_text(
        "---\nid: kb_111111111111\n---\n\n别人的笔记", encoding="utf-8")
    repo = _obsidian_repo(vault)
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "conflict"
    assert kb["conflicts"] == ["kb_111111111111"]


def test_obsidian_pull_brings_vault_changes(ws, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    repo = _obsidian_repo(vault)
    engine.sync_repository(ws, repo, dry_run=False)
    target = next((vault / "Baichuan").rglob("*.md"))
    fm, body = read_entry(target)
    fm["title"] = "Vault 侧改"
    fm["updated"] = "2026-02-02"
    write_entry(target, fm, body + "（vault 修改）")
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["pulled"] == ["kb_111111111111"]
    local_fm, local_body = read_entry(
        ws / "knowledge" / "domain" / "kb_111111111111_条目一.md")
    assert local_fm["title"] == "Vault 侧改"


# ---------- ima ----------

def test_ima_push_generates_outbox_package(ws, tmp_path):
    repo = _ima_repo(tmp_path)
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "ok" and kb["created"] == 1
    outbox = tmp_path / "outbox"
    assert (outbox / "RUNBOOK.md").is_file()
    manifest = json.loads((outbox / "manifest.json").read_text(encoding="utf-8"))
    assert manifest[0]["id"] == "kb_111111111111"
    # 二次同步幂等（产物一致即 skipped）
    res2 = engine.sync_repository(ws, repo, dry_run=False)
    kb2 = next(r for r in res2["results"] if r["carrier"] == "kb_entry")
    assert kb2["skipped"] == 1


def test_ima_pull_mode_fails_closed(ws, tmp_path):
    repo = _ima_repo(tmp_path, carriers={"kb_entry": "both"})
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "failed" and "不支持 pull" in kb["error"]


def test_ima_ledger_state_fetch_local_returns_content(ws, tmp_path):
    # 回归：fetch_local 的 ledger_state 分支引用未导入的 ledger_local 曾会 NameError
    from baichuan.carriers.ima_remote import ImaDriver

    ledger = ws / ".steward" / "ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text('{"event":"test"}\n', encoding="utf-8")
    got = ImaDriver().fetch_local(ws, _ima_repo(tmp_path), "ledger_state", "ledger.jsonl")
    assert got == {"content": '{"event":"test"}\n'}
