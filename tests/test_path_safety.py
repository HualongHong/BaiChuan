"""路径穿越防护回归测试：MCP 工具面与候选流转的 safe_join 边界。

威胁模型：MCP 工具参数（entry_id / item_id / entries / 候选路径）视为不可信；
绝对路径与 .. 逃逸必须被拒绝，正常相对路径行为不变。
"""
from __future__ import annotations

import json

import pytest

from baichuan.candidates import archive_candidate, promote
from baichuan.paths import Layout

pytest.importorskip("mcp", reason="kb-steward server 依赖 mcp 包")

import importlib.util
from pathlib import Path

SERVER_PATH = Path(__file__).resolve().parent.parent / "kb-steward" / "server.py"
_spec = importlib.util.spec_from_file_location("kb_steward_server_under_test", SERVER_PATH)
steward = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(steward)


def test_safe_join_rejects_escape(tmp_path):
    lay = Layout(tmp_path)
    for bad in ("../outside.md", "../../etc/passwd", "/etc/passwd",
                "a/../../outside.md"):
        with pytest.raises(ValueError):
            lay.safe_join(bad)


def test_safe_join_accepts_normal_rel(tmp_path):
    lay = Layout(tmp_path)
    p = lay.safe_join("candidates/dom-x/cand_ab12.md")
    assert p.is_relative_to(lay.runtime)


def test_promote_rejects_traversal(tmp_path):
    outside = tmp_path / "victim.md"
    outside.write_text("---\nid: kb_x\n---\n", encoding="utf-8")
    with pytest.raises(ValueError):
        promote(tmp_path, "../victim.md")
    assert outside.is_file()  # 未被移动/删除


def test_archive_candidate_rejects_traversal(tmp_path):
    outside = tmp_path / "victim.md"
    outside.write_text("precious", encoding="utf-8")
    with pytest.raises(ValueError):
        archive_candidate(tmp_path, "../victim.md")
    assert outside.is_file()


def test_verify_entry_never_touches_outside_file(tmp_path, monkeypatch):
    lay = Layout(tmp_path)
    monkeypatch.setattr(steward, "LAY", lay)
    monkeypatch.setattr(steward, "ROOT", tmp_path)
    outside = tmp_path / "victim.md"
    outside.write_text("---\nid: kb_x\nlifecycle: stale\n---\nbody", encoding="utf-8")
    r = steward.verify_entry("../victim.md")
    assert "找不到条目" in r
    assert "lifecycle: stale" in outside.read_text(encoding="utf-8")


def test_steward_inbox_resolve_rejects_traversal(tmp_path, monkeypatch):
    lay = Layout(tmp_path)
    lay.ensure()
    monkeypatch.setattr(steward, "LAY", lay)
    monkeypatch.setattr(steward, "ROOT", tmp_path)
    r = steward.steward_inbox_resolve("../../evil.json", "defer")
    assert "越界" in r


def test_resolve_review_item_rejects_escape_in_entries(tmp_path, monkeypatch):
    lay = Layout(tmp_path)
    lay.ensure()
    monkeypatch.setattr(steward, "LAY", lay)
    monkeypatch.setattr(steward, "ROOT", tmp_path)
    item = lay.review_queue / "rq_demo.json"
    item.write_text(json.dumps({
        "id": "rq_demo", "kind": "duplicates",
        "entries": ["../victim.md", "knowledge/x.md"],
    }, ensure_ascii=False), encoding="utf-8")
    victim = lay.runtime / "victim.md"
    victim.write_text("precious", encoding="utf-8")
    r = steward.steward_inbox_resolve("rq_demo", "merge", merged_content="x")
    assert "越界" in r
    assert victim.is_file()  # 未被归档移动


def test_normal_candidate_promote_still_works(tmp_path):
    lay = Layout(tmp_path)
    cand = lay.candidates / "dom" / "cand_ab12cd34.md"
    cand.parent.mkdir(parents=True)
    cand.write_text("---\nid: kb_ab12cd34ef\nconvention: kb-v1\ntitle: T\n"
                    "type: note\ndomain: dom\ntags: [dom]\n"
                    "created: '2026-11-26'\nupdated: '2026-11-26'\n"
                    "lifecycle: candidate\nquality: 5\nsource: feedback\n---\n\nbody\n",
                    encoding="utf-8")
    (tmp_path / "kb-config.yaml").write_text(
        "domains:\n  dom: {path: knowledge/dom}\n", encoding="utf-8")
    r = promote(tmp_path, "candidates/dom/cand_ab12cd34.md")
    assert "knowledge/dom" in r["to"]
    assert not cand.is_file()
