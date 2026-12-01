"""正式飞书知识库导出：knowledge/<domain>/ → 飞书 wiki 空间。

- 每个 domain 一个父节点（标题 【domain】）；
- 每条目一个子节点（docx），内容为脱敏后的 Markdown 文本；
- 变化判定优先 canonical hash（state 记录），旧 state 回退 updated/lifecycle 字段；
- lifecycle 变 stale/archived 时标题加【已下线】前缀（恢复 active 时自动摘除）。
- 同步映射（含内容 hash）存 .steward/sync-state.json 的 "kb" 键。
"""
from __future__ import annotations

from pathlib import Path

from ..carriers.base import canonical_hash
from ..carriers.router_client import FeishuError, RouterClient
from ..entries import iter_entries, read_entry, rel
from ..feishu_feedback import _load_state, _save_state
from ..paths import Layout
from ..security import redact_sensitive

OFFLINE_PREFIX = "【已下线】"


def _entry_lines(fm: dict, body: str) -> list[str]:
    head = [f"{k}: {v}" for k, v in fm.items()]
    text = "\n".join(["---", *head, "---", "", body])
    return redact_sensitive(text).splitlines()


def push_one(client: RouterClient, sid: str, kb: dict, dom_nodes: dict,
             fm: dict, body: str, dry_run: bool) -> str:
    """推送单条条目（created/updated/offline/skipped）；hash 记入 kb 状态。

    驱动与批量导出共用此实现，保证单一业务路径。
    sid 必须经 client 校验与 router 路由空间一致（防陈旧配置写错空间）。
    """
    sid = client.require_space(sid)
    eid = fm.get("id", "")
    rec = kb.get(eid)
    canonical = canonical_hash({"frontmatter": fm, "body": (body or "").strip()})
    offline = fm.get("lifecycle") in {"stale", "archived"}
    raw_title = str(fm.get("title", ""))
    title = f"{OFFLINE_PREFIX}{raw_title}" if offline else raw_title
    title = redact_sensitive(title)

    if rec is None:
        if not dry_run:
            domain = str(fm.get("domain", ""))
            if domain not in dom_nodes:
                node = client.wiki_create_node(f"【{domain}】")
                dom_nodes[domain] = node["node_token"]
            parent = dom_nodes[domain]
            node = client.wiki_create_node(title, parent_node_token=parent)
            document_id = node["obj_token"]
            client.docx_replace_text(document_id, _entry_lines(fm, body))
            kb[eid] = {"node_token": node["node_token"], "document_id": document_id,
                       "updated": fm.get("updated", ""), "lifecycle": fm.get("lifecycle", ""),
                       "hash": canonical}
        return "created"

    if "hash" in rec:
        changed = rec.get("hash") != canonical
    else:  # 旧 state 兼容：无 hash 时按 updated/lifecycle 判定
        changed = (rec.get("updated") != fm.get("updated")
                   or rec.get("lifecycle") != fm.get("lifecycle"))
    if not changed:
        return "skipped"
    if not dry_run:
        client.wiki_update_node_title(rec["node_token"], title)
        client.docx_replace_text(rec["document_id"], _entry_lines(fm, body))
        rec.update({"updated": fm.get("updated", ""), "lifecycle": fm.get("lifecycle", ""),
                    "hash": canonical})
    return "offline" if offline else "updated"


def export_kb(root: str | Path, client: RouterClient, cfg: dict,
              dry_run: bool = True, state_key: str = "kb",
              unowned_default: bool = True) -> dict:
    """导出 knowledge/ → 飞书 wiki。

    unowned_default：无归属条目是否落入本仓库。多仓库同步时由调用方按
    「是否默认目标仓库」传入（反馈 ⑤）；standalone/默认导出传 True。
    """
    lay = Layout(root)
    # 空间权威来源：router 路由（仓库声明或 resolve_route）；cfg 里的
    # knowledge_space_id 仅作陈旧配置的交叉校验（require_space 内比对）。
    sid = client.space_id
    if not sid:
        raise FeishuError("飞书空间未解析：仓库未声明 space_id 且路由未返回 space_id")
    state = _load_state(lay)
    kb: dict = state.setdefault(state_key, {})
    dom_nodes: dict = state.setdefault(f"{state_key}_domains", {})

    plan = {"created": [], "updated": [], "skipped": [], "offline": [],
            "skipped_by_ownership": [], "dry_run": dry_run}
    repo = client.repository
    for p in iter_entries(root, subdirs=("knowledge",)):
        fm, body = read_entry(p)
        # 反馈 ⑤：默认导出同样按归属表过滤（client 即默认目标，无归属条目
        # 落到此处）；被过滤条目计数报告，不允许静默。
        from ..ownership import repo_owns_entry

        if not repo_owns_entry(repo, fm, cfg, unowned_default=unowned_default):
            plan["skipped_by_ownership"].append(fm.get("id", ""))
            continue
        action = push_one(client, sid, kb, dom_nodes, fm, body, dry_run)
        plan["created" if action == "created"
             else "offline" if action == "offline"
             else "updated" if action == "updated"
             else "skipped"].append(fm.get("id", ""))
    if not dry_run:
        _save_state(lay, state)
    return plan
