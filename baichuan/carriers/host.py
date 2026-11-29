"""host 平台驱动：真实主机/挂载目录为 Hub 的目录交换（全载体通配）。

远端布局镜像本工作区子集：
    <hub>/knowledge/<domain>/*.md      kb_entry
    <hub>/.baichuan-state/ledger.jsonl  ledger_state

防越界：所有读写解析后必须仍位于 hub 目录内（拒绝符号链接逃逸）。
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote, urlsplit

from ..config import domains, load_config
from ..entries import read_entry, write_entry
from ..paths import Layout
from . import kb_entry_local, ledger_local
from .base import canonical_hash

SUPPORTED = ("kb_entry", "ledger_state")


def _hub_dir(repository: dict) -> Path:
    value = str(repository.get("url") or repository.get("vault") or "").strip()
    if value.startswith("file://"):
        value = unquote(urlsplit(value).path)
    if "://" in value:
        raise ValueError("host 仓库的 url 只支持本地路径或 file:// 路径")
    if not value:
        raise ValueError("host 仓库缺少 url")
    return Path(value).expanduser().resolve()


def _guard(hub: Path, path: Path) -> Path:
    resolved = path.resolve()
    if hub not in (resolved, *resolved.parents):
        raise ValueError(f"host 路径越界: {resolved}")
    return resolved


class HostDriver:
    carrier = "*"
    platform = "host"

    # ---- 分派 ----
    def local_hashes(self, root, repository: dict, carrier: str) -> dict[str, str]:
        if carrier == "kb_entry":
            return kb_entry_local.local_hashes(root)
        if carrier == "ledger_state":
            return ledger_local.local_hashes(root)
        raise ValueError(f"host 驱动不支持载体: {carrier}")

    def fetch_local(self, root, repository: dict, carrier: str, key: str):
        if carrier == "kb_entry":
            return kb_entry_local.fetch_local(root, key)
        if carrier == "ledger_state":
            return ledger_local.fetch_local(root)
        raise ValueError(f"本地侧不支持取回载体 {carrier}")

    def remote_hashes(self, root, repository: dict, carrier: str, client_factory=None) -> dict[str, str]:
        hub = _hub_dir(repository)
        if carrier == "kb_entry":
            return self._entry_hashes(hub)
        if carrier == "ledger_state":
            ledger = _guard(hub, hub / ".baichuan-state" / "ledger.jsonl")
            if not ledger.is_file():
                return {}
            import hashlib

            return {ledger_local.KEY: hashlib.sha256(ledger.read_bytes()).hexdigest()}
        raise ValueError(f"host 驱动不支持载体: {carrier}")

    def fetch(self, root, repository: dict, carrier: str, key: str, client_factory=None):
        hub = _hub_dir(repository)
        if carrier == "kb_entry":
            for p in sorted((hub / "knowledge").rglob("*.md")) if (hub / "knowledge").is_dir() else []:
                fm, body = read_entry(p)
                if str(fm.get("id") or p.stem) == key:
                    return {"frontmatter": fm, "body": (body or "").strip()}
            raise KeyError(key)
        if carrier == "ledger_state":
            ledger = _guard(hub, hub / ".baichuan-state" / "ledger.jsonl")
            if not ledger.is_file():
                raise KeyError(key)
            return {"content": ledger.read_text(encoding="utf-8")}
        raise ValueError(f"host 驱动不支持载体: {carrier}")

    def push(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool, client_factory=None) -> str:
        hub = _hub_dir(repository)
        if carrier == "kb_entry":
            return self._push_entry(root, hub, key, canonical, dry_run)
        if carrier == "ledger_state":
            target = _guard(hub, hub / ".baichuan-state" / "ledger.jsonl")
            content = str(canonical.get("content") or "")
            existed = target.is_file()
            if existed and target.read_text(encoding="utf-8") == content:
                return "skipped"
            if not dry_run:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            return "updated" if existed else "created"
        raise ValueError(f"host 驱动不支持载体: {carrier}")

    def pull(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool) -> str:
        if carrier == "kb_entry":
            return kb_entry_local.pull(root, key, canonical, dry_run=dry_run)
        if carrier == "ledger_state":
            return ledger_local.pull(root, canonical, dry_run=dry_run)
        raise ValueError(f"host 驱动不支持载体: {carrier}")

    # ---- kb_entry 远端操作 ----
    @staticmethod
    def _entry_hashes(hub: Path) -> dict[str, str]:
        out: dict[str, str] = {}
        base = hub / "knowledge"
        if not base.is_dir():
            return out
        for p in sorted(base.rglob("*.md")):
            try:
                fm, body = read_entry(p)
            except Exception:
                continue
            out[str(fm.get("id") or p.stem)] = canonical_hash(
                {"frontmatter": fm, "body": (body or "").strip()})
        return out

    def _push_entry(self, root, hub: Path, key: str, canonical: dict,
                    dry_run: bool) -> str:
        fm = dict(canonical.get("frontmatter") or {})
        fm["id"] = key
        dest: Path | None = None
        base = hub / "knowledge"
        if base.is_dir():
            for p in sorted(base.rglob("*.md")):
                try:
                    efm, _body = read_entry(p)
                except Exception:
                    continue
                if str(efm.get("id") or p.stem) == key:
                    dest = p
                    break
        if dest is None:
            cfg = load_config(root)
            domain = str(fm.get("domain") or "")
            decl = domains(cfg).get(domain)
            if decl is None:
                raise ValueError(f"条目 {key} 的 domain {domain!r} 未声明")
            title = str(fm.get("title") or key)
            dest = _guard(hub, hub / decl["path"] / f"{key}_{title[:12]}.md")
        existed = dest.is_file()
        if existed:
            cur_fm, cur_body = read_entry(dest)
            if canonical_hash({"frontmatter": cur_fm, "body": (cur_body or "").strip()}) \
                    == canonical_hash(canonical):
                return "skipped"
        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            write_entry(dest, fm, str(canonical.get("body") or "").strip())
        return "updated" if existed else "created"


def register() -> HostDriver:
    return HostDriver()
