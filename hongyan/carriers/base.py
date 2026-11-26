"""载体（Carrier）基础设施：canonical 哈希、三向冲突决策与驱动协议。

设计纪律（见 SPECS/distributed-sync.md §2/§3）：
- 同步单元是类型化载体，不是"条目"；引擎核心禁止平台特判；
- 冲突裁决 = 三向哈希（本地 / 远端 / 共同基线），报告不覆盖；
- 权威是 (仓库, 载体) 的属性：authority 仓库在 conflict 时作为人工裁决参考，
  引擎不自动合并。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Protocol

MODES = ("off", "push", "pull", "both")


def canonical_hash(obj: Any) -> str:
    """语义哈希：与 dict 键序、空白风格无关。"""
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def decide_action(local: str | None, remote: str | None, base: str | None) -> str:
    """三向决策。local/remote/base 为 canonical_hash 或 None（不存在/未知）。

    返回 "skip" | "push" | "pull" | "conflict"。
    """
    if base is None:
        if local is None and remote is None:
            return "skip"
        if local is not None and remote is None:
            return "push"
        if local is None and remote is not None:
            return "pull"
        return "skip" if local == remote else "conflict"
    if local is None or remote is None:
        return "conflict"  # 删除不传播：任一侧消失一律报告人工裁决
    if local == remote:
        return "skip"  # 双侧一致（含都未变、或罕见地同步变化）
    local_changed = local != base
    remote_changed = remote != base
    if local_changed and not remote_changed:
        return "push"
    if remote_changed and not local_changed:
        return "pull"
    return "conflict"


class CarrierDriver(Protocol):
    """某平台对某载体类型（或 "*" 通配）的读写驱动。

    local_hashes/remote_hashes/fetch/push/pull 以 item_key（载体内稳定标识，
    如条目 id）为索引；方法携带 carrier 参数，单一载体驱动可忽略。
    dry_run=True 时 push/pull 只返回计划动作（created/updated/skipped），不产生副作用。
    删除不传播：任何一侧的 key 消失由 decide_action 判为 conflict，驱动不实现删除。
    """

    carrier: str
    platform: str

    def local_hashes(self, root, repository: dict, carrier: str) -> dict[str, str]:
        """item_key -> local canonical_hash。"""
        ...

    def remote_hashes(self, root, repository: dict, carrier: str,
                      client_factory) -> dict[str, str]:
        """item_key -> remote canonical_hash。"""
        ...

    def fetch(self, root, repository: dict, carrier: str, key: str, client_factory):
        """拉取远端条目的 canonical 形式（pull 用）。"""
        ...

    def fetch_local(self, root, repository: dict, carrier: str, key: str):
        """读取本地条目的 canonical 形式（push 用）。"""
        ...

    def push(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool, client_factory) -> str:
        """推送本地条目；返回 created | updated | skipped。"""
        ...

    def pull(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool) -> str:
        """把远端 canonical 落入本地；返回 created | updated | skipped。"""
        ...
