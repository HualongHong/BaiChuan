"""kb_entry 载体的本地侧：knowledge/ 条目的 canonical 形式、哈希枚举与落盘。

canonical = {"frontmatter": <dict>, "body": <str>}；语义哈希见 base.canonical_hash。
item_key = 条目 id（kb_<12hex>）。
"""
from __future__ import annotations

from pathlib import Path

from ..config import domains, load_config
from ..entries import iter_entries, read_entry, write_entry
from .base import canonical_hash


def canonical_of(path: Path) -> dict:
    fm, body = read_entry(path)
    return {"frontmatter": fm, "body": (body or "").strip()}


def local_hashes(root) -> dict[str, str]:
    """knowledge/ 全部条目的 id -> canonical_hash。"""
    out: dict[str, str] = {}
    for p in iter_entries(root, subdirs=("knowledge",)):
        fm, _body = read_entry(p)
        eid = str(fm.get("id") or p.stem)
        out[eid] = canonical_hash(canonical_of(p))
    return out


def fetch_local(root, key: str) -> dict | None:
    for p in iter_entries(root, subdirs=("knowledge",)):
        fm, _body = read_entry(p)
        if str(fm.get("id") or p.stem) == key:
            return canonical_of(p)
    return None


def pull(root, key: str, canonical: dict, dry_run: bool = True) -> str:
    """把远端 canonical 落入本地：按条目 id 找现有文件就地更新（保留文件名），
    找不到才按 domain/title 新建。"""
    fm = dict(canonical.get("frontmatter") or {})
    fm["id"] = key
    dest: Path | None = None
    for p in iter_entries(root, subdirs=("knowledge",)):
        efm, _body = read_entry(p)
        if str(efm.get("id") or p.stem) == key:
            dest = p
            break
    if dest is None:
        cfg = load_config(root)
        domain = str(fm.get("domain") or "")
        decl = domains(cfg).get(domain)
        if decl is None:
            raise ValueError(f"条目 {key} 的 domain {domain!r} 未在 kb-config.yaml 声明")
        title = str(fm.get("title") or key)
        dest = Path(root) / decl["path"] / f"{key}_{title[:12]}.md"
    existed = dest.is_file()
    if existed and canonical_hash(canonical_of(dest)) == canonical_hash(canonical):
        return "skipped"
    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_entry(dest, fm, str(canonical.get("body") or "").strip())
    return "updated" if existed else "created"
