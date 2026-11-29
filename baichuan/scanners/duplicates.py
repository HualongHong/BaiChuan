"""扫描器一：字面去重（safe_auto_apply）。

按 (domain, 归一化标题, 归一化正文哈希) 分组；同组 ≥2 条视为字面重复。
保留 created 最早的一条，其余移入 archive/duplicates/（Git 历史保留完整记录）。
dedup_scope 决定哪些条目可同组：cross-domain=全部；within-domain=仅同域；
within-writing=同域或同属 writing/*。
"""
from __future__ import annotations

import shutil
from pathlib import Path

from .. import config as cfgmod
from ..entries import content_hash, iter_entries, norm_text, read_entry, rel
from ..paths import Layout


def _scope_ok(scope: str, da: str, db: str) -> bool:
    if scope == "cross-domain":
        return True
    if scope == "within-domain":
        return da == db
    if scope == "within-writing":
        return da == db or (da.startswith("writing/") and db.startswith("writing/"))
    return da == db


def run(root: str | Path, dry_run: bool = True) -> dict:
    lay = Layout(root)
    cfg = cfgmod.load_config(root)
    doms = cfgmod.domains(cfg)

    groups: dict[tuple, list[Path]] = {}
    metas: dict[Path, tuple[dict, str, str]] = {}
    for p in iter_entries(root, subdirs=("knowledge",)):
        fm, body = read_entry(p)
        if fm.get("lifecycle") in {"archived"}:
            continue
        # 分组键不含 domain：字面重复可跨域检测，是否归档由 dedup_scope 判定
        key = (norm_text(str(fm.get("title", ""))), content_hash(body))
        groups.setdefault(key, []).append(p)
        metas[p] = (fm, body, rel(root, p))

    kept: list[str] = []
    archived: list[str] = []
    for (_t, _h), paths in groups.items():
        if len(paths) < 2:
            continue
        paths.sort(key=lambda p: (str(metas[p][0].get("created", "")), metas[p][2]))
        keeper = paths[0]
        for other in paths[1:]:
            da, db = metas[other][0].get("domain", ""), metas[keeper][0].get("domain", "")
            scope = doms.get(da, {}).get("dedup_scope", "within-domain")
            if not _scope_ok(scope, da, db):
                continue
            archived.append(metas[other][2])
            kept.append(metas[keeper][2])
            if not dry_run:
                target = lay.archive_duplicates / f"{other.stem}.md"
                n = 1
                while target.exists():
                    target = lay.archive_duplicates / f"{other.stem}.{n}.md"
                    n += 1
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(other), target)
    return {"groups_checked": len([g for g in groups.values() if len(g) >= 2]),
            "kept": sorted(set(kept)), "archived": archived, "dry_run": dry_run}
