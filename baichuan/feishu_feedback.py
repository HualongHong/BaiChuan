"""feedback 枢纽：本地 feedback-inbox/ ↔ 项目 wiki 空间的 feedback 子树。

推（即时）：submit_feedback 写入后即推送；或 kb_export(direction=push) 批量补推
          （sync_status in {local, failed} 者）。
拉（仅维护时）：steward_run(scope=triage) 甄别前自动拉取；或 kb_export(direction=pull)。
存储位置（SPEC v2.2 §4.6）：feedback 文档不再放独立空间，统一挂在项目 wiki 空间
          标题为 FEEDBACK_PARENT_TITLE 的父节点下；拉取只扫描该父节点的直接子节点。
防循环：sync-state.json 记录 pushed(feedback_id→node) 与 pulled(node→feedback_id)；
        拉回的记录 sync_status=pulled，推送时自动跳过。
边界：feedback 不写入 ima，不入 git 远端。
"""
from __future__ import annotations

import json
from pathlib import Path

from . import feedback as fbmod
from .carriers.router_client import FeishuError, RouterClient
from .paths import Layout
from .schema import new_id
from .security import redact_sensitive
from .state_file import write_json_atomic

STATE_VERSION = 1

FEEDBACK_PARENT_TITLE = "feedback（百川）"
INDEX_TITLE = "反馈索引 (Baichuan)"


def _load_state(lay: Layout) -> dict:
    if lay.sync_state.is_file():
        try:
            return json.loads(lay.sync_state.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"version": STATE_VERSION, "feedback": {"pushed": {}, "pulled": {}, "index_doc": None}, "kb": {}}


def _save_state(lay: Layout, state: dict) -> None:
    write_json_atomic(lay.sync_state, state)


def _doc_lines(rec: dict) -> list[str]:
    lines = [
        f"feedback_id: {rec['feedback_id']}",
        f"issue_type: {rec['issue_type']}",
        f"source_agent: {rec['source_agent']}",
        f"submitted_at: {rec['submitted_at']}",
        f"target_entry: {rec.get('target_entry', '')}",
        "",
        "【场景】",
        rec.get("scenario", ""),
        "",
        "【期望修正方向】",
        rec.get("suggested_fix", "") or "（未提供）",
        "",
        "【原始上下文（已脱敏）】",
        rec.get("raw_context", "") or "（未提供）",
    ]
    return [redact_sensitive(line) for line in lines]


def _classify_external(text: str) -> str:
    """feedback 五分类本体驱动（baichuan/ontology.py），此处保留薄包装。"""
    from .ontology import classify_feedback

    return classify_feedback(text)


def _space_bucket(fb_state: dict, sid: str) -> dict:
    """按推送目标空间分桶的状态槽（新-D：旧扁平缓存会把通道钉死在
    第一次推送的空间，跨空间必须重新解析）。"""
    return fb_state.setdefault("spaces", {}).setdefault(sid, {})


def _feedback_parent(client: RouterClient, state: dict, create: bool) -> str:
    """feedback 父节点 token：按本次调用的目标空间解析。

    缓存的 parent_node 只作「同空间」加速缓存——桶键即 space_id，
    换空间即未命中，回到根级按标题查找（必要时创建）。
    """
    sid = str(getattr(client, "space_id", "") or "").strip()
    bucket = _space_bucket(state["feedback"], sid) if sid else {}
    cached = str(bucket.get("parent_node") or "").strip()
    if cached:
        return cached
    parent = ""
    for node in client.wiki_list_nodes(""):
        if node.get("title") == FEEDBACK_PARENT_TITLE and node.get("obj_type") == "docx":
            parent = node.get("node_token", "")
            break
    if not parent and create:
        node = client.wiki_create_node(FEEDBACK_PARENT_TITLE)
        parent = node.get("node_token", "")
    if parent and sid:
        bucket["parent_node"] = parent
    return parent


def push_feedback(root: str | Path, client: RouterClient, cfg: dict,
                  dry_run: bool = False) -> dict:
    lay = Layout(root)
    state = _load_state(lay)
    fb_state = state["feedback"]
    summary = {"space_id": client.space_id, "pushed": [], "failed": [], "warnings": []}
    # 新-D：旧版扁平 parent_node 缓存不再被信任（曾把推送钉死在别的项目空间）。
    # 注意须在 _space_bucket（setdefault "spaces"）之前判断。
    if fb_state.get("parent_node") and "spaces" not in fb_state:
        summary["warnings"].append(
            "检测到旧版扁平 parent_node 缓存：已按当前空间重新解析推送目标")

    sid = str(getattr(client, "space_id", "") or "").strip()
    bucket = _space_bucket(fb_state, sid)
    pushed_map = bucket.setdefault("pushed", {})

    todo = []
    for path, rec in fbmod.iter_feedback(root):
        if rec.get("sync_status") in {"local", "failed"} or rec["feedback_id"] in pushed_map:
            if rec["feedback_id"] not in pushed_map:
                todo.append((path, rec))
    summary["would_push"] = [r["feedback_id"] for _, r in todo]
    if dry_run:
        return summary

    parent = _feedback_parent(client, state, create=True)
    if not parent:
        raise FeishuError("feedback 父节点创建失败（router 未返回 node_token）")

    index_doc = bucket.get("index_doc")
    for path, rec in todo:
        title = redact_sensitive(f"{rec['feedback_id']} {(rec.get('scenario') or '')[:40]}".strip())
        try:
            node = client.wiki_create_node(title, parent_node_token=parent)
            node_token = node.get("node_token", "")
            document_id = node.get("obj_token", "")
            client.docx_append_text(document_id, _doc_lines(rec))
            pushed_map[rec["feedback_id"]] = {"node_token": node_token, "document_id": document_id}
            fbmod.mark(path, sync_status="pushed")
            summary["pushed"].append(rec["feedback_id"])
            if not index_doc:
                idx = client.wiki_create_node(INDEX_TITLE, parent_node_token=parent)
                index_doc = {"node_token": idx.get("node_token", ""),
                             "document_id": idx.get("obj_token", "")}
                bucket["index_doc"] = index_doc
            index_line = (f"{rec['feedback_id']} [{rec['issue_type']}] "
                          f"{(rec.get('scenario') or '')[:60]}")
            client.docx_append_text(index_doc["document_id"], [redact_sensitive(index_line)])
        except FeishuError as e:
            fbmod.mark(path, sync_status="failed")
            summary["failed"].append({"feedback_id": rec["feedback_id"], "error": str(e)})
    _save_state(lay, state)
    return summary


def pull_feedback(root: str | Path, client: RouterClient, cfg: dict,
                  dry_run: bool = False) -> dict:
    lay = Layout(root)
    state = _load_state(lay)
    fb_state = state["feedback"]
    sid = str(getattr(client, "space_id", "") or "").strip()
    bucket = _space_bucket(fb_state, sid)
    pulled_map: dict = bucket.setdefault("pulled", {})
    pushed_nodes = {v.get("node_token") for v in bucket.get("pushed", {}).values()}

    parent = _feedback_parent(client, state, create=False)
    if not parent:
        _save_state(lay, state)
        return {"space_id": client.space_id, "would_pull": 0, "pulled": [],
                "skipped": "feedback 父节点不存在（先在项目空间推送一次或手工创建）"}

    nodes = [n for n in client.wiki_list_nodes(parent)
             if n.get("obj_type") == "docx"
             and n.get("node_token") not in pulled_map
             and n.get("node_token") not in pushed_nodes
             and n.get("node_token") != (bucket.get("index_doc") or {}).get("node_token")]

    summary = {"space_id": client.space_id, "would_pull": len(nodes), "pulled": []}
    if dry_run:
        _save_state(lay, state)
        return summary

    for node in nodes:
        raw = client.docx_read(node["obj_token"])
        issue = _classify_external(raw)
        lines = [l.strip() for l in raw.splitlines() if l.strip()]
        scenario = lines[0][:500] if lines else f"飞书外部反馈（{node.get('title', '')}）"
        rec = {
            "feedback_id": new_id("fb"),
            "submitted_at": node.get("obj_create_time") or node.get("obj_edit_time") or "",
            "source_agent": "feishu-external",
            "target_entry": "",
            "issue_type": issue,
            "scenario": scenario,
            "suggested_fix": "\n".join(lines[1:20])[:2000] if len(lines) > 1 else "",
            "raw_context": raw[:2000],
        }
        path = fbmod.write_feedback(root, rec)
        fbmod.mark(path, sync_status="pulled")
        pulled_map[node["node_token"]] = rec["feedback_id"]
        summary["pulled"].append(rec["feedback_id"])
    _save_state(lay, state)
    return summary
