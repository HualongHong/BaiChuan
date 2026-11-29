#!/usr/bin/env python3
"""kb-feedback：客户端反馈采集技能（stdio MCP 服务器）。

职责边界：只写 feedback-inbox/ 与 .steward/ledger.jsonl；
无权写 candidates/ 或 knowledge/。所有新知识必须经 feedback 入口。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.fastmcp import FastMCP

import baichuan.config as cfgmod
import baichuan.feedback as fbmod
import baichuan.ledger as ledger
from baichuan.carriers.router_client import FeishuError, default_client
from baichuan.feishu_feedback import push_feedback
from baichuan.paths import find_root
from baichuan.repositories import registry_configured
from baichuan.schema import ISSUE_TYPES, USAGE_EVENTS
from baichuan.security import redact_sensitive

ROOT = find_root()
if not (ROOT / "kb-config.yaml").is_file():
    # 部署防线：找不到工作区时快速失败，而不是把反馈写进任意 cwd
    import os as _os

    raise SystemExit(
        "未找到 kb-config.yaml：请设置 BAICHUAN_ROOT 指向知识库工作区，"
        "或在该工作区内启动服务"
        f"（BAICHUAN_ROOT={_os.environ.get('BAICHUAN_ROOT', '未设置')}，cwd={_os.getcwd()}）")

INSTRUCTIONS = """你是百川知识库（Baichuan）的反馈采集代理。当你发现知识库中的条目存在以下情况时，调用 submit_feedback 工具：
- missing：你反复遇到同一个未被知识库覆盖的问题；
- incorrect：条目内容与你当前任务的实际需求不符；
- outdated：条目引用的文件、函数或配置已不存在；
- conflict：条目之间内容矛盾；
- ambiguity：条目表述含糊、无法执行。
提交时请说明：涉及的条目标识（target_entry，如有）、问题类型（issue_type）、具体场景（scenario，1-3 句）、期望的修正方向（suggested_fix）。
不要直接修改知识库文件（knowledge/、candidates/ 均不可写），不要跳过此工具自行在输出中"记下"问题。
你提交的反馈会即时推送到飞书 feedback 专用文件夹；维护时由治理程序自动甄别，经人类确认后才会进入知识库。"""

mcp = FastMCP("kb-feedback", instructions=INSTRUCTIONS)


@mcp.tool()
def submit_feedback(
    issue_type: str,
    scenario: str,
    target_entry: str = "",
    suggested_fix: str = "",
    raw_context: str = "",
    source_agent: str = "",
) -> str:
    """提交一条结构化反馈到 feedback-inbox/（知识库唯一入口）。

    :param issue_type: missing | incorrect | outdated | conflict | ambiguity
    :param scenario: 触发问题的具体任务上下文（1-3 句）
    :param target_entry: 涉及的条目标识或路径（若可识别）
    :param suggested_fix: 期望的修正方向（可选）
    :param raw_context: 相关对话片段引用（可选，注意脱敏）
    :param source_agent: 客户端标识（可选，默认 kb-feedback）
    """
    if issue_type not in ISSUE_TYPES:
        return f"错误：issue_type 必须是 {sorted(ISSUE_TYPES)} 之一"
    if not scenario.strip():
        return "错误：scenario 不能为空"
    rec = {
        "issue_type": issue_type,
        "scenario": scenario.strip(),
        "target_entry": target_entry.strip(),
        "suggested_fix": suggested_fix.strip(),
        "raw_context": raw_context.strip(),
        "source_agent": source_agent.strip() or "kb-feedback",
    }
    path = fbmod.write_feedback(ROOT, rec)
    fid = rec.get("feedback_id")

    sync_note = "未配置飞书，仅本地暂存"
    cfg = cfgmod.load_config(ROOT)
    if registry_configured():
        try:
            client = default_client()
            push_feedback(ROOT, client, cfg, dry_run=False)
            sync_note = "已推送飞书 feedback 区（项目 wiki 空间 feedback 子树）"
        except Exception as e:  # 推送失败不阻断提交
            fbmod.mark(path, sync_status="failed")
            sync_note = f"推送失败（已标记 failed，可经 kb_export 补推）: {redact_sensitive(str(e))}"
    return f"feedback 已受理：{fid}（{sync_note}）"


@mcp.tool()
def record_usage(entry_id: str, event: str) -> str:
    """记录条目使用遥测（候选排序提示数据源）。

    :param entry_id: 条目 id（kb_<12hex>）
    :param event: recalled（被检索引用）| retained（引用后保留）| overridden（引用后被纠正/覆盖）
    """
    if event not in USAGE_EVENTS:
        return f"错误：event 必须是 {sorted(USAGE_EVENTS)} 之一"
    try:
        ledger.record(ROOT, entry_id, event)
    except ValueError as e:
        return f"错误：{e}"
    return f"已记录 {entry_id} -> {event}"


@mcp.tool()
def feedback_query(channel: str = "", assigned_to: str = "", issue_type: str = "", limit: int = 20) -> str:
    """查询 feedback-inbox 记录（只读）：多用户协同的认领/渠道视图。

    只回显元数据（不回显 raw_context 全文）；过滤条件均为可选前缀/精确匹配。

    :param channel: 按来源渠道过滤（local | feishu-doc | router_queue）
    :param assigned_to: 按认领人过滤（router 消息透传字段）
    :param issue_type: 按问题类型过滤（missing 等五种）
    :param limit: 返回条数上限（默认 20）
    """
    import json as _json

    rows = []
    for _path, rec in fbmod.iter_feedback(ROOT):
        if channel and rec.get("channel", "local") != channel:
            continue
        if assigned_to and str(rec.get("assigned_to") or "") != assigned_to:
            continue
        if issue_type and rec.get("issue_type") != issue_type:
            continue
        rows.append({
            "feedback_id": rec.get("feedback_id", ""),
            "issue_type": rec.get("issue_type", ""),
            "channel": rec.get("channel", "local"),
            "assigned_to": rec.get("assigned_to", ""),
            "claimed_by": rec.get("claimed_by", ""),
            "source_agent": rec.get("source_agent", ""),
            "submitted_at": rec.get("submitted_at", ""),
            "scenario": str(rec.get("scenario", ""))[:80],
        })
        if len(rows) >= max(1, min(int(limit), 200)):
            break
    return _json.dumps({"count": len(rows), "items": rows}, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    mcp.run()
