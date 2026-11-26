"""一致性测试：活的 router 行为 vs 冻结的 golden 基线。

router 源码不在（插件仓里通常没有）就 skip。
"""

from __future__ import annotations

import re

import pytest

from feishu_bridge import load_golden_cases

#: 每次跑都会变的时间戳字段，比对时剔除
VOLATILE = {"resolved_at", "synced_at", "locked_at", "created_at", "bound_at"}

#: 有些错误文案里内嵌了时间戳（例如「绑定于 2026-11-26 05:34:57」），一并归一
_TS = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}")


def _strip(obj):
    if isinstance(obj, dict):
        return {k: _strip(v) for k, v in obj.items() if k not in VOLATILE}
    if isinstance(obj, list):
        return [_strip(v) for v in obj]
    if isinstance(obj, str):
        return _TS.sub("<TS>", obj)
    return obj


def test_router_behaviour_matches_frozen_golden():
    dump_golden = pytest.importorskip("dump_golden")
    try:
        live = dump_golden.build_all_cases()
    except ImportError as exc:
        pytest.skip("router 源码不可用：%s" % exc)

    frozen = load_golden_cases()
    assert len(live) == len(frozen), "用例数量漂移"

    for actual, expected in zip(live, frozen):
        assert actual["tool"] == expected["tool"]
        assert actual["arguments"] == expected["arguments"]
        assert _strip(actual["response"]) == _strip(expected["response"]), (
            "行为漂移：%s %s" % (actual["tool"], actual["arguments"])
        )
