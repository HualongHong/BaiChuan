"""正式飞书知识库导出：knowledge/<domain>/ → 飞书 wiki 空间。

- 每个 domain 一个父节点（标题 【domain】）；
- 每条目一个子节点（docx），内容为脱敏后的 Markdown 文本；
- 按 entry `updated` 增量更新（docx 整文替换）；lifecycle 变 stale/archived 时标题加
  【已下线】前缀（恢复 active 时自动摘除）。
- 同步映射存 .steward/sync-state.json 的 "kb" 键。
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import config as cfgmod
from ..entries import iter_entries, read_entry, rel
from ..feishu import FeishuClient, FeishuError
from ..feishu_feedback import _load_state, _save_state
from ..paths import Layout
from ..security import redact_sensitive

OFFLINE_PREFIX = "【已下线】"


def _node_of(data: dict) -> dict:
    return data.get("node") or data


def _entry_lines(fm: dict, body: str) -> list[str]:
    head = [f"{k}: {v}" for k, v in fm.items()]
    text = "\n".join(["---", *head, "---", "", body])
    return redact_sensitive(text).splitlines()


def export_kb(root: str | Path, client: FeishuClient, cfg: dict,
              dry_run: bool = True, state_key: str = "kb") -> dict:
    lay = Layout(root)
    sid = (cfg.get("feishu") or {}).get("knowledge_space_id", "")
    if not sid:
        raise FeishuError("未配置 feishu.knowledge_space_id（kb-config.yaml），正式库导出已跳过")
    state = _load_state(lay)
    kb: dict = state.setdefault(state_key, {})
    dom_nodes: dict = state.setdefault(f"{state_key}_domains", {})

    entries = []
    for p in iter_entries(root, subdirs=("knowledge",)):
        fm, body = read_entry(p)
        entries.append((p, fm, body))

    plan = {"created": [], "updated": [], "skipped": [], "offline": [], "dry_run": dry_run}

    def ensure_domain_node(domain: str) -> str:
        if domain in dom_nodes:
            return dom_nodes[domain]
        node = _node_of(client.wiki_create_node(sid, f"【{domain}】"))
        dom_nodes[domain] = node["node_token"]
        return node["node_token"]

    for p, fm, body in entries:
        eid = fm.get("id", "")
        rec = kb.get(eid)
        offline = fm.get("lifecycle") in {"stale", "archived"}
        raw_title = str(fm.get("title", ""))
        title = f"{OFFLINE_PREFIX}{raw_title}" if offline else raw_title
        title = redact_sensitive(title)
        if rec is None:
            plan["created"].append(eid)
            if not dry_run:
                parent = ensure_domain_node(fm.get("domain", ""))
                node = _node_of(client.wiki_create_node(sid, title, parent_node_token=parent))
                document_id = node["obj_token"]
                client.docx_replace_text(document_id, _entry_lines(fm, body))
                kb[eid] = {"node_token": node["node_token"], "document_id": document_id,
                           "updated": fm.get("updated", ""), "lifecycle": fm.get("lifecycle", "")}
        else:
            changed = rec.get("updated") != fm.get("updated") or rec.get("lifecycle") != fm.get("lifecycle")
            if not changed:
                plan["skipped"].append(eid)
                continue
            (plan["offline"] if offline else plan["updated"]).append(eid)
            if not dry_run:
                client.wiki_update_node_title(sid, rec["node_token"], title)
                client.docx_replace_text(rec["document_id"], _entry_lines(fm, body))
                rec.update({"updated": fm.get("updated", ""), "lifecycle": fm.get("lifecycle", "")})
    if not dry_run:
        _save_state(lay, state)
    return plan
