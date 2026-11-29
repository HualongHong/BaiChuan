"""triage：feedback 自动甄别 → candidates/ / review-queue/。"""
from __future__ import annotations

import json

from baichuan import feedback as fbmod
from baichuan.paths import Layout
from baichuan.triage import classify_domain, run_triage


def test_classify_domain_by_hints(repo):
    cfg = __import__("baichuan.config", fromlist=["load_config"]).load_config(repo)
    assert classify_domain(cfg, "python 代码报错了") == "coding"
    assert classify_domain(cfg, "latex 参考文献格式") == "writing/pitfalls"
    assert classify_domain(cfg, "这段话 ai味 太重") == "writing/de-ai"
    assert classify_domain(cfg, "完全无关的表述") == "domain"


def test_triage_missing_creates_candidate(repo, make_feedback, make_entry):
    make_feedback(issue_type="missing",
                  scenario="python 函数报错，需要记录排查经验",
                  suggested_fix="先写最小复现再定位")
    s = run_triage(repo, dry_run=True)
    assert s["processed"] == 1 and len(s["candidates"]) == 1
    assert not list(Layout(repo).candidates.rglob("*.md"))  # dry_run 不写

    s = run_triage(repo, dry_run=False)
    cands = list(Layout(repo).candidates.rglob("*.md"))
    assert len(cands) == 1
    text = cands[0].read_text(encoding="utf-8")
    assert "candidates/coding" in str(cands[0]).replace("\\", "/")
    assert "source: feedback" in text
    # feedback 已标记，重跑幂等
    s2 = run_triage(repo, dry_run=False)
    assert s2["processed"] == 0 and s2["skipped"] == 1


def test_triage_revision_candidate(repo, make_feedback, make_entry):
    entry = make_entry(title="目标条目", body="原文")
    make_feedback(issue_type="incorrect", target_entry=str(entry.relative_to(repo)),
                  scenario="条目内容与实际不符", suggested_fix="应该改为 X")
    run_triage(repo, dry_run=False)
    revs = list(Layout(repo).candidates.rglob("rev_*.md"))
    assert len(revs) == 1
    assert "supersedes" in revs[0].read_text(encoding="utf-8")


def test_triage_ambiguity_goes_to_review(repo, make_feedback):
    make_feedback(issue_type="ambiguity", scenario="这条目我没看懂想表达什么",
                  raw_context="不应复制到裁决队列的私密原文")
    run_triage(repo, dry_run=False)
    items = list(Layout(repo).review_queue.glob("rq_ambiguity_*.json"))
    assert len(items) == 1
    text = items[0].read_text(encoding="utf-8")
    rec = json.loads(text)
    assert rec["status"] == "open"
    assert "raw_context" not in rec["payload"]["feedback"]
    assert "不应复制到裁决队列的私密原文" not in text


def test_seeds_triage_end_to_end(repo):
    """tests/fixtures/seeds 的 8 条示例 feedback 全部能产出候选。"""
    import shutil
    from pathlib import Path

    seeds = Path(__file__).parent / "fixtures" / "seeds"
    for f in seeds.glob("*.json"):
        shutil.copy(f, Layout(repo).feedback_inbox / f.name)
    s = run_triage(repo, dry_run=False)
    assert s["processed"] == 8
    cands = list(Layout(repo).candidates.rglob("*.md"))
    assert len(cands) == 8
    names = [c.as_posix() for c in cands]
    assert sum("candidates/coding" in n for n in names) == 2
    assert sum("candidates/domain" in n for n in names) == 2
    assert sum("candidates/writing__" in n for n in names) == 4
