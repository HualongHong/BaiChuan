"""使用遥测台账（.steward/ledger.jsonl）——候选排序提示数据源。"""
from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from .paths import Layout
from .schema import USAGE_EVENTS


def record(root: str | Path, entry_id: str, event: str) -> None:
    if event not in USAGE_EVENTS:
        raise ValueError(f"event 必须是 {sorted(USAGE_EVENTS)} 之一")
    lay = Layout(root)
    lay.steward.mkdir(parents=True, exist_ok=True)
    with lay.ledger.open("a", encoding="utf-8") as f:
        f.write(json.dumps({
            "ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "entry_id": entry_id,
            "event": event,
        }, ensure_ascii=False) + "\n")


def _summary(counts: list[int]) -> dict:
    recall, retained, overridden = counts
    denom = retained + overridden
    return {
        "recall": recall,
        "retained": retained,
        "overridden": overridden,
        "retention": (retained / denom) if denom else 0.0,
    }


def stats_many(root: str | Path, entry_ids: Iterable[str]) -> dict[str, dict]:
    """一次扫描台账，批量返回各条目的使用统计。"""
    counts = {entry_id: [0, 0, 0] for entry_id in entry_ids}
    if not counts:
        return {}
    lay = Layout(root)
    if lay.ledger.is_file():
        for line in lay.ledger.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            entry_counts = counts.get(ev.get("entry_id"))
            if entry_counts is None:
                continue
            event = ev.get("event")
            if event == "recalled":
                entry_counts[0] += 1
            elif event == "retained":
                entry_counts[1] += 1
            elif event == "overridden":
                entry_counts[2] += 1
    return {entry_id: _summary(value) for entry_id, value in counts.items()}


def stats(root: str | Path, entry_id: str) -> dict:
    return stats_many(root, (entry_id,))[entry_id]
