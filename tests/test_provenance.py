"""条目前世今生（baichuan/provenance.py）：从既有事实组合溯源链。

repo fixture 是 git 工作区（conftest 初始化并提交一次），feedback 记录与
ledger 事件均可从流水线自然产生。
"""
from __future__ import annotations

import json

from baichuan import feedback as fbmod
from baichuan.ledger import record
from baichuan.provenance import lineage
from baichuan.triage import run_triage


def _triage_one(repo, make_feedback):
    make_feedback(issue="missing", scenario="python 函数报错缺少示例")
    run_triage(repo, dry_run=False)
    candidates = list((repo / "candidates").rglob("*.md"))
    assert candidates
    from baichuan.entries import read_entry
    fm, _ = read_entry(candidates[0])
    return fm["id"], fm["feedback_ref"]


def test_lineage_composes_feedback_chain(repo, make_feedback):
    entry_id, fb_id = _triage_one(repo, make_feedback)
    chain = lineage(repo, entry_id)

    assert chain["entry"]["id"] == entry_id
    assert chain["entry"]["source"] == "feedback"
    assert chain["entry"]["feedback_ref"] == fb_id
    assert chain["feedback"] is not None
    assert chain["feedback"]["feedback_id"] == fb_id
    assert chain["feedback"]["issue_type"] == "missing"
    # repo fixture 是 git 工作区：候选文件应有提交轨迹（triage 后已 commit？没有——
    # 只有 fixture 初始化的一次提交；新文件未提交时 git log 无记录，允许为空）
    assert isinstance(chain["history"], list)


def test_lineage_includes_ledger_events(repo, make_feedback):
    entry_id, fb_id = _triage_one(repo, make_feedback)
    record(repo, entry_id, "recalled")

    chain = lineage(repo, entry_id)
    blob = json.dumps(chain["ledger"], ensure_ascii=False)
    assert entry_id in blob


def test_lineage_missing_entry(repo):
    result = lineage(repo, "kb_ffffffffffff")
    assert "error" in result


def test_lineage_redacts_secrets(repo, make_feedback):
    make_feedback(issue="missing",
                  scenario="缺少 api_key=lineage-secret 的说明")
    run_triage(repo, dry_run=False)
    candidates = list((repo / "candidates").rglob("*.md"))
    from baichuan.entries import read_entry
    fm, _ = read_entry(candidates[0])

    chain = lineage(repo, fm["id"])
    blob = json.dumps(chain, ensure_ascii=False)
    assert "lineage-secret" not in blob
    assert "[REDACTED]" in blob
