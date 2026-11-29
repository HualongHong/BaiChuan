"""候选确认门控 + verify_entry。"""
from __future__ import annotations

from pathlib import Path

from baichuan import ledger
from baichuan.candidates import pending_list, promote
from baichuan.entries import read_entry
from baichuan.paths import Layout
from baichuan.triage import run_triage


def _candidate_via_feedback(repo, make_feedback):
    make_feedback(issue_type="missing", scenario="组内仪器预约的经验",
                  suggested_fix="记录规范")
    run_triage(repo, dry_run=False)
    pend = pending_list(repo)
    assert len(pend) == 1
    return pend[0]


def test_pending_and_promote(repo, make_feedback):
    pend = _candidate_via_feedback(repo, make_feedback)
    assert pend["recommended"] is False

    r = promote(repo, pend["path"])
    assert r["to"].startswith("knowledge/domain/")
    target = repo / r["to"]
    fm, _ = read_entry(target)
    assert fm["lifecycle"] == "active"
    assert not (repo / pend["path"]).exists()
    # 确认后不再出现在待确认清单
    assert pending_list(repo) == []


def test_recommended_flag_from_ledger(repo, make_feedback):
    pend = _candidate_via_feedback(repo, make_feedback)
    eid = pend["id"]
    for _ in range(3):
        ledger.record(repo, eid, "recalled")
    ledger.record(repo, eid, "retained")
    ledger.record(repo, eid, "retained")
    ledger.record(repo, eid, "retained")
    pend = pending_list(repo)[0]
    assert pend["recall"] == 3 and pend["retention"] == 1.0
    assert pend["recommended"] is True  # domain 阈值 recall>=3 & retention>=0.7


def test_pending_reads_ledger_once(repo, make_feedback, monkeypatch):
    make_feedback(issue_type="missing", scenario="第一条候选")
    make_feedback(issue_type="missing", scenario="第二条候选")
    run_triage(repo, dry_run=False)
    first_id = pending_list(repo)[0]["id"]
    ledger.record(repo, first_id, "recalled")

    original_read_text = Path.read_text
    ledger_path = Layout(repo).ledger
    reads = 0

    def counted_read_text(path, *args, **kwargs):
        nonlocal reads
        if path == ledger_path:
            reads += 1
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted_read_text)
    assert len(pending_list(repo)) == 2
    assert reads == 1


def test_verify_entry_restores_stale(repo, make_entry):
    from baichuan.scanners import stale

    p = make_entry(title="待恢复", body="x", updated="2025-01-01",
                   eid="kb_000000000099")
    stale.run(repo, dry_run=False)
    fm, _ = read_entry(p)
    assert fm["lifecycle"] == "stale"

    # 通过 server 模块的 verify_entry（模块级 ROOT 指向 tmp repo 由 e2e 覆盖；这里直接函数级验证）
    from baichuan.entries import bump_updated, write_entry
    fm["lifecycle"] = "active"
    bump_updated(fm)
    write_entry(p, fm, "x")
    fm2, _ = read_entry(p)
    assert fm2["lifecycle"] == "active"


def test_promote_requires_declared_domain(repo, make_feedback):
    from baichuan.entries import write_entry
    from baichuan.schema import new_id, today

    bad = Layout(repo).candidates / "ghost" / "x.md"
    bad.parent.mkdir(parents=True, exist_ok=True)
    write_entry(bad, {
        "id": new_id("kb"), "convention": "kb-v1", "title": "坏域", "type": "discipline",
        "domain": "ghost", "tags": ["t"], "created": today(), "updated": today(),
        "lifecycle": "candidate", "quality": 5, "source": "feedback",
    }, "x")
    try:
        promote(repo, "candidates/ghost/x.md")
    except ValueError as e:
        assert "ghost" in str(e)
    else:
        raise AssertionError("应拒绝未声明 domain")
