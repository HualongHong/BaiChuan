"""条目归属表（ownership）的解析优先级与校验。"""
from __future__ import annotations

import pytest

from baichuan.config import load_config
from baichuan.ownership import (
    entry_project, filter_entries, load_ownership, ownership_projects,
)

BASE = """schema_version: "kb-v1"
domains:
  thesis/a:
    path: "knowledge/thesis/a/"
    project_id: "proj_001"
  thesis/b:
    path: "knowledge/thesis/b/"
  misc:
    path: "knowledge/misc/"
ownership:
  entries:
    kb_0000000000b1: "proj_002"
people: []
"""


def _cfg(tmp_path, text=BASE):
    (tmp_path / "kb-config.yaml").write_text(text, encoding="utf-8")
    return load_config(tmp_path)


def test_entry_project_frontmatter_wins(tmp_path):
    cfg = _cfg(tmp_path)
    fm = {"id": "kb_0000000000a1", "domain": "thesis/a", "project": "proj_009"}
    assert entry_project(fm, cfg) == "proj_009"


def test_entry_project_entries_override_beats_domain(tmp_path):
    cfg = _cfg(tmp_path)
    fm = {"id": "kb_0000000000b1", "domain": "thesis/a"}
    assert entry_project(fm, cfg) == "proj_002"


def test_entry_project_domain_fallback(tmp_path):
    cfg = _cfg(tmp_path)
    fm = {"id": "kb_0000000000a1", "domain": "thesis/a"}
    assert entry_project(fm, cfg) == "proj_001"


def test_entry_project_unowned(tmp_path):
    cfg = _cfg(tmp_path)
    assert entry_project({"id": "kb_0000000000c1", "domain": "thesis/b"}, cfg) is None
    assert entry_project({"id": "kb_0000000000c1"}, cfg) is None
    assert entry_project(None, cfg) is None


def test_load_ownership_rejects_bad_key(tmp_path):
    with pytest.raises(ValueError, match="kb_/fb_"):
        load_ownership(_cfg(tmp_path, BASE.replace("kb_0000000000b1", "xx_0000000000b1")))


def test_load_ownership_rejects_empty_project(tmp_path):
    with pytest.raises(ValueError, match="不能为空"):
        load_ownership(_cfg(tmp_path, BASE.replace('"proj_002"', '""')))


def test_load_ownership_rejects_non_dict(tmp_path):
    with pytest.raises(ValueError, match="映射"):
        load_ownership(_cfg(tmp_path, BASE.replace(
            "entries:\n    kb_0000000000b1: \"proj_002\"", "entries: [1, 2]")))


def test_ownership_projects_collects_both_levels(tmp_path):
    cfg = _cfg(tmp_path)
    assert ownership_projects(cfg) == {"proj_001", "proj_002"}


def test_filter_entries_splits_hits_and_unowned(tmp_path):
    cfg = _cfg(tmp_path)
    entries = [
        {"id": "kb_0000000000a1", "domain": "thesis/a"},            # proj_001
        {"id": "kb_0000000000b1", "domain": "thesis/a"},            # proj_002（覆盖）
        {"id": "kb_0000000000c1", "domain": "thesis/b"},            # 无归属
        {"id": "kb_0000000000d1", "domain": "thesis/a",
         "project": "proj_001"},                                    # 显式 proj_001
    ]
    hits, unowned = filter_entries(entries, "proj_001", cfg)
    assert [e["id"] for e in hits] == ["kb_0000000000a1", "kb_0000000000d1"]
    assert [e["id"] for e in unowned] == ["kb_0000000000c1"]


def test_repo_owns_entry_rules(tmp_path):
    from baichuan.ownership import repo_owns_entry

    cfg = _cfg(tmp_path)
    repo = {"name": "r1", "project_id": "proj_001"}
    assert repo_owns_entry(repo, {"project": "proj_001"}, cfg)
    assert not repo_owns_entry(repo, {"project": "proj_002"}, cfg)
    # 无归属：默认不接收，unowned_default=True（默认目标仓库）才接收
    assert not repo_owns_entry(repo, {"domain": "thesis/b"}, cfg)
    assert repo_owns_entry(repo, {"domain": "thesis/b"}, cfg, unowned_default=True)

    # domains 显式声明优先于条目级归属
    repo_d = {"name": "r2", "project_id": "proj_001", "domains": ["thesis/a"]}
    assert repo_owns_entry(repo_d, {"domain": "thesis/a", "project": "proj_999"}, cfg)
    assert not repo_owns_entry(repo_d, {"domain": "thesis/b"}, cfg)
