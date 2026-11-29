"""知识条目读写、归一化、相似度。"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .schema import dump_entry, parse_frontmatter, today

_WS_RE = re.compile(r"\s+")


def norm_text(s: str) -> str:
    """字面去重用的归一化：去掉全部空白并小写。"""
    return _WS_RE.sub("", s).lower()


def content_hash(body: str) -> str:
    return hashlib.sha256(norm_text(body).encode("utf-8")).hexdigest()


def shingles(s: str, n: int = 3) -> set[str]:
    """字符 n-gram 集合（对中英文都可用，无需分词）。"""
    t = norm_text(s)
    if len(t) < n:
        return {t} if t else set()
    return {t[i:i + n] for i in range(len(t) - n + 1)}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def read_entry(path: str | Path) -> tuple[dict, str]:
    text = Path(path).read_text(encoding="utf-8")
    fm, body, err = parse_frontmatter(text)
    if err:
        raise ValueError(f"{path}: {err}")
    return fm, body


def write_entry(path: str | Path, fm: dict, body: str) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(dump_entry(fm, body), encoding="utf-8")


def iter_entries(root: str | Path, subdirs=("knowledge", "candidates")) -> list[Path]:
    from .paths import Layout

    lay = Layout(root)
    out: list[Path] = []
    for sd in subdirs:
        base = lay.runtime / sd
        if base.is_dir():
            out.extend(sorted(base.rglob("*.md")))
    return out


def rel(root: str | Path, path: str | Path) -> str:
    from .paths import Layout

    return Path(path).resolve().relative_to(Layout(root).runtime).as_posix()


_slug_re = re.compile(r"[^0-9a-zA-Z\u4e00-\u9fff]+")


def slug(title: str, limit: int = 24) -> str:
    s = _slug_re.sub("-", title.strip()).strip("-").lower()
    return (s[:limit].strip("-") or "untitled")


def entry_domain_from_fm(fm: dict) -> str:
    return str(fm.get("domain", ""))


def bump_updated(fm: dict) -> dict:
    fm["updated"] = today()
    return fm
