"""契约自洽性测试：不依赖 router，插件仓里也必须能跑通。"""

from __future__ import annotations

from pathlib import Path

import pytest

from feishu_bridge import (
    CONTRACT_VERSION,
    ERROR_CODES,
    TOOL_NAMES,
    ContractViolation,
    assert_tool_set,
    load_config,
    load_errors,
    load_events,
    load_golden_cases,
    load_identity,
    load_tools,
    tool_names,
    validate_envelope,
)

CONTRACT_ROOT = Path(__file__).resolve().parents[1] / "contract"


def test_contract_version_consistent():
    # 合并视图（load_tools）声明当前版本；分文件是冻结历史件，只要求不晚于当前版本
    assert load_tools()["contract_version"] == CONTRACT_VERSION
    for loader in (load_errors, load_identity, load_events, load_config):
        assert loader()["contract_version"] <= CONTRACT_VERSION


def test_tool_names_match_frozen_contract():
    # 冻结文件按字母序排，TOOL_NAMES 按语义序排：比集合，不比顺序
    assert set(tool_names()) == set(TOOL_NAMES)
    assert len(TOOL_NAMES) == 16
    assert len(set(tool_names())) == 16
    assert_tool_set(tool_names())


def test_generated_tool_contract_matches_frozen_copy():
    generated = CONTRACT_ROOT / "tools.generated.json"
    frozen = CONTRACT_ROOT / "tools.v2.1.json"
    if not generated.is_file():
        pytest.skip("没有生成态契约（跑 scripts/dump_tools.py 才有）")
    assert generated.read_text(encoding="utf-8") == frozen.read_text(encoding="utf-8")


def test_error_codes_match_contract():
    codes = [c["code"] for c in load_errors()["codes"]]
    assert codes == list(ERROR_CODES)
    assert len(codes) == 8


def test_golden_cases_cover_every_error_code():
    cases = load_golden_cases()
    assert cases
    seen = set()
    for case in cases:
        assert case["tool"] in TOOL_NAMES
        resp = case["response"]
        assert "ok" in resp
        if not resp["ok"]:
            code = resp["error"]["code"]
            assert code in ERROR_CODES
            seen.add(code)
    assert seen == set(ERROR_CODES)


def test_config_has_fifteen_parameters():
    doc = load_config()
    names = [p["name"] for p in doc["parameters"]]
    assert len(names) == 15
    assert len(set(names)) == 15


def test_identity_contract():
    doc = load_identity()
    assert doc["gate_order"][0] == "身份解析"
    assert doc["principal"]["fields"]["key_id"] == "str"
    assert set(doc["roles"]) == {"artifact_registry", "metric_long", "review_table"}


def test_events_contract():
    doc = load_events()
    assert doc["subscription"]["event"] == "im.message.receive_v1"
    assert doc["callback_discipline"]["external_api_calls"] == 0
    assert doc["callback_discipline"]["acl_decisions"] == 0
    assert doc["queue"]["no_auto_retry"] is True
    assert doc["limits"]["get_pending_max"] == 50
    assert doc["limits"]["list_records_max"] == 500


def test_validate_envelope_accepts_success():
    validate_envelope({"ok": True, "project_id": "proj_001"})


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"ok": False},
        {"ok": False, "error": {"code": "NOPE", "message": "x"}},
        {"ok": False, "error": {"code": "ACCESS_DENIED"}},
        "not a mapping",
    ],
)
def test_validate_envelope_rejects_bad_payload(payload):
    with pytest.raises(ContractViolation):
        validate_envelope(payload)
