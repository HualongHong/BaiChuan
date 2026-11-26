"""载体同步的 base 状态（三向比较的共同基线）管理。

存于 .steward/sync-state.json 的 "carriers" 段：
{"carriers": {仓库名: {载体名: {item_key: base_hash}}}
base_hash 记录上次同步后双方一致值的 canonical_hash。
"""
from __future__ import annotations

import json
from pathlib import Path

STATE_VERSION = 1
SECTION = "carriers"


def load_bases(sync_state_path: Path) -> dict:
    """返回 {"carriers": {repo: {carrier: {key: hash}}}}；缺段/损坏返回空段。"""
    if sync_state_path.is_file():
        try:
            state = json.loads(sync_state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            state = {}
    else:
        state = {}
    section = state.setdefault(SECTION, {})
    if not isinstance(section, dict):
        state[SECTION] = {}
    return state


def save_bases(sync_state_path: Path, state: dict) -> None:
    sync_state_path.parent.mkdir(parents=True, exist_ok=True)
    sync_state_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def base_for(state: dict, repo: str, carrier: str) -> dict[str, str]:
    section = state.get(SECTION) or {}
    return dict((section.get(repo) or {}).get(carrier) or {})


def set_base(state: dict, repo: str, carrier: str, hashes: dict[str, str]) -> None:
    section = state.setdefault(SECTION, {})
    repo_section = section.setdefault(repo, {})
    repo_section[carrier] = dict(hashes)
