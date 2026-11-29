"""Git 存量知识导入：本地路径或 https URL（clone 到临时目录）→ feedback 记录。"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from . import import_files

AGENT = "importer-git"


def _looks_like_url(source: str) -> bool:
    return source.startswith(("http://", "https://", "git@"))


def collect(source: str, subdir: str = "") -> list[tuple[str, str]]:
    """返回 [(source_ref, markdown 文本)]。"""
    tmp: tempfile.TemporaryDirectory | None = None
    if _looks_like_url(source):
        tmp = tempfile.TemporaryDirectory(prefix="baichuan-import-")
        subprocess.run(["git", "clone", "--depth", "1", source, tmp.name],
                       check=True, capture_output=True, text=True)
        base = Path(tmp.name)
    else:
        base = Path(source).resolve()
        if not base.is_dir():
            raise FileNotFoundError(f"导入源不是目录: {source}")
    files: list[tuple[str, str]] = []
    search = (base / subdir) if subdir else base
    for p in sorted(search.rglob("*.md")):
        if ".git" in p.parts:
            continue
        ref = p.relative_to(base).as_posix()
        try:
            files.append((f"git:{source}#{ref}", p.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError):
            continue
    if tmp is not None:
        tmp.cleanup()
    return files


def import_git(root: str | Path, source: str, subdir: str = "", dry_run: bool = True) -> dict:
    files = collect(source, subdir)
    return import_files(root, files, AGENT, dry_run=dry_run)
