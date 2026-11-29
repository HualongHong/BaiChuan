"""Git 快照与追溯。"""
from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path


def _git(root: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败: {r.stderr.strip()}")
    return r.stdout.strip()


def ensure_repo(root: str | Path) -> None:
    """运行工作区不是 Git 仓库时独立初始化，避免快照落入技能代码仓库。"""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if not (root / ".git").exists():
        _git(root, "init", "-q")
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
                          capture_output=True)
    if head.returncode != 0:
        name = os.environ.get("BAICHUAN_GIT_AUTHOR_NAME", "Baichuan Runtime")
        email = os.environ.get("BAICHUAN_GIT_AUTHOR_EMAIL", "baichuan-runtime@users.noreply.github.com")
        _git(root, "config", "user.name", name)
        _git(root, "config", "user.email", email)
        _git(root, "add", "-A")
        _git(root, "commit", "--allow-empty", "-m", "chore: initialize Baichuan runtime")


def ensure_tag(root: str | Path, prefix: str) -> str:
    """在执行 safe_auto_apply 前打快照 tag（pre-steward-<ts>），已存在同秒 tag 时加后缀。"""
    root = Path(root)
    ensure_repo(root)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    tag = f"{prefix}{ts}"
    n = 0
    existing = set(_git(root, "tag", "--list").splitlines())
    while tag in existing:
        n += 1
        tag = f"{prefix}{ts}-{n}"
    _git(root, "tag", tag)
    return tag


def diff_since(root: str | Path, tag: str) -> str:
    return _git(Path(root), "diff", "--stat", tag)


def list_tags(root: str | Path, prefix: str) -> list[str]:
    return [t for t in _git(Path(root), "tag", "--list").splitlines() if t.startswith(prefix)]
