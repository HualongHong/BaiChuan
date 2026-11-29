"""ima 历史知识导入：导出文件投递 connectors/ima/inbox/ → feedback 记录。"""
from __future__ import annotations

from pathlib import Path

from ..paths import Layout
from . import import_files

AGENT = "importer-ima"


def import_ima(root: str | Path, inbox_dir: str | Path | None = None,
               dry_run: bool = True) -> dict:
    lay = Layout(root)
    base = Path(inbox_dir) if inbox_dir else lay.connectors / "ima" / "inbox"
    files: list[tuple[str, str]] = []
    if base.is_dir():
        for p in sorted(base.rglob("*.md")):
            try:
                files.append((f"ima:{p.relative_to(base).as_posix()}",
                              p.read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError):
                continue
    return import_files(root, files, AGENT, dry_run=dry_run)
