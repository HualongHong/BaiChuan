"""router 消息队列消费通道：pending 群消息 → feedback-inbox（channel=router_queue）。

语义（对齐 bridge/contract/events 状态机）：
- get_pending_messages 原子认领（pending → processing），竞争消费安全；
- 转 feedback 成功 → update_message_status(done)；
- 转 feedback 失败 → update_message_status(failed)（failed 不自动重试，人工处理）；
- dry_run 只报告不推进状态；
- 失败关闭：router 不可达直接抛错，不降级。

不进载体引擎三向（消息是一次性消费单元），由 kb_import(source="router_queue")
或维护流程显式调用。
"""
from __future__ import annotations

from pathlib import Path

from . import feedback as fbmod
from .security import redact_sensitive

VALID_STATUSES = ("done", "failed")


def _classify(text: str) -> str:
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


def consume_router_queue(root: str | Path, repository: dict, port,
                         limit: int = 10, dry_run: bool = True) -> dict:
    """消费 router 消息队列为本地 feedback。返回处理报告。"""
    project = str(repository.get("project_id") or "")
    if not project:
        raise ValueError("bitable 仓库缺少 project_id")
    route = port.resolve_route(project)
    if not route.get("project_id"):
        raise ValueError(f"router 未解析到项目: {project}")
    if dry_run:
        # 契约为原子认领（pending→processing），没有回退路径：
        # dry_run 不取队列，避免把消息卡在 processing。
        return {"project_id": project, "dry_run": True, "received": 0,
                "converted": [], "failed": [], "skipped_empty": 0,
                "errors": {},
                "note": "队列为原子认领语义，dry_run 不预览内容"}
    messages = port.get_pending_messages(project, limit)
    report = {"project_id": project, "dry_run": dry_run,
              "received": len(messages), "converted": [], "failed": [],
              "skipped_empty": 0, "errors": {}}
    for msg in messages:
        mid = str(msg.get("id") or msg.get("message_id") or "")
        text = str(msg.get("text") or msg.get("content") or "").strip()
        if not mid:
            report["skipped_empty"] += 1
            continue
        if not text:
            if not dry_run:
                port.update_message_status(project, mid, "failed")
            report["failed"].append(mid)
            continue
        if not dry_run:
            try:
                rec = {
                    "issue_type": _classify(text),
                    "scenario": redact_sensitive(text)[:2000],
                    "target_entry": str(msg.get("target_entry") or ""),
                    "suggested_fix": str(msg.get("suggested_fix") or ""),
                    "raw_context": "",
                    "source_agent": f"router:{project}",
                    "channel": "router_queue",
                }
                # 认领/分派字段透传（router 侧 ACL 语义；多用户协同过滤依据）
                for optional in ("assigned_to", "claimed_by"):
                    value = str(msg.get(optional) or "").strip()
                    if value:
                        rec[optional] = value
                fbmod.write_feedback(root, rec)
            except Exception as e:
                port.update_message_status(project, mid, "failed")
                report["failed"].append(mid)
                # 失败原因脱敏后入报告：队列消费不再是无因黑盒
                report["errors"][mid] = redact_sensitive(str(e))
                continue
            port.update_message_status(project, mid, "done")
        report["converted"].append(mid)
    return report
