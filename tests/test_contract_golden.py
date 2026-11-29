"""golden 基线守护：真调用用例的结果与冻结基线一致（全工具覆盖）。"""
from __future__ import annotations

from baichuan.contract import load_golden, load_tools
from baichuan.contract.fixtures import CASES, run_cases


def test_golden_matches_live_calls():
    assert run_cases() == load_golden()


def test_every_tool_has_a_golden_case():
    tools = {t["name"] for t in load_tools()["tools"]}
    covered = {c.tool for c in CASES}
    assert tools <= covered, f"缺少 golden 用例的工具: {sorted(tools - covered)}"


def test_golden_cases_are_deterministic_in_sequence():
    """同一进程内连续两次重放必须一致（捕捉顺序性副作用）。"""
    assert run_cases() == run_cases()
