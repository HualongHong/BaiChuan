"""ledger_state 载体的本地侧：遥测台账（.steward/ledger.jsonl）的哈希与落盘。

canonical = {"content": <str>}；item_key 固定为 "ledger.jsonl"。
台账随宿主仓走（git/host 通道），节点据此对齐候选排序信号。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from ..paths import Layout

KEY = "ledger.jsonl"


def local_hashes(root) -> dict[str, str]:
    ledger = Layout(root).ledger
    if not ledger.is_file():
        return {}
    return {KEY: hashlib.sha256(ledger.read_bytes()).hexdigest()}


def fetch_local(root) -> dict | None:
    ledger = Layout(root).ledger
    if not ledger.is_file():
        return None
    return {"content": ledger.read_text(encoding="utf-8")}


def pull(root, canonical: dict, dry_run: bool = True) -> str:
    ledger = Layout(root).ledger
    content = str(canonical.get("content") or "")
    existed = ledger.is_file()
    if existed and ledger.read_text(encoding="utf-8") == content:
        return "skipped"
    if not dry_run:
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text(content, encoding="utf-8")
    return "updated" if existed else "created"
