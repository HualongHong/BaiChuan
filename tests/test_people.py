"""人员授权表（people 白名单）的裁决逻辑。"""
from __future__ import annotations

import pytest

from baichuan.config import load_config
from baichuan.people import can_drive, load_people, role_of, whitelist_enabled

BASE = """schema_version: "kb-v1"
domains:
  domain:
    path: "knowledge/domain/"
people:
  - open_id: "ou_admin"
    role: admin
    projects: ["proj_001"]
  - open_id: "ou_member"
    role: member
    projects: ["proj_001", "proj_002"]
  - open_id: "ou_viewer_all"
    role: viewer
  - open_id: "ou_stranger"
    role: member
    projects: ["proj_009"]
"""


def _cfg(tmp_path, text=BASE):
    (tmp_path / "kb-config.yaml").write_text(text, encoding="utf-8")
    return load_config(tmp_path)


def test_load_people_ok(tmp_path):
    people = load_people(_cfg(tmp_path))
    assert [p["open_id"] for p in people] == [
        "ou_admin", "ou_member", "ou_viewer_all", "ou_stranger"]
    assert people[2]["projects"] == []  # 空 projects = 适用全部项目


@pytest.mark.parametrize("bad,match", [
    ("  - open_id: \"\"\n    role: admin", "open_id"),
    ("  - open_id: \"ou_x\"\n    role: admin\n  - open_id: \"ou_x\"\n    role: member", "重复"),
    ("  - open_id: \"ou_x\"\n    role: root", "role"),
    ("  - open_id: \"ou_x\"\n    role: admin\n    projects: \"proj_001\"", "字符串数组"),
])
def test_load_people_validation(tmp_path, bad, match):
    text = "schema_version: \"kb-v1\"\ndomains:\n  domain:\n    path: \"knowledge/domain/\"\npeople:\n" + bad + "\n"
    (tmp_path / "kb-config.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=match):
        load_people(load_config(tmp_path))


def test_whitelist_disabled_when_empty(tmp_path):
    text = "schema_version: \"kb-v1\"\ndomains:\n  domain:\n    path: \"knowledge/domain/\"\n"
    (tmp_path / "kb-config.yaml").write_text(text, encoding="utf-8")
    cfg = load_config(tmp_path)
    assert not whitelist_enabled(cfg)
    assert can_drive(cfg, "ou_anyone", "proj_001") is True


def test_role_of_project_scoped(tmp_path):
    cfg = _cfg(tmp_path)
    assert role_of(cfg, "ou_admin", "proj_001") == "admin"
    assert role_of(cfg, "ou_admin", "proj_002") is None
    assert role_of(cfg, "ou_member", "proj_002") == "member"


def test_role_of_all_projects_entry(tmp_path):
    cfg = _cfg(tmp_path)
    assert role_of(cfg, "ou_viewer_all", "proj_999") == "viewer"


def test_role_of_no_project_query(tmp_path):
    cfg = _cfg(tmp_path)
    assert role_of(cfg, "ou_viewer_all") == "viewer"      # 全部项目条目可命中
    assert role_of(cfg, "ou_member") is None              # 限定项目的条目不泛化
    assert role_of(cfg, "ou_nobody", "proj_001") is None


def test_can_drive_by_role(tmp_path):
    cfg = _cfg(tmp_path)
    assert can_drive(cfg, "ou_admin", "proj_001") is True
    assert can_drive(cfg, "ou_member", "proj_001") is True
    assert can_drive(cfg, "ou_viewer_all", "proj_001") is False     # viewer 不能驱动写
    assert can_drive(cfg, "ou_viewer_all", "proj_001", write=False) is True
    assert can_drive(cfg, "ou_nobody", "proj_001") is False
