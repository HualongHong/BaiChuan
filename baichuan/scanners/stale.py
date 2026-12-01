"""扫描器三：过期检测（safe_auto_apply，仅降级不删除）。

两类信号，处置不同：
- 时间：lifecycle=active 且 updated 早于 stale_threshold_days → 直接降级 stale；
- 引用漂移：正文中的路径引用在知识库根与 stale_check_repos 下都不存在
  → 只进 review-queue 人工确认，**不直接降级 lifecycle**（BUG-003）。

引用漂移只作提示的原因：知识库位于项目目录内时，项目根相对路径相对
知识库根解析必然「不存在」；且扫描器无法区分「应当存在的引用」与
「刻意记录的历史路径」。需要项目根解析时配置 stale_check_repos: ["../"]。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path

from .. import config as cfgmod
from ..entries import iter_entries, read_entry, rel, write_entry
from ..paths import Layout
from ..schema import today

# basename 允许前导点：.mcp.json 不再被截成 mcp.json
_REF_RE = re.compile(r"(?:[\w\-]+/)*\.?[\w\-]+\.(?:py|md|yaml|yml|toml|json|sh|ts|tsx|js|jsx|csv|bib|tex)\b")


def _resolve_ref(root: Path, extra_roots: list[Path], ref: str) -> bool:
    if ref.startswith("./"):
        ref = ref[2:]  # 只去显式的 ./ 前缀；前导点是文件名的一部分（.mcp.json）
    candidates = [root / ref, *(r / ref for r in extra_roots)]
    return any(c.exists() for c in candidates)


def _flag_drift(lay: Layout, root: Path, p: Path, fm: dict,
                missing_refs: list[str], dry_run: bool) -> str:
    """引用漂移 → review-queue 提示项（幂等：同路径同批引用不重复建）。"""
    rp = rel(root, p)
    rid = f"rq_stale_refs_{hashlib.sha1(rp.encode()).hexdigest()[:10]}"
    if not dry_run:
        f = lay.review_queue / f"{rid}.json"
        if not f.exists():
            refs = ", ".join(missing_refs[:5])
            draft = (
                f"# 引用漂移确认（请人工处理后 resolve）\n\n"
                f"## 条目：{fm.get('title')}（{rp}）\n\n"
                f"正文引用了不存在的路径：{refs}\n\n"
                f"## 处理建议\n\n"
                f"- 引用笔误/已移动 → 修订正文路径后 resolve 为 merge\n"
                f"- 确已失效 → 走 submit_feedback(outdated) 正规修订\n"
                f"- 刻意记录的历史路径 → resolve 为 suppress 并注明\n"
            )
            f.write_text(json.dumps({
                "id": rid, "kind": "stale_refs", "status": "open", "created": today(),
                "title": f"引用漂移: {fm.get('title')}",
                "entries": [rp],
                "reason": f"正文引用不存在: {refs}",
                "merge_draft_path": None,
                "draft_text": draft,
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rid


def run(root: str | Path, dry_run: bool = True) -> dict:
    lay = Layout(root)
    cfg = cfgmod.load_config(root)
    limit = int(cfg.get("stale_threshold_days", 90))
    extra_roots = [Path(cfg["_root"]) / p for p in (cfg.get("stale_check_repos") or [])]

    marked: list[dict] = []
    flagged: list[dict] = []
    for p in iter_entries(root, subdirs=("knowledge",)):
        fm, body = read_entry(p)
        if fm.get("lifecycle") != "active":
            continue
        reasons: list[str] = []
        try:
            age = (date.today() - date.fromisoformat(str(fm.get("updated", "1970-01-01")))).days
            if age > limit:
                reasons.append(f"updated 距今 {age} 天 > 阈值 {limit} 天")
        except ValueError:
            reasons.append(f"updated 日期非法: {fm.get('updated')!r}")
        missing_refs = sorted({
            m.group(0) for m in _REF_RE.finditer(body)
            if not _resolve_ref(lay.root, extra_roots, m.group(0))
        })
        if missing_refs:
            rid = _flag_drift(lay, Path(root), p, fm, missing_refs, dry_run)
            flagged.append({"path": rel(root, p), "id": fm.get("id"),
                            "missing_refs": missing_refs, "review": rid})
        if not reasons:
            continue
        marked.append({"path": rel(root, p), "id": fm.get("id"), "reasons": reasons})
        if not dry_run:
            fm["lifecycle"] = "stale"
            fm["updated"] = today()
            write_entry(p, fm, body)
    return {"marked": marked, "flagged": flagged, "dry_run": dry_run}
