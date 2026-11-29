"""契约漂移守护：内省/枚举/配置键/敏感模式 与冻结文件的一致性。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from baichuan import schema
from baichuan.contract import CONTRACT_DIR, load_errors, load_tools
from baichuan.contract.dump_tools import introspect

REPO_ROOT = Path(__file__).resolve().parent.parent

SENSITIVE_PATTERNS = [
    re.compile(r"cli_[0-9a-zA-Z]"),                       # 飞书 app id
    re.compile(r"\boc_[0-9a-f]"),                         # 飞书 chat id
    re.compile(r"\bou_[0-9a-f]"),                         # 飞书 open id
    re.compile(r"\b[0-9a-f]{32}\b"),                      # secret 形态
    re.compile(r"/(home|Users|WORKSPACE|opt)/"),          # 本机绝对路径
]


def test_tools_introspection_matches_frozen():
    assert introspect() == load_tools()


def test_frozen_tools_have_no_drift_after_regen():
    """再生器产物（tools.generated.json）与冻结文件逐字节一致。"""
    generated = CONTRACT_DIR / "tools.generated.json"
    assert generated.read_text(encoding="utf-8") == (CONTRACT_DIR / "tools.json").read_text(encoding="utf-8")


def test_error_enums_match_schema():
    errors = load_errors()
    assert set(errors["enums"]["issue_type"]) == schema.ISSUE_TYPES
    assert set(errors["enums"]["usage_event"]) == schema.USAGE_EVENTS


def test_config_env_keys_match_env_example():
    from baichuan.contract import load_config_contract

    example_keys = set()
    for line in (REPO_ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            example_keys.add(line.split("=", 1)[0])
    contract_keys = {item["name"] for item in load_config_contract()["env"]}
    assert contract_keys == example_keys


def test_contract_files_contain_no_sensitive_values():
    for path in sorted(CONTRACT_DIR.rglob("*.json")):
        text = path.read_text(encoding="utf-8")
        for pattern in SENSITIVE_PATTERNS:
            assert not pattern.search(text), f"{path.name} 命中敏感模式 {pattern.pattern}"


def test_tools_frozen_schema_shape():
    data = load_tools()
    names = [t["name"] for t in data["tools"]]
    assert len(names) == len(set(names)), "工具名重复"
    assert set(names) == {
        "entry_lineage", "feedback_query", "kb_export", "kb_import",
        "record_usage", "steward_inbox", "steward_inbox_resolve",
        "steward_policy", "steward_report", "steward_run", "steward_status",
        "submit_feedback", "verify_entry",
    }
    for tool in data["tools"]:
        schema_keys = set(tool["inputSchema"].keys())
        assert {"properties", "type"} <= schema_keys, f"{tool['name']} schema 缺键: {schema_keys}"
