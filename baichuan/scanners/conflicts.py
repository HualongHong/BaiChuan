"""扫描器二：冲突检测（review_required，绝不自动合并）。

同域内两类信号：
(a) 生命周期显式失效——同归一化标题，一侧 stale/archived、另一侧仍 active；
(b) 非字面高相似——不同内容哈希，但归一化 3-gram Jaccard ≥ 阈值。
命中写入 review-queue/，附双方原文与合并草稿骨架，等待 steward_inbox_resolve。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .. import config as cfgmod
from ..entries import content_hash, iter_entries, jaccard, norm_text, read_entry, rel, shingles
from ..paths import Layout
from ..schema import today


def _review_id(kind: str, a: str, b: str) -> str:
    pair = "|".join(sorted([a, b]))
    return f"rq_{kind}_{hashlib.sha1(pair.encode()).hexdigest()[:10]}"


def run(root: str | Path, dry_run: bool = True, threshold: float | None = None) -> dict:
    lay = Layout(root)
    cfg = cfgmod.load_config(root)
    if threshold is None:
        threshold = float(cfg.get("conflict_similarity_threshold", 0.6))

    entries: list[tuple[Path, dict, str, str, str, set[str]]] = []
    for p in iter_entries(root, subdirs=("knowledge",)):
        fm, body = read_entry(p)
        if fm.get("lifecycle") == "archived":
            continue
        # 配对比较是 O(n²)，只依赖单条内容的特征在这里各计算一次。
        entries.append((
            p, fm, body, norm_text(str(fm.get("title", ""))),
            content_hash(body), shingles(body),
        ))

    items: list[str] = []
    seen_pairs: set[tuple[str, str]] = set()

    def emit(kind: str, pa: Path, fa: dict, ba: str, pb: Path, fb: dict, bb: str, reason: str) -> None:
        ra, rb = rel(root, pa), rel(root, pb)
        if (ra, rb) in seen_pairs:
            return
        seen_pairs.add((ra, rb))
        rid = _review_id(kind, ra, rb)
        items.append(rid)
        if dry_run:
            return
        f = lay.review_queue / f"{rid}.json"
        if f.exists():
            return
        draft = (
            f"# 合并草稿（请人工编辑后通过 steward_inbox_resolve merge 提交）\n\n"
            f"## 条目 A：{fa.get('title')}（{ra}，lifecycle={fa.get('lifecycle')}）\n\n{ba.strip()}\n\n"
            f"## 条目 B：{fb.get('title')}（{rb}，lifecycle={fb.get('lifecycle')}）\n\n{bb.strip()}\n\n"
            f"## 合并结果（在此填写）\n\n"
        )
        f.write_text(json.dumps({
            "id": rid, "kind": kind, "status": "open", "created": today(),
            "title": f"{kind}: {fa.get('title')} × {fb.get('title')}",
            "entries": [ra, rb],
            "reason": reason,
            "merge_draft_path": None,
            "draft_text": draft,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for i in range(len(entries)):
        for j in range(i + 1, len(entries)):
            pa, fa, ba, ta, ha, sa = entries[i]
            pb, fb, bb, tb, hb, sb = entries[j]
            if fa.get("domain") != fb.get("domain"):
                continue
            la, lb = fa.get("lifecycle"), fb.get("lifecycle")
            # (a) 显式失效信号：同标题，一侧 stale/archived，另一侧 active
            if ta == tb and ta:
                pair = {la, lb}
                if ("stale" in pair or "archived" in pair) and ("active" in pair):
                    emit("lifecycle", pa, fa, ba, pb, fb, bb,
                         f"同标题 {fa.get('title')!r}，lifecycle 冲突: {la} vs {lb}")
                    continue
            # (b) 非字面高相似（排除字面重复——那是 duplicates 扫描器的领地）
            if ha == hb:
                continue
            sim = jaccard(sa, sb)
            if sim >= threshold:
                emit("similar", pa, fa, ba, pb, fb, bb,
                     f"相似度 {sim:.2f} ≥ 阈值 {threshold:.2f}（同域 {fa.get('domain')}）")

    return {"items": items, "threshold": threshold, "dry_run": dry_run}
