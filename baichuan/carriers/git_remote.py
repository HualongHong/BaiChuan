"""git 平台驱动：Git 远端/裸路径为 Hub 的载体交换（kb_entry + ledger_state）。

远端布局：仓库根下 knowledge/<domain>/*.md 与 .baichuan-state/ledger.jsonl。
本地路径或 file:// 直接读写（免克隆）；http(s) 每次操作浅克隆。
提交身份取 BAICHUAN_GIT_AUTHOR_NAME / BAICHUAN_GIT_AUTHOR_EMAIL（缺省公共占位）。
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ..config import domains, load_config
from ..entries import read_entry, write_entry
from . import kb_entry_local, ledger_local
from .base import canonical_hash

KNOWLEDGE_DIR = "knowledge"
STATE_DIR = ".baichuan-state"


def _local_git_dir(repository: dict) -> Path | None:
    value = str(repository.get("url") or "").strip()
    if value.startswith("file://"):
        value = unquote(urlsplit(value).path)
    if "://" in value or not value:
        return None
    return Path(value).expanduser().resolve()


def _git(args: list[str], cwd: Path) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])} 失败: {result.stderr.strip()[:200]}")
    return result.stdout.strip()


def _identity() -> list[str]:
    name = os.environ.get("BAICHUAN_GIT_AUTHOR_NAME", "").strip() or "Baichuan Sync"
    email = os.environ.get("BAICHUAN_GIT_AUTHOR_EMAIL", "").strip() or "baichuan-sync@example.invalid"
    return ["-c", f"user.name={name}", "-c", f"user.email={email}"]


def _entry_hashes(base: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    knowledge = base / KNOWLEDGE_DIR
    if not knowledge.is_dir():
        return out
    for p in sorted(knowledge.rglob("*.md")):
        try:
            fm, body = read_entry(p)
        except Exception:
            continue
        out[str(fm.get("id") or p.stem)] = canonical_hash(
            {"frontmatter": fm, "body": (body or "").strip()})
    return out


def _ensure_local_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if not (path / ".git").is_dir():
        _git(["init", "-q"], cwd=path)


def _commit_push(work: Path, branch: str | None, message: str, remote: str | None) -> bool:
    """有变化则提交；remote 非空则推送。返回是否产生提交。"""
    if _git(["status", "--porcelain"], cwd=work) == "":
        return False
    _git([*_identity(), "add", "-A"], cwd=work)
    _git([*_identity(), "commit", "-qm", message], cwd=work)
    if remote:
        target = branch or _git(["branch", "--show-current"], cwd=work) or "main"
        _git(["push", "-q", remote, f"HEAD:{target}"], cwd=work)
    return True


class GitDriver:
    carrier = "*"
    platform = "git"
    supports_pull = True
    batch_carriers = ("kb_entry",)  # push_many/pull_many 仅覆盖 kb_entry

    # ---- 分派 ----
    def local_hashes(self, root, repository: dict, carrier: str) -> dict[str, str]:
        if carrier == "kb_entry":
            return kb_entry_local.local_hashes(root)
        if carrier == "ledger_state":
            return ledger_local.local_hashes(root)
        raise ValueError(f"git 驱动不支持载体: {carrier}")

    def fetch_local(self, root, repository: dict, carrier: str, key: str):
        if carrier == "kb_entry":
            return kb_entry_local.fetch_local(root, key)
        if carrier == "ledger_state":
            return ledger_local.fetch_local(root)
        raise ValueError(f"本地侧不支持取回载体 {carrier}")

    def remote_hashes(self, root, repository: dict, carrier: str, client_factory=None) -> dict[str, str]:
        base = _local_git_dir(repository)
        if base is not None:
            _ensure_local_repo(base)
            return self._remote_from(base, carrier)
        with tempfile.TemporaryDirectory(prefix="baichuan-git-ro-") as tmp:
            work = Path(tmp) / "repo"
            _git(["clone", "--depth", "1", repository["url"], str(work)], cwd=Path(tmp))
            return self._remote_from(work, carrier)

    def _remote_from(self, base: Path, carrier: str) -> dict[str, str]:
        if carrier == "kb_entry":
            return _entry_hashes(base)
        if carrier == "ledger_state":
            import hashlib

            ledger = base / STATE_DIR / ledger_local.KEY
            if not ledger.is_file():
                return {}
            return {ledger_local.KEY: hashlib.sha256(ledger.read_bytes()).hexdigest()}
        raise ValueError(f"git 驱动不支持载体: {carrier}")

    def fetch(self, root, repository: dict, carrier: str, key: str, client_factory=None):
        base = _local_git_dir(repository)
        if carrier == "kb_entry":
            if base is not None:
                return self._fetch_entry(base, key)
            with tempfile.TemporaryDirectory(prefix="baichuan-git-ro-") as tmp:
                work = Path(tmp) / "repo"
                _git(["clone", "--depth", "1", repository["url"], str(work)], cwd=Path(tmp))
                return self._fetch_entry(work, key)
        if carrier == "ledger_state":
            base2 = base
            if base2 is None:
                with tempfile.TemporaryDirectory(prefix="baichuan-git-ro-") as tmp:
                    work = Path(tmp) / "repo"
                    _git(["clone", "--depth", "1", repository["url"], str(work)], cwd=Path(tmp))
                    return self._fetch_ledger(work)
            return self._fetch_ledger(base2)
        raise ValueError(f"git 驱动不支持载体: {carrier}")

    def _fetch_entry(self, base: Path, key: str):
        for p in sorted((base / KNOWLEDGE_DIR).rglob("*.md")) if (base / KNOWLEDGE_DIR).is_dir() else []:
            fm, body = read_entry(p)
            if str(fm.get("id") or p.stem) == key:
                return {"frontmatter": fm, "body": (body or "").strip()}
        raise KeyError(key)

    @staticmethod
    def _fetch_ledger(base: Path):
        ledger = base / STATE_DIR / ledger_local.KEY
        if not ledger.is_file():
            raise KeyError(ledger_local.KEY)
        return {"content": ledger.read_text(encoding="utf-8")}

    def pull(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool) -> str:
        if carrier == "kb_entry":
            return kb_entry_local.pull(root, key, canonical, dry_run=dry_run)
        if carrier == "ledger_state":
            return ledger_local.pull(root, canonical, dry_run=dry_run)
        raise ValueError(f"git 驱动不支持载体: {carrier}")

    def push(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool, client_factory=None) -> str:
        if carrier == "kb_entry":
            return self._push_entry(root, repository, key, canonical, dry_run)
        if carrier == "ledger_state":
            return self._push_ledger(repository, canonical, dry_run)
        raise ValueError(f"git 驱动不支持载体: {carrier}")

    def _write_one(self, base: Path, root, key: str, canonical: dict,
                   dry_run: bool) -> str:
        """在已就绪的工作副本上写一个条目；返回 created/updated/skipped。"""
        fm = dict(canonical.get("frontmatter") or {})
        fm["id"] = key
        body = str(canonical.get("body") or "").strip()
        dest, existed = self._dest_for(base, root, key, fm)
        if existed:
            cur_fm, cur_body = read_entry(dest)
            if canonical_hash({"frontmatter": cur_fm, "body": (cur_body or "").strip()}) \
                    == canonical_hash(canonical):
                return "skipped"
        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            write_entry(dest, fm, body)
        return "updated" if existed else "created"

    def _push_entry(self, root, repository: dict, key: str, canonical: dict,
                    dry_run: bool) -> str:
        base = _local_git_dir(repository)
        if base is not None:
            _ensure_local_repo(base)
            action = self._write_one(base, root, key, canonical, dry_run)
            if not dry_run and action in ("created", "updated"):
                _commit_push(base, None, f"baichuan sync: {key}", remote=None)
            return action
        # http(s)：浅克隆 → 写 → 提交 → 推送
        with tempfile.TemporaryDirectory(prefix="baichuan-git-rw-") as tmp:
            work = Path(tmp) / "repo"
            _git(["clone", "--depth", "1", repository["url"], str(work)], cwd=Path(tmp))
            branch = str(repository.get("branch") or "").strip() or None
            if branch:
                _git(["checkout", "-q", "-B", branch,
                      f"origin/{branch}"], cwd=work) if _git(
                    ["ls-remote", "--heads", "origin", branch], cwd=work) else _git(
                    ["checkout", "-q", "-B", branch], cwd=work)
            action = self._write_one(work, root, key, canonical, dry_run)
            if not dry_run and action in ("created", "updated"):
                _commit_push(work, branch, f"baichuan sync: {key}", remote="origin")
            return action

    def push_many(self, root, repository: dict, carrier: str,
                  items: dict[str, dict], dry_run: bool,
                  client_factory=None) -> tuple[dict[str, str], dict[str, str]]:
        """批量推送 kb_entry：一次克隆、一次提交/推送。返回 (outcomes, errors)。

        单项失败不中断批量（该键记入 errors，base 由引擎剔除后下次重判）。
        """
        if carrier != "kb_entry":
            raise ValueError(f"git 批量推送仅支持 kb_entry，当前 {carrier}")
        outcomes: dict[str, str] = {}
        errors: dict[str, str] = {}

        def apply(work: Path) -> None:
            for key, canonical in sorted(items.items()):
                try:
                    outcomes[key] = self._write_one(work, root, key, canonical, dry_run)
                except Exception as e:  # 单项失败不阻断其余条目
                    errors[key] = f"{type(e).__name__}: {e}"

        base = _local_git_dir(repository)
        if base is not None:
            _ensure_local_repo(base)
            apply(base)
            if not dry_run and any(o in ("created", "updated") for o in outcomes.values()):
                _commit_push(base, None,
                             f"baichuan sync: {len(outcomes)} kb_entries", remote=None)
            return outcomes, errors
        with tempfile.TemporaryDirectory(prefix="baichuan-git-rw-") as tmp:
            work = Path(tmp) / "repo"
            _git(["clone", "--depth", "1", repository["url"], str(work)], cwd=Path(tmp))
            branch = str(repository.get("branch") or "").strip() or None
            if branch:
                _git(["checkout", "-q", "-B", branch,
                      f"origin/{branch}"], cwd=work) if _git(
                    ["ls-remote", "--heads", "origin", branch], cwd=work) else _git(
                    ["checkout", "-q", "-B", branch], cwd=work)
            apply(work)
            if not dry_run and any(o in ("created", "updated") for o in outcomes.values()):
                _commit_push(work, branch,
                             f"baichuan sync: {len(outcomes)} kb_entries", remote="origin")
            return outcomes, errors

    def pull_many(self, root, repository: dict, carrier: str, keys: list[str],
                  dry_run: bool, client_factory=None) -> tuple[dict[str, str], dict[str, str]]:
        """批量拉取 kb_entry：一次克隆取回全部键。返回 (outcomes, errors)。"""
        if carrier != "kb_entry":
            raise ValueError(f"git 批量拉取仅支持 kb_entry，当前 {carrier}")
        outcomes: dict[str, str] = {}
        errors: dict[str, str] = {}

        def apply(src: Path) -> None:
            for key in sorted(keys):
                try:
                    canonical = self._fetch_entry(src, key)
                    outcomes[key] = kb_entry_local.pull(
                        root, key, canonical, dry_run=dry_run)
                except Exception as e:
                    errors[key] = f"{type(e).__name__}: {e}"

        base = _local_git_dir(repository)
        if base is not None:
            apply(base)
            return outcomes, errors
        with tempfile.TemporaryDirectory(prefix="baichuan-git-ro-") as tmp:
            work = Path(tmp) / "repo"
            _git(["clone", "--depth", "1", repository["url"], str(work)], cwd=Path(tmp))
            apply(work)
            return outcomes, errors

    @staticmethod
    def _dest_for(base: Path, root, key: str, fm: dict) -> tuple[Path, bool]:
        knowledge = base / KNOWLEDGE_DIR
        if knowledge.is_dir():
            for p in sorted(knowledge.rglob("*.md")):
                try:
                    efm, _body = read_entry(p)
                except Exception:
                    continue
                if str(efm.get("id") or p.stem) == key:
                    return p, True
        cfg = load_config(root)
        domain = str(fm.get("domain") or "")
        decl = domains(cfg).get(domain)
        if decl is None:
            raise ValueError(f"条目 {key} 的 domain {domain!r} 未声明")
        title = str(fm.get("title") or key)
        return base / decl["path"] / f"{key}_{title[:12]}.md", False

    def _push_ledger(self, repository: dict, canonical: dict, dry_run: bool) -> str:
        base = _local_git_dir(repository)
        content = str(canonical.get("content") or "")
        if base is None:
            raise ValueError("ledger_state 经 git 推送目前仅支持本地路径/裸路径仓库")
        _ensure_local_repo(base)
        target = base / STATE_DIR / ledger_local.KEY
        existed = target.is_file()
        if existed and target.read_text(encoding="utf-8") == content:
            return "skipped"
        if not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            _commit_push(base, None, "baichuan sync: ledger_state", remote=None)
        return "updated" if existed else "created"
