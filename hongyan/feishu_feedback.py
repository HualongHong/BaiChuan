"""feedback 枢纽：本地 feedback-inbox/ ↔ 飞书 feedback 专用文件夹（节奏不对称）。

推（即时）：submit_feedback 写入后即推送；或 kb_export(direction=push) 批量补推
          （sync_status in {local, failed} 者）。
拉（仅维护时）：steward_run(scope=triage) 甄别前自动拉取；或 kb_export(direction=pull)。
防循环：sync-state.json 记录 pushed(feedback_id→node) 与 pulled(node→feedback_id)；
        拉回的记录 sync_status=pulled，推送时自动跳过。
边界：feedback 不写入 ima，不入 git 远端。
"""
from __future__ import annotations

import json
from pathlib import Path

from . import feedback as fbmod
from .feishu import FeishuClient, FeishuError
from .paths import Layout
from .schema import new_id
from .security import redact_sensitive

STATE_VERSION = 1


def _load_state(lay: Layout) -> dict:
    if lay.sync_state.is_file():
        try:
            return json.loads(lay.sync_state.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"version": STATE_VERSION, "feedback": {"pushed": {}, "pulled": {}, "index_doc": None}, "kb": {}}


def _save_state(lay: Layout, state: dict) -> None:
    lay.steward.mkdir(parents=True, exist_ok=True)
    lay.sync_state.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def feedback_space(cfg: dict) -> str:
    return (cfg.get("feishu") or {}).get("feedback_space_id", "")


def _require_space(cfg: dict) -> str:
    sid = feedback_space(cfg)
    if not sid:
        raise FeishuError("未配置 feishu.feedback_space_id（kb-config.yaml），feedback 推送/拉取已跳过")
    return sid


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
    rules = [
        ("missing", ["缺少", "没有", "未覆盖", "找不到", "缺失"]),
        ("incorrect", ["错误", "不对", "有误", "不准"]),
        ("outdated", ["过时", "失效", "不存在", "已删除", "过期"]),
        ("conflict", ["矛盾", "冲突", "不一致"]),
    ]
    for issue, words in rules:
        if any(w in text for w in words):
            return issue
    return "ambiguity"


def push_feedback(root: str | Path, client: FeishuClient, cfg: dict,
                  dry_run: bool = False) -> dict:
    lay = Layout(root)
    sid = _require_space(cfg)
    state = _load_state(lay)
    pushed_map = state["feedback"].setdefault("pushed", {})

    todo = []
    for path, rec in fbmod.iter_feedback(root):
        if rec.get("sync_status") in {"local", "failed"} or rec["feedback_id"] in pushed_map:
            if rec["feedback_id"] not in pushed_map:
                todo.append((path, rec))
    summary = {"space_id": sid, "would_push": [r["feedback_id"] for _, r in todo], "pushed": [], "failed": []}
    if dry_run:
        return summary

    index_doc = state["feedback"].get("index_doc")
    for path, rec in todo:
        title = redact_sensitive(f"{rec['feedback_id']} {(rec.get('scenario') or '')[:40]}".strip())
        try:
            node = client.wiki_create_node(sid, title)
            node_token = node.get("node", {}).get("node_token") or node.get("node_token")
            document_id = node.get("node", {}).get("obj_token") or node.get("obj_token")
            client.docx_append_text(document_id, _doc_lines(rec))
            pushed_map[rec["feedback_id"]] = {"node_token": node_token, "document_id": document_id}
            fbmod.mark(path, sync_status="pushed")
            summary["pushed"].append(rec["feedback_id"])
            if not index_doc:
                idx = client.wiki_create_node(sid, "反馈索引 (HongYan)")
                index_doc = {
                    "node_token": idx.get("node", {}).get("node_token") or idx.get("node_token"),
                    "document_id": idx.get("node", {}).get("obj_token") or idx.get("obj_token"),
                }
                state["feedback"]["index_doc"] = index_doc
            index_line = (f"{rec['feedback_id']} [{rec['issue_type']}] "
                          f"{(rec.get('scenario') or '')[:60]}")
            client.docx_append_text(index_doc["document_id"], [redact_sensitive(index_line)])
        except FeishuError as e:
            fbmod.mark(path, sync_status="failed")
            summary["failed"].append({"feedback_id": rec["feedback_id"], "error": str(e)})
    _save_state(lay, state)
    return summary


def pull_feedback(root: str | Path, client: FeishuClient, cfg: dict,
                  dry_run: bool = False) -> dict:
    lay = Layout(root)
    sid = _require_space(cfg)
    state = _load_state(lay)
    fb_state = state["feedback"]
    pulled_map: dict = fb_state.setdefault("pulled", {})
    pushed_nodes = {v.get("node_token") for v in fb_state.get("pushed", {}).values()}

    nodes = [n for n in client.wiki_tree(sid)
             if n.get("obj_type") == "docx"
             and n.get("node_token") not in pulled_map
             and n.get("node_token") not in pushed_nodes
             and n.get("node_token") != (fb_state.get("index_doc") or {}).get("node_token")]

    summary = {"space_id": sid, "would_pull": len(nodes), "pulled": []}
    if dry_run:
        return summary

    for node in nodes:
        raw = client.docx_raw_content(node["obj_token"])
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
