"""Git 快照、追溯与子进程统一入口。"""
from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

GIT_TIMEOUT = 60


def run_git(args: list[str], *, cwd: str | Path | None = None,
            check: bool = True, timeout: int = GIT_TIMEOUT) -> subprocess.CompletedProcess[str]:
    """统一的 git 子进程入口（失败关闭：非零退出或超时都抛 RuntimeError）。

    stdin 必须显式断开：MCP 服务端的 stdin 是宿主→服务端的 JSON-RPC 管道
    （写端常驻、永不 EOF）。若让 git 继承它，Git for Windows 的 git.exe 会
    阻塞在读 stdin 上，communicate() 永远等不到 stdout/stderr 的 EOF，
    整次工具调用挂死到宿主超时（BUG-001）。git clone 缺凭据时也会从
    「交互等待」变为快速失败，符合失败关闭语义。
    """
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"git {' '.join(args[:2])} 超时（{timeout}s）") from e
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])} 失败: {r.stderr.strip()[:200]}")
    return r


def _git(root: Path, *args: str) -> str:
    return run_git(["-C", str(root), *args]).stdout.strip()


def ensure_repo(root: str | Path) -> None:
    """运行工作区不是 Git 仓库时独立初始化，避免快照落入技能代码仓库。"""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if not (root / ".git").exists():
        _git(root, "init", "-q")
    head = run_git(["-C", str(root), "rev-parse", "--verify", "HEAD"], check=False)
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
