"""程序自动甄别：feedback-inbox/ → candidates/（或 review-queue/）。

- missing                    → 生成 kb-v1 候选草稿（source: feedback）
- incorrect/outdated/conflict→ 生成挂接 target_entry 的修订候选（frontmatter 标 supersedes）
- ambiguity                  → 直接进 review-queue/
已甄别（triage_status=done/routed）的记录跳过，保证幂等。
"""
from __future__ import annotations

import json
from pathlib import Path

from . import config as cfgmod
from . import feedback as fbmod
from . import ledger
from .entries import slug, write_entry
from .paths import Layout
from .schema import new_id, today

DONE = {"done", "routed"}


def classify_domain(cfg: dict, text: str) -> str:
    hints = (cfg.get("triage") or {}).get("domain_hints") or {}
    best, best_hits = None, 0
    for domain, words in hints.items():
        hits = sum(1 for w in words if w and w in text)
        if hits > best_hits:
            best, best_hits = domain, hits
    return best or cfg["triage"]["default_domain"]


def _default_type(cfg: dict, domain: str) -> str:
    return (cfg["triage"].get("domain_type") or {}).get(domain, "domain-knowledge")


def _ontology_for(root) -> "object":
    """工作区词表（ontology.yaml 主 + kb-config 覆盖；加载期物化、带缓存）。"""
    from . import ontology as onto_mod

    return onto_mod.load(root)


def _domain_covered_tags(root, domain: str) -> list[str]:
    """该 domain 下既有条目（含候选）的全部标签：缺口推理的"已覆盖"侧。"""
    from .entries import iter_entries, read_entry

    tags: list[str] = []
    for path in iter_entries(root, subdirs=("knowledge", "candidates")):
        try:
            fm, _body = read_entry(path)
        except Exception:
            continue
        if str(fm.get("domain", "")) == domain:
            tags.extend(str(t) for t in (fm.get("tags") or []))
    return tags


def _review_item(lay: Layout, kind: str, title: str, payload: dict) -> Path:
    import hashlib

    h = hashlib.sha1(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:10]
    p = lay.review_queue / f"rq_{kind}_{h}.json"
    item = {
        "id": f"rq_{kind}_{h}",
        "kind": kind,
        "status": "open",
        "title": title,
        "created": today(),
        "payload": payload,
    }
    if not p.exists():
        p.write_text(json.dumps(item, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


def run_triage(root: str | Path, dry_run: bool = True) -> dict:
    lay = Layout(root)
    lay.ensure()
    cfg = cfgmod.load_config(root)
    summary = {"processed": 0, "candidates": [], "review_routed": [], "skipped": 0}

    for path, rec in fbmod.iter_feedback(root):
        if rec.get("triage_status") in DONE:
            summary["skipped"] += 1
            continue
        summary["processed"] += 1
        issue = rec["issue_type"]
        text = f"{rec.get('title', '')} {rec['scenario']} {rec.get('suggested_fix', '')}"
        domain = classify_domain(cfg, text)

        if issue == "ambiguity":
            if not dry_run:
                # 裁决项可能进入 Git；原始上下文仅保留在本地 feedback-inbox/。
                feedback = {
                    key: rec.get(key, "") for key in (
                        "feedback_id", "submitted_at", "source_agent", "issue_type",
                        "target_entry", "scenario", "suggested_fix",
                    )
                }
                _review_item(lay, "ambiguity", rec["scenario"][:60], {"feedback": feedback})
                fbmod.mark(path, triage_status="routed")
            summary["review_routed"].append(rec["feedback_id"])
            continue

        eid = new_id("kb")
        if issue == "missing":
            title = (rec.get("suggested_fix") or rec["scenario"]).strip().splitlines()[0][:60]
            body = (
                f"{rec['scenario'].strip()}\n\n"
                f"**修正方向**：{rec.get('suggested_fix', '').strip() or '（待补充）'}\n\n"
                f"> 来源反馈：{rec['feedback_id']}（{rec['source_agent']}）\n"
            )
            name = f"cand_{eid[3:11]}_{slug(title)}.md"
        else:  # incorrect / outdated / conflict → 修订候选
            target = rec.get("target_entry", "")
            title = f"[修订] {(rec.get('suggested_fix') or rec['scenario']).strip().splitlines()[0][:50]}"
            body = (
                f"针对 `{target or '未知条目'}` 的{issue}反馈。\n\n"
                f"**场景**：{rec['scenario'].strip()}\n\n"
                f"**修正方向**：{rec.get('suggested_fix', '').strip() or '（待补充）'}\n\n"
                f"> 来源反馈：{rec['feedback_id']}（{rec['source_agent']}）\n"
            )
            name = f"rev_{eid[3:11]}_{slug(title)}.md"

        fm = {
            "id": eid,
            "convention": "kb-v1",
            "title": title,
            "type": _default_type(cfg, domain),
            "domain": domain,
            "tags": _ontology_for(root).expand(
                [w for w in (cfg["triage"].get("domain_hints", {}).get(domain) or [])[:3]]
            ) or [domain.split("/")[0]],
            "created": today(),
            "updated": today(),
            "lifecycle": "candidate",
            "quality": 5,
            "source": "feedback",
            "feedback_ref": rec["feedback_id"],
        }
        if issue != "missing":
            fm["supersedes"] = rec.get("target_entry", "")
        else:
            # 缺口推理（SKOS 词表）：反馈暗示的概念闭包里，知识库尚未覆盖的层。
            # 例：coding 域 hints=[代码,函数,bug]，既有条目无人覆盖 debugging
            #     → gap=[debugging]，给确认人/导出 consumer 一个分派提示。
            gap = _ontology_for(root).gap_concepts(
                fm["tags"], _domain_covered_tags(root, domain))
            if gap:
                fm["gap"] = gap

        target_path = lay.candidates / domain.replace("/", "__") / name
        summary["candidates"].append(str(target_path.relative_to(lay.runtime)))
        if not dry_run:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            write_entry(target_path, fm, body)
            fbmod.mark(path, triage_status="done", candidate_path=str(target_path.relative_to(lay.runtime)))

    return summary


def candidate_stats(root: str | Path, fm: dict) -> dict:
    """供 candidates.py 使用的遥测摘要。"""
    return ledger.stats(root, fm.get("id", ""))
