"""kb-v1 schema 校验器测试。"""
from __future__ import annotations

import pytest

from baichuan.config import domains, load_config
from baichuan.schema import (
    dump_entry, new_id, parse_frontmatter, validate_entry_text, validate_feedback,
)


def _fm(**kw):
    base = {
        "id": new_id("kb"), "convention": "kb-v1", "title": "标题",
        "type": "discipline", "domain": "coding", "tags": ["t"],
        "created": "2026-11-01", "updated": "2026-11-01",
        "lifecycle": "active", "quality": 7, "source": "manual",
    }
    base.update(kw)
    return base


def test_valid_entry_passes():
    assert validate_entry_text(dump_entry(_fm(), "正文")) == []


@pytest.mark.parametrize("field", ["id", "convention", "title", "type", "domain",
                                   "tags", "created", "updated", "lifecycle",
                                   "quality", "source"])
def test_missing_required_field_fails(field):
    fm = _fm()
    del fm[field]
    errs = validate_entry_text(dump_entry(fm, "x"))
    assert any(field in e for e in errs), errs


def test_convention_must_match_exactly():
    errs = validate_entry_text(dump_entry(_fm(convention="kb-v2"), "x"))
    assert any("convention" in e for e in errs)


def test_id_format():
    errs = validate_entry_text(dump_entry(_fm(id="手写id"), "x"))
    assert any("id" in e for e in errs)


def test_enums_and_ranges():
    assert validate_entry_text(dump_entry(_fm(type="bad"), "x"))
    assert validate_entry_text(dump_entry(_fm(lifecycle="draft"), "x"))
    assert validate_entry_text(dump_entry(_fm(source="ai"), "x"))
    assert validate_entry_text(dump_entry(_fm(quality=11), "x"))
    assert validate_entry_text(dump_entry(_fm(quality="高"), "x"))
    assert validate_entry_text(dump_entry(_fm(tags=[]), "x"))


def test_extra_fields_allowed():
    assert validate_entry_text(dump_entry(_fm(supersedes="kb_x", feedback_ref="fb_y"), "x")) == []


def test_domain_must_be_declared(repo):
    cfg = load_config(repo)
    known = set(domains(cfg))
    assert validate_entry_text(dump_entry(_fm(domain="coding"), "x"), known) == []
    assert validate_entry_text(dump_entry(_fm(domain="nope"), "x"), known)


def test_feedback_validation():
    ok = {"feedback_id": new_id("fb"), "submitted_at": "2026-11-12T10:00:00+08:00",
          "source_agent": "t", "issue_type": "missing", "scenario": "s"}
    assert validate_feedback(ok) == []
    bad = dict(ok, issue_type="guess")
    assert validate_feedback(bad)


def test_parse_roundtrip():
    text = dump_entry(_fm(), "多行\n正文\n")
    fm, body, err = parse_frontmatter(text)
    assert err is None and fm["convention"] == "kb-v1" and "多行" in body


def test_cli(repo, capsys):
    from baichuan.validate import main

    assert main(["knowledge", "--root", str(repo)]) == 0
    (repo / "knowledge/coding").mkdir(parents=True, exist_ok=True)
    (repo / "knowledge/coding/bad.md").write_text("没有frontmatter", encoding="utf-8")
    assert main(["knowledge/coding/bad.md", "--root", str(repo)]) == 1
    out = capsys.readouterr().out
    assert "缺少 frontmatter" in out
