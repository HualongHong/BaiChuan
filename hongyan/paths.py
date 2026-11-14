"""仓库根目录定位与目录布局。"""
from __future__ import annotations

import os
from pathlib import Path


def find_root(start: str | os.PathLike | None = None) -> Path:
    """定位仓库根：优先 HONGYAN_ROOT 环境变量，否则从 start 向上找 kb-config.yaml，失败回退 cwd。"""
    env = os.environ.get("HONGYAN_ROOT")
    if env:
        return Path(env).resolve()
    p = Path(start or os.getcwd()).resolve()
    for cand in (p, *p.parents):
        if (cand / "kb-config.yaml").is_file():
            return cand
    return p


class Layout:
    """仓库内各目录/文件路径（root 为仓库根）。"""

    def __init__(self, root: str | os.PathLike):
        self.root = Path(root).resolve()
        self.config = self.root / "kb-config.yaml"
        self.knowledge = self.root / "knowledge"
        self.candidates = self.root / "candidates"
        self.review_queue = self.root / "review-queue"
        self.feedback_inbox = self.root / "feedback-inbox"
        self.archive = self.root / "archive"
        self.archive_duplicates = self.archive / "duplicates"
        self.steward = self.root / ".steward"
        self.reports = self.steward / "reports"
        self.policy = self.steward / "policy.yaml"
        self.ledger = self.steward / "ledger.jsonl"
        self.sync_state = self.steward / "sync-state.json"
        self.connectors = self.root / "connectors"

    def ensure(self) -> None:
        for d in (
            self.knowledge,
            self.candidates,
            self.review_queue,
            self.feedback_inbox,
            self.archive_duplicates,
            self.reports,
        ):
            d.mkdir(parents=True, exist_ok=True)
