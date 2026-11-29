"""obsidian 平台驱动：Vault 专属目录作为 kb_entry 的双向载体。

- 导出格式为脱敏后的完整 Markdown（保留 frontmatter），可无损还原 canonical，
  故 pull 可用；
- 沿用 export_obsidian 的保护语义：未登记同名文件 / 手工修改文件不覆盖，
  以 item_errors 形式上报引擎（v1 不并入三向 conflicts，人工按报告裁决）；
- manifest（.baichuan-manifest.json）记录文本 hash，驱动逐项维护。
"""
from __future__ import annotations

from pathlib import Path

from ..entries import read_entry, rel
from ..security import redact_sensitive
from . import kb_entry_local
from .base import canonical_hash
from ..exporters.obsidian import MANIFEST, _hash, _layout, _load_manifest, _target


class ObsidianDriver:
    carrier = "*"
    platform = "obsidian"
    supports_pull = True

    def _vault(self, repository: dict):
        value = str(repository.get("vault") or repository.get("url") or "").strip()
        if value.startswith("file://"):
            from urllib.parse import unquote, urlsplit

            value = unquote(urlsplit(value).path)
        if "://" in value or not value:
            raise ValueError("obsidian 仓库缺少 vault（本地路径或 file:// 路径）")
        return value, str(repository.get("managed_dir") or "Baichuan")

    def _managed_md(self, managed: Path) -> list[Path]:
        if not managed.is_dir():
            return []
        return sorted(p for p in managed.rglob("*.md")
                      if p.name != MANIFEST and not p.is_symlink())

    def local_hashes(self, root, repository: dict, carrier: str) -> dict[str, str]:
        if carrier != "kb_entry":
            raise ValueError(f"obsidian 驱动不支持载体: {carrier}")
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
            raise ValueError(f"obsidian 驱动不支持载体: {carrier}")
        _vault_path, managed, _rel = _layout(*self._vault(repository))
        out: dict[str, str] = {}
        for p in self._managed_md(managed):
            try:
                fm, body = read_entry(p)
            except Exception:
                continue
            out[str(fm.get("id") or p.stem)] = canonical_hash(
                {"frontmatter": fm, "body": (body or "").strip()})
        return out

    def fetch(self, root, repository: dict, carrier: str, key: str, client_factory=None):
        if carrier != "kb_entry":
            raise ValueError(f"obsidian 驱动不支持载体: {carrier}")
        _vault_path, managed, _rel = _layout(*self._vault(repository))
        for p in self._managed_md(managed):
            fm, body = read_entry(p)
            if str(fm.get("id") or p.stem) == key:
                return {"frontmatter": fm, "body": (body or "").strip()}
        raise KeyError(key)

    def pull(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool) -> str:
        return kb_entry_local.pull(root, key, canonical, dry_run=dry_run)

    def adjust_plan(self, root, repository: dict, carrier: str, plan: dict,
                    local: dict, remote: dict, base: dict) -> dict:
        """Vault 保护语义：manifest 是信任基。

        涉及动作（push/pull）的条目中，文件与 manifest 不符（手工修改）或
        manifest 无记录（非 Baichuan 管理）一律改写为 conflict，报告人工裁决。
        """
        if carrier != "kb_entry":
            return plan
        _vault_path, managed, _rel = _layout(*self._vault(repository))
        previous = _load_manifest(managed / MANIFEST)
        out = dict(plan)
        for key, action in plan.items():
            if action in ("skip", "conflict"):
                continue
            try:
                canonical = self.fetch(root, repository, carrier, key)
                title = str((canonical.get("frontmatter") or {}).get("title") or key)
                domain = str((canonical.get("frontmatter") or {}).get("domain") or "")
            except Exception:
                continue
            from ..config import domains as cfg_domains, load_config

            decl = cfg_domains(load_config(root)).get(domain)
            if decl is None:
                continue
            rel_file = f"{Path(decl['path']).relative_to('knowledge').as_posix()}/{key}_{title[:12]}.md"
            target = _target(managed, rel_file)
            if not target.is_file():
                continue
            if rel_file not in previous:
                out[key] = "conflict"  # 非 Baichuan 管理
            elif _hash(target.read_text(encoding="utf-8")) != previous[rel_file]:
                out[key] = "conflict"  # 手工修改
        return out

    def push(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool, client_factory=None) -> str:
        if carrier != "kb_entry":
            raise ValueError(f"obsidian 驱动不支持载体: {carrier}")
        from ..entries import iter_entries
        from ..config import domains, load_config

        fm = dict(canonical.get("frontmatter") or {})
        fm["id"] = key
        # 由 canonical 还原脱敏导出文本（与 export_obsidian 同一规则）
        body = str(canonical.get("body") or "").strip()
        cfg = load_config(root)
        domain = str(fm.get("domain") or "")
        decl = domains(cfg).get(domain)
        if decl is None:
            raise ValueError(f"条目 {key} 的 domain {domain!r} 未声明")
        rel_path = Path(decl["path"]).relative_to("knowledge").as_posix() if str(
            decl["path"]).startswith("knowledge") else str(decl["path"])
        rel_file = f"{rel_path}/{key}_{str(fm.get('title') or key)[:12]}.md"

        vault_path, managed, _rel = _layout(*self._vault(repository))
        previous = _load_manifest(managed / MANIFEST)
        target = _target(managed, rel_file)
        text = "---\n" + "\n".join(f"{k}: {v}" for k, v in fm.items()) \
            + "\n---\n\n" + redact_sensitive(body)
        new_hash = _hash(text)
        exists = target.is_file()
        old_hash = previous.get(rel_file)
        if exists and old_hash is None:
            raise ValueError(f"同名文件并非 Baichuan 管理: {rel_file}")
        if exists and _hash(target.read_text(encoding="utf-8")) != old_hash:
            raise ValueError(f"文件已被手工修改: {rel_file}")
        if exists and old_hash == new_hash:
            return "skipped"
        if not dry_run:
            managed.mkdir(parents=True, exist_ok=True)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            previous[rel_file] = new_hash
            (managed / MANIFEST).write_text(
                '{"files": ' + __import__("json").dumps(previous, ensure_ascii=False,
                                                          indent=2, sort_keys=True) + "}\n",
                encoding="utf-8")
        return "updated" if exists else "created"
