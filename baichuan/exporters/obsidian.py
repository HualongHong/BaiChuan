"""Obsidian Vault 同步：只管理 Vault 内专属目录，保护手工修改。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..entries import iter_entries, rel
from ..security import redact_sensitive

MANIFEST = ".baichuan-manifest.json"


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _layout(vault: str | Path, managed_dir: str | Path) -> tuple[Path, Path, Path]:
    vault_path = Path(vault).expanduser().resolve()
    if not vault_path.is_dir():
        raise ValueError("Obsidian Vault 不存在或不是目录")
    relative = Path(managed_dir)
    if not str(managed_dir).strip() or relative.is_absolute() or str(relative) == ".":
        raise ValueError("OBSIDIAN_MANAGED_DIR 必须是 Vault 内的非空子目录")
    managed = (vault_path / relative).resolve()
    if managed == vault_path or not managed.is_relative_to(vault_path):
        raise ValueError("Obsidian 管理目录不能是 Vault 根目录或越出 Vault")
    return vault_path, managed, relative


def _target(managed: Path, relative: str) -> Path:
    target = (managed / relative).resolve()
    if not target.is_relative_to(managed):
        raise ValueError("Obsidian 目标路径越出管理目录")
    return target


def _load_manifest(path: Path) -> dict[str, str]:
    if path.is_symlink():
        raise ValueError("Obsidian 同步清单不能是符号链接")
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise ValueError("Obsidian 同步清单损坏，请检查 .baichuan-manifest.json") from e
    files = data.get("files")
    if not isinstance(files, dict):
        raise ValueError("Obsidian 同步清单缺少 files 对象")
    return {str(key): str(value) for key, value in files.items()}


def export_obsidian(root: str | Path, vault: str | Path, managed_dir: str | Path = "Baichuan",
                    dry_run: bool = True) -> dict:
    """同步 knowledge/；未登记或已手工修改的同名文件进入 conflicts，不覆盖。"""
    _vault, managed, relative_dir = _layout(vault, managed_dir)
    previous = _load_manifest(managed / MANIFEST)
    desired: dict[str, str] = {}
    redacted: list[str] = []
    for source in iter_entries(root, subdirs=("knowledge",)):
        relative = Path(rel(root, source)).relative_to("knowledge").as_posix()
        source_text = source.read_text(encoding="utf-8")
        output = redact_sensitive(source_text)
        desired[relative] = output
        if output != source_text:
            redacted.append(rel(root, source))

    result = {"status": "dry_run" if dry_run else "succeeded", "managed_dir": relative_dir.as_posix(),
              "files": sorted(desired), "created": [], "updated": [], "skipped": [],
              "deleted": [], "conflicts": [], "redacted": redacted, "dry_run": dry_run}
    next_manifest: dict[str, str] = {}

    for relative, output in sorted(desired.items()):
        target = _target(managed, relative)
        new_hash = _hash(output)
        old_hash = previous.get(relative)
        exists = target.exists()
        current_hash = _hash(target.read_text(encoding="utf-8")) if exists else ""
        if exists and current_hash == new_hash:
            result["skipped"].append(relative)
        elif exists and old_hash is None:
            result["conflicts"].append({"file": relative, "reason": "同名文件并非 Baichuan 管理"})
        elif exists and current_hash != old_hash:
            result["conflicts"].append({"file": relative, "reason": "文件已被手工修改"})
        elif exists:
            result["updated"].append(relative)
        else:
            result["created"].append(relative)

        if not result["conflicts"] or result["conflicts"][-1].get("file") != relative:
            next_manifest[relative] = new_hash
        elif old_hash is not None:
            next_manifest[relative] = old_hash

    for relative, old_hash in sorted(previous.items()):
        if relative in desired:
            continue
        target = _target(managed, relative)
        if not target.exists():
            continue
        current_hash = _hash(target.read_text(encoding="utf-8"))
        if current_hash != old_hash:
            result["conflicts"].append({"file": relative, "reason": "待删除文件已被手工修改"})
            next_manifest[relative] = old_hash
        else:
            result["deleted"].append(relative)

    if result["conflicts"]:
        result["status"] = "conflict"
    if dry_run:
        return result

    managed.mkdir(parents=True, exist_ok=True)
    changed = set(result["created"]) | set(result["updated"])
    for relative in sorted(changed):
        target = _target(managed, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(desired[relative], encoding="utf-8")
    for relative in result["deleted"]:
        _target(managed, relative).unlink()
    (managed / MANIFEST).write_text(json.dumps(
        {"version": 1, "files": next_manifest}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result
