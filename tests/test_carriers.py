"""载体基础设施与仓库清单 v2 解析的单元测试。"""
from __future__ import annotations

import pytest

from baichuan.carriers import canonical_hash, decide_action, driver_for, known_carriers
from baichuan.repositories import parse_repositories


# ---------- canonical_hash ----------

def test_canonical_hash_ignores_key_order_and_whitespace():
    a = {"fm": {"title": "t", "tags": ["x"]}, "body": "hello"}
    b = {"body": "hello", "fm": {"tags": ["x"], "title": "t"}}
    assert canonical_hash(a) == canonical_hash(b)
    assert canonical_hash({"a": 1}) != canonical_hash({"a": 2})


# ---------- decide_action 三向矩阵 ----------

@pytest.mark.parametrize(
    "local, remote, base, expected",
    [
        (None, None, None, "skip"),
        ("L1", None, None, "push"),          # 首同步：仅本地有
        (None, "R1", None, "pull"),          # 首同步：仅远端有
        ("X", "X", None, "skip"),            # 首同步：双侧一致
        ("L1", "R1", None, "conflict"),      # 首同步：双侧不同
        ("B", "B", "B", "skip"),             # 双侧未变
        ("L2", "B", "B", "push"),            # 仅本地变
        ("B", "R2", "B", "pull"),            # 仅远端变
        ("L2", "R2", "B", "conflict"),       # 双侧都变且不一致
        ("L2", "L2", "B", "skip"),           # 双侧同步地变化（罕见，视为一致）
        (None, "B", "B", "conflict"),        # 本地消失：删除不传播 → 报告
        ("B", None, "B", "conflict"),        # 远端消失：删除不传播 → 报告
    ],
)
def test_decide_action_matrix(local, remote, base, expected):
    assert decide_action(local, remote, base) == expected


# ---------- 注册表 ----------

def test_builtin_carriers_registered():
    assert {"kb_entry", "table_record", "message", "ledger_state", "asset"} <= known_carriers()


def test_driver_wildcard_fallback():
    assert driver_for("no-such-platform", "kb_entry") is None


# ---------- repositories v2 ----------

def _repo(**over):
    base = {"name": "p", "role": "primary", "type": "git", "url": "https://example.com/a.git"}
    base.update(over)
    return [base, {"name": "s", "role": "sync", "type": "git", "url": "https://example.com/b.git"}]


def test_legacy_list_upgrades_to_carriers_push():
    repos = parse_repositories(_repo())
    assert repos[0]["carriers"] == {"kb_entry": "push"}
    assert repos[0]["authority"] == []


def test_carriers_declaration_and_authority():
    repos = parse_repositories(_repo(carriers={"kb_entry": "both", "ledger_state": "push"},
                                     authority=["kb_entry"]))
    assert repos[0]["carriers"] == {"kb_entry": "both", "ledger_state": "push"}
    assert repos[0]["authority"] == ["kb_entry"]


def test_authority_requires_both_mode():
    with pytest.raises(ValueError, match="both"):
        parse_repositories(_repo(carriers={"kb_entry": "push"}, authority=["kb_entry"]))


def test_unknown_carrier_rejected():
    with pytest.raises(ValueError, match="未注册载体"):
        parse_repositories(_repo(carriers={"kb_entry": "both", "nonsense": "push"}))


def test_host_type_accepts_local_path():
    repos = parse_repositories(_repo(type="host", url="/data/kb-hub",
                                     carriers={"kb_entry": "both", "ledger_state": "both"},
                                     authority=["kb_entry", "ledger_state"]))
    assert repos[0]["type"] == "host"


def test_host_type_accepts_file_url():
    repos = parse_repositories(_repo(type="host", url="file:///data/kb-hub"))
    assert repos[0]["type"] == "host"


def test_host_type_requires_url():
    with pytest.raises(ValueError, match="host"):
        parse_repositories(_repo(type="host", url=""))


def test_off_mode_drops_carrier():
    repos = parse_repositories(_repo(carriers={"kb_entry": "off", "ledger_state": "push"}))
    assert repos[0]["carriers"] == {"ledger_state": "push"}
