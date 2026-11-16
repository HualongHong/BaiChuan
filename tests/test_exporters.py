"""导出器：ima outbox / feishu_kb（fake transport）。"""
from __future__ import annotations

import json

from hongyan import feedback as fbmod
from hongyan.config import load_config
from hongyan.entries import read_entry, write_entry
from hongyan.exporters.feishu_kb import OFFLINE_PREFIX, export_kb
from hongyan.exporters.ima import export_ima
from hongyan.feishu import FeishuClient
from hongyan.paths import Layout


def test_ima_export_only_knowledge(repo, make_entry, make_feedback):
    make_entry(title="正式条目", body="知识内容", eid="kb_0000000000e1")
    make_feedback(scenario="反馈不应进 ima")
    outbox = repo / "connectors/ima/outbox"

    dry = export_ima(repo, dry_run=True)
    assert len(dry["files"]) == 1

    s = export_ima(repo, dry_run=False)
    assert len(s["written"]) == 1
    assert (outbox / "manifest.json").is_file()
    assert (outbox / "RUNBOOK.md").is_file()
    copied = list(outbox.rglob("*.md"))
    copied = [c for c in copied if c.name != "RUNBOOK.md"]
    assert len(copied) == 1 and "正式条目" in copied[0].read_text(encoding="utf-8")
    manifest = json.loads((outbox / "manifest.json").read_text(encoding="utf-8"))
    assert manifest[0]["id"] == "kb_0000000000e1"


def _cfg_kb(repo, sid="space_kb"):
    cfg = load_config(repo)
    cfg["feishu"]["knowledge_space_id"] = sid
    return cfg


def test_feishu_kb_create_update_offline(repo, make_entry):
    from conftest import FakeFeishu

    fake = FakeFeishu()
    client = FeishuClient(app_id="fake", app_secret="fake", transport=fake)
    cfg = _cfg_kb(repo)
    p = make_entry(title="导出条目", body="正文 v1", eid="kb_0000000000f1")

    plan = export_kb(repo, client, cfg, dry_run=True)
    assert plan["created"] == ["kb_0000000000f1"]

    export_kb(repo, client, cfg, dry_run=False)
    state = json.loads(Layout(repo).sync_state.read_text(encoding="utf-8"))
    rec = state["kb"]["kb_0000000000f1"]
    entry_nodes = [n for n in fake.nodes.values() if n["title"] == "导出条目"]
    assert len(entry_nodes) == 1
    assert rec["document_id"] == entry_nodes[0]["obj_token"]

    # 更新：updated 变化 → 内容替换
    fm, body = read_entry(p)
    fm["updated"] = "2026-11-12"
    write_entry(p, fm, body)
    plan = export_kb(repo, client, cfg, dry_run=False)
    assert plan["updated"] == ["kb_0000000000f1"]

    # 下线：stale → 标题加前缀
    fm, body = read_entry(p)
    fm["lifecycle"] = "stale"
    write_entry(p, fm, body)
    plan = export_kb(repo, client, cfg, dry_run=False)
    assert plan["offline"] == ["kb_0000000000f1"]
    assert any(n["title"] == f"{OFFLINE_PREFIX}导出条目" for n in fake.nodes.values())


def test_feishu_kb_skips_without_plan(repo, make_entry):
    from conftest import FakeFeishu

    fake = FakeFeishu()
    cfg = _cfg_kb(repo)
    make_entry(title="一次性", body="x", eid="kb_0000000000f2")
    export_kb(repo, FeishuClient(app_id="fake", app_secret="fake", transport=fake), cfg, dry_run=False)
    before = len(fake.nodes)
    plan = export_kb(repo, FeishuClient(app_id="fake", app_secret="fake", transport=fake), cfg, dry_run=False)
    assert plan["skipped"] == ["kb_0000000000f2"]
    assert len(fake.nodes) == before


def test_exports_redact_sensitive_content(repo, make_entry):
    from conftest import FakeFeishu

    make_entry(title="脱敏条目", body="api_key=entry-secret", eid="kb_0000000000f3")
    fake = FakeFeishu()
    export_kb(repo, FeishuClient(app_id="fake", app_secret="fake", transport=fake),
              _cfg_kb(repo), dry_run=False)
    export_ima(repo, dry_run=False)

    feishu_content = "\n".join("\n".join(lines) for lines in fake.docs.values())
    ima_files = [p for p in (repo / "connectors/ima/outbox").rglob("*.md")
                 if p.name != "RUNBOOK.md"]
    ima_content = "\n".join(p.read_text(encoding="utf-8") for p in ima_files)
    assert "entry-secret" not in feishu_content
    assert "entry-secret" not in ima_content
    assert "api_key=[REDACTED]" in feishu_content
    assert "api_key=[REDACTED]" in ima_content
