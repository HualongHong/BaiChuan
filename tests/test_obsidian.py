"""Obsidian 本地 Vault 导入、同步与冲突保护。"""
from __future__ import annotations

from baichuan import feedback as fbmod
from baichuan.entries import read_entry, write_entry
from baichuan.exporters.obsidian import export_obsidian
from baichuan.importers.obsidian import import_obsidian
from baichuan.sync import sync_knowledge


def test_obsidian_export_is_idempotent_and_preserves_other_notes(repo, make_entry, tmp_path):
    vault = tmp_path / "Vault"
    vault.mkdir()
    outside = vault / "个人笔记.md"
    outside.write_text("不属于 Baichuan", encoding="utf-8")
    make_entry(title="Obsidian 条目", body="正文", eid="kb_000000000201")

    dry = export_obsidian(repo, vault, dry_run=True)
    assert len(dry["created"]) == 1 and dry["created"][0].endswith("Obsidian 条目.md")
    assert not (vault / "Baichuan").exists()

    result = export_obsidian(repo, vault, dry_run=False)
    assert result["status"] == "succeeded" and not result["conflicts"]
    managed_files = [p for p in (vault / "Baichuan").rglob("*.md")]
    assert len(managed_files) == 1
    assert read_entry(managed_files[0])[0]["id"] == "kb_000000000201"
    assert outside.read_text(encoding="utf-8") == "不属于 Baichuan"

    again = export_obsidian(repo, vault, dry_run=False)
    assert again["skipped"] and not again["created"] and not again["updated"]


def test_obsidian_detects_manual_edits_without_overwriting(repo, make_entry, tmp_path):
    vault = tmp_path / "Vault"
    vault.mkdir()
    source = make_entry(title="冲突保护", body="原始正文", eid="kb_000000000202")
    export_obsidian(repo, vault, dry_run=False)
    target = next((vault / "Baichuan").rglob("*.md"))
    target.write_text(target.read_text(encoding="utf-8") + "\n手工补充\n", encoding="utf-8")

    fm, _ = read_entry(source)
    fm["updated"] = "2026-11-16"
    write_entry(source, fm, "新的同步正文")
    result = export_obsidian(repo, vault, dry_run=False)

    assert result["status"] == "conflict"
    assert result["conflicts"][0]["reason"] == "文件已被手工修改"
    assert "手工补充" in target.read_text(encoding="utf-8")
    assert "新的同步正文" not in target.read_text(encoding="utf-8")


def test_obsidian_only_deletes_previously_managed_files(repo, make_entry, tmp_path):
    vault = tmp_path / "Vault"
    vault.mkdir()
    source = make_entry(title="待删除", body="正文", eid="kb_000000000203")
    export_obsidian(repo, vault, dry_run=False)
    custom = vault / "Baichuan" / "用户自建.md"
    custom.write_text("保留", encoding="utf-8")
    source.unlink()

    result = export_obsidian(repo, vault, dry_run=False)
    assert result["deleted"]
    assert custom.read_text(encoding="utf-8") == "保留"
    assert not list((vault / "Baichuan").rglob("kb_*.md"))


def test_obsidian_export_redacts_secrets(repo, make_entry, tmp_path):
    vault = tmp_path / "Vault"
    vault.mkdir()
    make_entry(title="脱敏", body="FEISHU_APP_SECRET=obsidian-secret", eid="kb_000000000204")
    result = export_obsidian(repo, vault, dry_run=False)
    output = next((vault / "Baichuan").rglob("*.md")).read_text(encoding="utf-8")
    assert "obsidian-secret" not in output
    assert result["redacted"]


def test_obsidian_import_skips_configuration_and_managed_notes(repo, tmp_path):
    vault = tmp_path / "Vault"
    vault.mkdir()
    (vault / "既有笔记.md").write_text("# 既有笔记\n\n经验内容", encoding="utf-8")
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian/config.md").write_text("不应导入", encoding="utf-8")
    (vault / "Baichuan").mkdir()
    (vault / "Baichuan/generated.md").write_text("同步条目", encoding="utf-8")

    dry = import_obsidian(repo, vault, dry_run=True)
    assert dry["would_import"] == ["obsidian:既有笔记.md"]
    result = import_obsidian(repo, vault, dry_run=False)
    assert len(result["imported"]) == 1
    records = fbmod.iter_feedback(repo)
    assert len(records) == 1 and records[0][1]["source_agent"] == "importer-obsidian"
    assert import_obsidian(repo, vault, dry_run=False)["skipped_duplicates"] == ["obsidian:既有笔记.md"]


def test_obsidian_participates_in_multi_repository_sync(repo, make_entry, tmp_path):
    vault = tmp_path / "Vault"
    vault.mkdir()
    make_entry(title="多库 Obsidian", body="正文", eid="kb_000000000205")
    repositories = [
        {"name": "main", "role": "primary", "type": "ima", "outbox": "outbox/main"},
        {"name": "local", "role": "sync", "type": "obsidian", "vault": str(vault),
         "managed_dir": "TeamKnowledge"},
    ]
    result = sync_knowledge(repo, dry_run=False, repositories=repositories)
    assert result["ok"] and result["failed"] == 0
    assert result["results"][1]["result"]["managed_dir"] == "TeamKnowledge"
    assert len(list((vault / "TeamKnowledge").rglob("*.md"))) == 1
