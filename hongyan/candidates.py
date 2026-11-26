"""候选确认：candidates/ → knowledge/<domain>/（人类确认是唯一的晋升门控）。

排序提示：命中该域双信号阈值（recall/retention，来自使用台账）者标 recommended。
"""
from __future__ import annotations

from pathlib import Path

from . import config as cfgmod
from . import ledger
from .entries import bump_updated, iter_entries, read_entry, rel, write_entry
from .paths import Layout


def pending_list(root: str | Path) -> list[dict]:
    lay = Layout(root)
    cfg = cfgmod.load_config(root)
    pending = [(p, read_entry(p)[0]) for p in iter_entries(root, subdirs=("candidates",))]
    stats = ledger.stats_many(root, (fm.get("id", "") for _, fm in pending))

    out: list[dict] = []
    for p, fm in pending:
        domain = fm.get("domain", "")
        th = (cfgmod.domains(cfg).get(domain) or {}).get("promotion_threshold") or {}
        st = stats[fm.get("id", "")]
        recommended = bool(th) and st["recall"] >= th.get("recall", 10**9) and st["retention"] >= th.get("retention", 2)
        out.append({
            "path": rel(root, p),
            "id": fm.get("id"),
            "title": fm.get("title"),
            "domain": domain,
            "quality": fm.get("quality"),
            "supersedes": fm.get("supersedes", ""),
            "recall": st["recall"],
            "retention": round(st["retention"], 2),
            "recommended": recommended,
        })
    out.sort(key=lambda x: (not x["recommended"], x["path"]))
    return out


def promote(root: str | Path, candidate_rel_path: str, dry_run: bool = False) -> dict:
    lay = Layout(root)
    src = lay.safe_join(candidate_rel_path)
    if not src.is_file():
        raise FileNotFoundError(f"候选不存在: {candidate_rel_path}")
    fm, body = read_entry(src)
    domain = fm.get("domain", "")
    decl = cfgmod.domains(cfgmod.load_config(root)).get(domain)
    if not decl:
        raise ValueError(f"domain {domain!r} 未在 kb-config.yaml 中声明")
    target = lay.safe_join(str(decl["path"])) / src.name
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        fm["lifecycle"] = "active"
        bump_updated(fm)
        write_entry(target, fm, body)
        src.unlink()
    return {"from": candidate_rel_path, "to": rel(root, target), "lifecycle": "active"}


def archive_candidate(root: str | Path, candidate_rel_path: str, dry_run: bool = False) -> dict:
    lay = Layout(root)
    src = lay.safe_join(candidate_rel_path)
    target = lay.archive_duplicates / src.name
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        src.replace(target)
    return {"from": candidate_rel_path, "to": rel(root, target)}
