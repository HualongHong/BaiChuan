"""golden 基线的构造与再生：临时工作区 + 真调工具 + 动态字段 mask。

再生器与重放共用同一份用例表（CASES）与初始化工序（build_workspace），
保证 golden.json 可重复生成：差异即漂移。

用例约定：全部在无飞书/无多仓库清单的临时工作区运行（dry_run 优先），
涉及随机 id、时间戳、绝对路径的字段由 mask() 归一化。
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

FIXTURE_ENTRY_ID = "kb_aabbccddeeff"
FIXTURE_ENTRY = """---
id: "kb_aabbccddeeff"
convention: "kb-v1"
title: "golden 基线固定条目"
type: "domain-knowledge"
domain: "domain"
tags: ["golden"]
created: "2026-01-01"
updated: "2026-01-01"
lifecycle: "active"
quality: 7
source: "manual"
---

golden 基线用正文，内容固定。
"""

FIXTURE_KB_CONFIG = """schema_version: "kb-v1"
domains:
  domain:
    path: "knowledge/domain/"
    dedup_scope: "cross-domain"
    promotion_threshold: { recall: 3, retention: 0.7 }
stale_threshold_days: 90
pre_merge_tag_prefix: "pre-steward-"
triage:
  default_domain: "domain"
  domain_hints:
    domain: []
  domain_type:
    domain: "domain-knowledge"
conflict_similarity_threshold: 0.6
feishu:
  feedback_space_id: ""
  knowledge_space_id: ""
stale_check_repos: []
export:
  ima_outbox: "connectors/ima/outbox/"
"""

FIXTURE_FEEDBACK = {
    "issue_type": "missing",
    "scenario": "golden 基线预置反馈，描述一个未覆盖的问题",
    "target_entry": "",
    "suggested_fix": "",
    "raw_context": "",
    "source_agent": "golden-fixture",
}


def build_workspace(base: Path) -> Path:
    """在 base 下构造确定性初始工作区，返回工作区根。"""
    ws = base / "ws"
    (ws / "knowledge" / "domain").mkdir(parents=True)
    (ws / "kb-config.yaml").write_text(FIXTURE_KB_CONFIG, encoding="utf-8")
    (ws / "knowledge" / "domain" / "golden-fixture.md").write_text(FIXTURE_ENTRY, encoding="utf-8")
    # 预置一条 feedback（不经工具，保证 id/时间确定由 mask 归一）
    from baichuan import feedback as fbmod

    fbmod.write_feedback(ws, dict(FIXTURE_FEEDBACK))
    return ws


def load_server_module(name: str, path: Path) -> object:
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def load_servers(workspace: Path) -> dict:
    """以 workspace 为 BAICHUAN_ROOT 加载两个 server 模块（进程内仅此一套）。

    环境变量在加载后即恢复原值，避免污染同进程其他测试/工具调用。
    """
    previous = os.environ.get("BAICHUAN_ROOT")
    os.environ["BAICHUAN_ROOT"] = str(workspace)
    try:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        steward = load_server_module("kb_steward_server", REPO_ROOT / "kb-steward" / "server.py")
        feedback = load_server_module("kb_feedback_server", REPO_ROOT / "kb-feedback" / "server.py")
    finally:
        if previous is None:
            os.environ.pop("BAICHUAN_ROOT", None)
        else:
            os.environ["BAICHUAN_ROOT"] = previous
    return {"kb-steward": steward, "kb-feedback": feedback}


@dataclass(frozen=True)
class Case:
    server: str
    tool: str
    arguments: dict


CASES: list[Case] = [
    # kb-feedback（2 工具 + 错误分支）
    Case("kb-feedback", "submit_feedback",
         {"issue_type": "missing", "scenario": "golden 基线调用 submit_feedback"}),
    Case("kb-feedback", "submit_feedback",
         {"issue_type": "wrong-type", "scenario": "golden 基线错误分支"}),
    Case("kb-feedback", "record_usage", {"entry_id": FIXTURE_ENTRY_ID, "event": "recalled"}),
    Case("kb-feedback", "record_usage", {"entry_id": FIXTURE_ENTRY_ID, "event": "wrong-event"}),
    Case("kb-feedback", "feedback_query", {"channel": "router_queue"}),
    Case("kb-feedback", "feedback_query", {"channel": "router_queue", "assigned_to": "不存在的人"}),
    # kb-steward（9 工具，dry_run/只读优先）
    Case("kb-steward", "steward_status", {}),
    Case("kb-steward", "steward_policy", {"action": "get"}),
    Case("kb-steward", "steward_inbox", {}),
    Case("kb-steward", "steward_inbox_resolve", {"item_id": "no-such-item", "action": "promote"}),
    Case("kb-steward", "verify_entry", {"entry_id": FIXTURE_ENTRY_ID}),
    Case("kb-steward", "entry_lineage", {"entry_id": FIXTURE_ENTRY_ID}),
    Case("kb-steward", "entry_lineage", {"entry_id": "kb_ffffffffffff"}),
    Case("kb-steward", "steward_report", {"run_id": ""}),
    Case("kb-steward", "steward_run", {"scope": "candidates", "dry_run": True}),
    Case("kb-steward", "kb_export", {"target": "repositories", "direction": "push", "dry_run": True}),
    Case("kb-steward", "kb_import", {"source": "obsidian", "path": "", "subdir": "", "dry_run": True}),
    Case("kb-steward", "kb_import", {"source": "router_queue", "dry_run": True}),
]

_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:?\d{2})?")
_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_RUN_ID_RE = re.compile(r"\brun-\d{8}T\d{6}\b")
_TAG_RE = re.compile(r"\bpre-steward-\d{8}T\d{6}(?:-\d+)?\b")
_ID_RE = re.compile(r"\b(?:kb|fb)_[0-9a-f]{12}\b")


def mask(text: str, workspace: Path, keep_ids: set[str] | frozenset[str] = frozenset()) -> str:
    """归一化动态字段：绝对路径、时间戳、run/tag 编号、非固定 ID。"""
    text = text.replace(str(workspace), "<WS>")
    text = _TS_RE.sub("<TS>", text)
    text = _DATE_RE.sub("<DATE>", text)
    text = _RUN_ID_RE.sub("run-<TS>", text)
    text = _TAG_RE.sub("pre-steward-<TS>", text)
    for token in set(_ID_RE.findall(text)) - set(keep_ids):
        text = text.replace(token, token[:3] + "<ID>")
    return text


def run_cases() -> dict:
    """构造工作区、真调用全部用例、返回 mask 后的基线结构。"""
    from baichuan.contract import CONTRACT_VERSION

    with tempfile.TemporaryDirectory(prefix="baichuan-golden-") as tmp:
        base = Path(tmp)
        ws = build_workspace(base)
        servers = load_servers(ws)
        cases_out = []
        for case in CASES:
            fn = getattr(servers[case.server], case.tool)
            try:
                response = fn(**case.arguments)
            except Exception as e:  # 契约基线记录真实异常形状（经脱敏）
                response = "EXC %s: %s" % (type(e).__name__, e)
            cases_out.append({
                "server": case.server,
                "tool": case.tool,
                "arguments": case.arguments,
                "response": mask(str(response), ws, keep_ids={FIXTURE_ENTRY_ID}),
            })
    return {
        "contract_version": CONTRACT_VERSION,
        "source": "kb-steward/kb-feedback 真调（临时工作区，动态字段已 mask）",
        "cases": cases_out,
    }
