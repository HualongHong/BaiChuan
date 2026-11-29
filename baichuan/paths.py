"""仓库根目录定位与目录布局。"""
from __future__ import annotations

import os
from pathlib import Path


def find_root(start: str | os.PathLike | None = None) -> Path:
    """定位仓库根：优先 BAICHUAN_ROOT 环境变量，否则从 start 向上找 kb-config.yaml，失败回退 cwd。"""
    env = os.environ.get("BAICHUAN_ROOT")
    if env:
        return Path(env).resolve()
    p = Path(start or os.getcwd()).resolve()
    for cand in (p, *p.parents):
        if (cand / "kb-config.yaml").is_file():
            return cand
    return p


class Layout:
    """root 为套件/配置根目录，runtime 为本机运行工作区。"""

    def __init__(self, root: str | os.PathLike):
        self.root = Path(root).resolve()
        self.config = self.root / "kb-config.yaml"
        self.ontology = self.root / "ontology.yaml"
        runtime_env = os.environ.get("BAICHUAN_RUNTIME_DIR", "").strip()
        runtime = Path(runtime_env).expanduser() if runtime_env else self.root
        if not runtime.is_absolute():
            runtime = self.root / runtime
        self.runtime = runtime.resolve()
        self.knowledge = self.runtime / "knowledge"
        self.candidates = self.runtime / "candidates"
        self.review_queue = self.runtime / "review-queue"
        self.feedback_inbox = self.runtime / "feedback-inbox"
        self.archive = self.runtime / "archive"
        self.archive_duplicates = self.archive / "duplicates"
        self.steward = self.runtime / ".steward"
        self.reports = self.steward / "reports"
        self.policy = self.steward / "policy.yaml"
        self.ledger = self.steward / "ledger.jsonl"
        self.sync_state = self.steward / "sync-state.json"
        self.connectors = self.runtime / "connectors"

    def ensure(self) -> None:
        self.runtime.mkdir(parents=True, exist_ok=True)
        for d in (
            self.knowledge,
            self.candidates,
            self.review_queue,
            self.feedback_inbox,
            self.archive_duplicates,
            self.reports,
            self.connectors / "feishu" / "inbox",
            self.connectors / "ima" / "inbox",
            self.connectors / "ima" / "outbox",
        ):
            d.mkdir(parents=True, exist_ok=True)

    def safe_join(self, rel: str) -> Path:
        """把运行区内相对路径解析为绝对路径；越界即拒绝。

        防御 MCP 工具面/清单注入的目录穿越：绝对路径与 .. 逃逸一律
        抛 ValueError，调用方转为用户可读错误。
        """
        candidate = (self.runtime / rel).resolve()
        if not candidate.is_relative_to(self.runtime):
            raise ValueError(f"路径越界（必须位于运行区内）: {rel!r}")
        return candidate
