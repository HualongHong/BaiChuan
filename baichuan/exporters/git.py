"""Git 知识库同步：仅镜像 knowledge/，实际推送仅在 dry_run=False 时执行。"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from ..entries import iter_entries, rel
from ..gitutil import run_git
from ..paths import Layout
from ..security import redact_sensitive


def _run(args: list[str], cwd: Path | None = None) -> str:
    """args 以 "git" 开头；失败时输出脱敏后抛错。"""
    result = run_git(list(args[1:]), cwd=cwd, check=False)
    if result.returncode != 0:
        error = redact_sensitive(result.stderr.strip())
        raise RuntimeError(f"Git 同步命令 {args[1]} 失败: {error}")
    return result.stdout.strip()


def _succeeds(args: list[str], cwd: Path) -> bool:
    return run_git(list(args[1:]), cwd=cwd, check=False).returncode == 0


def export_git(root: str | Path, repository: dict, dry_run: bool = True) -> dict:
    """把本地 knowledge/ 镜像到目标仓库，不触碰目标的其他目录。"""
    lay = Layout(root)
    files = [rel(root, p) for p in iter_entries(root, subdirs=("knowledge",))]
    summary = {"status": "dry_run" if dry_run else "pending", "files": files,
               "branch": repository.get("branch") or "", "dry_run": dry_run}
    if dry_run:
        return summary

    with tempfile.TemporaryDirectory(prefix="baichuan-git-sync-") as tmp:
        work = Path(tmp) / "repo"
        branch = str(repository.get("branch") or "").strip()
        _run(["git", "clone", "--depth", "1", repository["url"], str(work)])

        current = _run(["git", "branch", "--show-current"], cwd=work)
        remote_branch = bool(branch and _run(
            ["git", "ls-remote", "--heads", "origin", branch], cwd=work))
        if remote_branch:
            _run(["git", "fetch", "--depth", "1", "origin",
                  f"+refs/heads/{branch}:refs/remotes/origin/{branch}"], cwd=work)
        if branch and current != branch:
            if remote_branch:
                _run(["git", "checkout", "-b", branch, f"refs/remotes/origin/{branch}"], cwd=work)
            elif _succeeds(["git", "rev-parse", "--verify", "HEAD"], cwd=work):
                _run(["git", "checkout", "-b", branch], cwd=work)
            else:
                _run(["git", "checkout", "--orphan", branch], cwd=work)
            current = branch
        if not current:
            if not branch:
                raise RuntimeError("目标 Git 仓库没有可识别的当前分支，请在清单中设置 branch")
            _run(["git", "checkout", "--orphan", branch], cwd=work)
            current = branch
        branch = branch or current
        summary["branch"] = branch

        target = work / "knowledge"
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(lay.knowledge, target)
        if not _run(["git", "status", "--porcelain", "--", "knowledge"], cwd=work):
            summary["status"] = "unchanged"
            return summary

        author_name = os.environ.get("BAICHUAN_GIT_AUTHOR_NAME", "Baichuan Sync")
        author_email = os.environ.get(
            "BAICHUAN_GIT_AUTHOR_EMAIL", "baichuan-sync@users.noreply.github.com")
        _run(["git", "config", "user.name", author_name], cwd=work)
        _run(["git", "config", "user.email", author_email], cwd=work)
        _run(["git", "add", "--", "knowledge"], cwd=work)
        _run(["git", "commit", "-m", "chore: sync knowledge from Baichuan"], cwd=work)
        commit = _run(["git", "rev-parse", "HEAD"], cwd=work)
        _run(["git", "push", "origin", f"HEAD:{branch}"], cwd=work)
        summary.update({"status": "synchronized", "commit": commit})
        return summary
