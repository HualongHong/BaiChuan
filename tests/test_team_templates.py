"""WP6 测试：三模板可加载 + repositories 段校验。"""
from __future__ import annotations

import glob

import yaml

from baichuan.team import validate_team


def test_all_team_templates_validate():
    templates = sorted(glob.glob("config/team*.example.yaml"))
    assert len(templates) == 3, f"应有三份团队模板: {templates}"
    purposes = set()
    for path in templates:
        data = yaml.safe_load(open(path, encoding="utf-8"))
        assert validate_team(data) == [], f"{path} 校验失败"
        purposes.add(data["purpose"])
    assert purposes == {"research", "engineering", "writing"}


def test_team_repositories_section_validation(ws):
    base = {"schema_version": "team-v1"}
    good = dict(base, repositories=[
        {"name": "h", "type": "host",
         "carriers": {"kb_entry": "both"}, "authority": ["kb_entry"]},
        {"name": "t", "type": "bitable", "carriers": {"table_record": "pull"}},
    ])
    assert validate_team(good) == []
    bad = dict(base, repositories=[
        {"name": "x", "type": "nonsense"},
        {"name": "y", "type": "git",
         "carriers": {"kb_entry": "push"}, "authority": ["kb_entry"]},
        {"name": "z", "type": "git", "carriers": {"ghost": "push"}},
    ])
    errs = validate_team(bad)
    assert any("未支持" in e for e in errs)
    assert any("必须声明 both" in e for e in errs)
    assert any("未注册载体" in e for e in errs)


def test_team_policy_audit_levels(ws):
    assert validate_team({"schema_version": "team-v1",
                          "policy": {"audit": "none"}}) == []
    assert any("audit" in e for e in validate_team(
        {"schema_version": "team-v1", "policy": {"audit": "verbose"}}))
