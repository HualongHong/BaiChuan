"""扫描器三：过期检测（safe_auto_apply，仅降级不删除）。

两类信号：
- 时间：lifecycle=active 且 updated 早于 stale_threshold_days；
- 引用漂移：正文中的文件路径/文件名引用在知识库与配置的 stale_check_repos 中均不存在。
命中 → lifecycle 置 stale（恢复需 verify_entry 人工核验）。
"""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from .. import config as cfgmod
from ..entries import iter_entries, read_entry, rel, write_entry
from ..paths import Layout
from ..schema import today

_REF_RE = re.compile(r"(?:[\w\-]+/)*[\w\-]+\.(?:py|md|yaml|yml|toml|json|sh|ts|tsx|js|jsx|csv|bib|tex)\b")


def _resolve_ref(root: Path, extra_roots: list[Path], ref: str) -> bool:
    ref = ref.lstrip("./")
    candidates = [root / ref, *(r / ref for r in extra_roots)]
    return any(c.exists() for c in candidates)


def run(root: str | Path, dry_run: bool = True) -> dict:
    lay = Layout(root)
    cfg = cfgmod.load_config(root)
    limit = int(cfg.get("stale_threshold_days", 90))
    extra_roots = [Path(cfg["_root"]) / p for p in (cfg.get("stale_check_repos") or [])]

    marked: list[dict] = []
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
            reasons.append(f"引用不存在: {', '.join(missing_refs[:5])}")
        if not reasons:
            continue
        marked.append({"path": rel(root, p), "id": fm.get("id"), "reasons": reasons})
        if not dry_run:
            fm["lifecycle"] = "stale"
            fm["updated"] = today()
            write_entry(p, fm, body)
    return {"marked": marked, "dry_run": dry_run}
