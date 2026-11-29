"""Obsidian 既有笔记导入：Vault Markdown → feedback，跳过配置与同步目录。"""
from __future__ import annotations

import os
from pathlib import Path

from . import import_files

AGENT = "importer-obsidian"


def import_obsidian(root: str | Path, vault_dir: str | Path | None = None,
                    subdir: str = "", managed_dir: str | Path | None = None,
                    dry_run: bool = True) -> dict:
    vault_value = vault_dir or os.environ.get("OBSIDIAN_VAULT_PATH", "")
    if not vault_value:
        raise ValueError("未提供 Obsidian Vault 路径或 OBSIDIAN_VAULT_PATH")
    vault = Path(vault_value).expanduser().resolve()
    if not vault.is_dir():
        raise ValueError("Obsidian Vault 不存在或不是目录")
    search = (vault / subdir).resolve()
    if not search.is_relative_to(vault) or not search.is_dir():
        raise ValueError("Obsidian 导入子目录越出 Vault 或不存在")
    managed_value = managed_dir or os.environ.get("OBSIDIAN_MANAGED_DIR", "Baichuan")
    managed = (vault / managed_value).resolve()

    files: list[tuple[str, str]] = []
    for path in sorted(search.rglob("*.md")):
        relative = path.relative_to(vault)
        if {".obsidian", ".trash", ".git"} & set(relative.parts):
            continue
        if path.is_relative_to(managed) or path.is_symlink():
            continue
        try:
            files.append((f"obsidian:{relative.as_posix()}", path.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError):
            continue
    return import_files(root, files, AGENT, dry_run=dry_run)
