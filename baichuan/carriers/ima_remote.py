"""ima 平台驱动：outbox 投递式 kb_entry 导出（push-only，无增量语义）。

ima 无稳定批量写入 API：每次推送重新生成该条目的脱敏副本，manifest 与
RUNBOOK 随每次 push 重写（文件小，幂等）。remote 无回填能力，supports_pull=False。
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import config as cfgmod
from ..entries import iter_entries, read_entry, rel
from ..paths import Layout
from ..security import redact_sensitive
from . import kb_entry_local, ledger_local
from ..exporters.ima import RUNBOOK


def _outbox(root, repository: dict) -> Path:
    value = str(repository.get("outbox") or repository.get("url") or "").strip()
    lay = Layout(root)
    if value.startswith("file://"):
        from urllib.parse import unquote, urlsplit

        return Path(unquote(urlsplit(value).path))
    if "://" in value:
        raise ValueError("ima 仓库的 url 只支持本地路径或 file:// 路径")
    if not value:
        value = str((cfgmod.load_config(root).get("export", {}) or {}).get("ima_outbox")
                    or "connectors/ima/outbox/")
    outbox = Path(value)
    return outbox if outbox.is_absolute() else lay.runtime / outbox


class ImaDriver:
    carrier = "*"
    platform = "ima"
    supports_pull = False  # 投递式产物，无远端可读
    enumerable_remote = False  # outbox 是产物目录：无远端枚举，按 base 单向判定

    def local_hashes(self, root, repository: dict, carrier: str) -> dict[str, str]:
        if carrier != "kb_entry":
            raise ValueError(f"ima 驱动不支持载体: {carrier}")
        return kb_entry_local.local_hashes(root)

    def fetch_local(self, root, repository: dict, carrier: str, key: str):
        if carrier == "kb_entry":
            return kb_entry_local.fetch_local(root, key)
        if carrier == "ledger_state":
            return ledger_local.fetch_local(root)
        raise ValueError(f"本地侧不支持取回载体 {carrier}")

    def remote_hashes(self, root, repository: dict, carrier: str,
                      client_factory=None) -> dict[str, str]:
        if carrier != "kb_entry":
            raise ValueError(f"ima 驱动不支持载体: {carrier}")
        return {}  # 产物每次重生成：全部按计划推送

    def fetch(self, root, repository: dict, carrier: str, key: str, client_factory=None):
        raise NotImplementedError("ima 投递式驱动不支持 pull")

    def pull(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool) -> str:
        raise NotImplementedError("ima 投递式驱动不支持 pull")

    def push(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool, client_factory=None) -> str:
        if carrier != "kb_entry":
            raise ValueError(f"ima 驱动不支持载体: {carrier}")
        fm = dict(canonical.get("frontmatter") or {})
        fm["id"] = key
        body = str(canonical.get("body") or "").strip()
        cfg = cfgmod.load_config(root)
        domain = str(fm.get("domain") or "")
        decl = (cfgmod.domains(cfg) or {}).get(domain)
        if decl is None:
            raise ValueError(f"条目 {key} 的 domain {domain!r} 未声明")
        rel_out = Path(decl["path"]).relative_to("knowledge")
        target = _outbox(root, repository) / rel_out / f"{key}_{str(fm.get('title') or key)[:12]}.md"
        text = "---\n" + "\n".join(f"{k}: {v}" for k, v in fm.items()) \
            + "\n---\n\n" + redact_sensitive(body)
        existed = target.is_file()
        if existed and target.read_text(encoding="utf-8") == text:
            return "skipped"
        if not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            self._rewrite_manifest(root, repository)
        return "updated" if existed else "created"

    def _rewrite_manifest(self, root, repository: dict) -> None:
        """按本地 knowledge/ 重写 outbox manifest 与 RUNBOOK（幂等）。"""
        outbox = _outbox(root, repository)
        manifest = []
        for p in iter_entries(root, subdirs=("knowledge",)):
            fm, _body = read_entry(p)
            rel_out = Path(rel(root, p)).relative_to("knowledge")
            target = outbox / rel_out
            if not target.is_file():
                continue  # 仅登记已投递条目
            manifest.append({
                "file": rel_out.as_posix(),
                "id": fm.get("id"),
                "title": fm.get("title"),
                "domain": fm.get("domain"),
                "lifecycle": fm.get("lifecycle"),
                "updated": fm.get("updated"),
            })
        outbox.mkdir(parents=True, exist_ok=True)
        (outbox / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (outbox / "RUNBOOK.md").write_text(RUNBOOK, encoding="utf-8")
