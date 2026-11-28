"""feishu 平台驱动：飞书知识空间作为 kb_entry 的推送目标（pull 不支持）。

- remote_hashes 取 sync-state 中记录的内容 hash（导出时写入）；
- 远端被人工修改的检测不在 v1 范围（飞书定位为消费端；权威源请用 git/host，
  见 SPECS/distributed-sync.md §3 与 README 多仓库章节）；
- 无 hash 记录（旧 state）时条目按首同步重推，幂等。
"""
from __future__ import annotations

from pathlib import Path

from ..feishu import FeishuClient
from ..feishu_feedback import _load_state, _save_state
from ..paths import Layout
from . import kb_entry_local, ledger_local


def _push_one(client, sid, kb, dom_nodes, fm, body, dry_run):
    """延迟导入：feishu_kb 依赖 carriers.base，顶层导入会形成循环。"""
    from ..exporters.feishu_kb import push_one

    return push_one(client, sid, kb, dom_nodes, fm, body, dry_run)


def _state_key(repository: dict) -> str:
    return f"kb_repo_{repository['name']}"


def _space_id(root, repository: dict) -> str:
    if repository.get("space_id"):
        return str(repository["space_id"])
    from .. import config as cfgmod

    cfg = cfgmod.load_config(root)
    return str((cfg.get("feishu") or {}).get("knowledge_space_id") or "")


class FeishuKbDriver:
    carrier = "*"
    platform = "feishu"
    supports_pull = False  # 飞书文档无法无损还原 canonical（脱敏行格式）

    def local_hashes(self, root, repository: dict, carrier: str) -> dict[str, str]:
        if carrier != "kb_entry":
            raise ValueError(f"feishu 驱动不支持载体: {carrier}")
        return kb_entry_local.local_hashes(root)

    def fetch_local(self, root, repository: dict, carrier: str, key: str):
        if carrier == "kb_entry":
            return kb_entry_local.fetch_local(root, key)
        if carrier == "ledger_state":
            return ledger_local.fetch_local(root)
        raise ValueError(f"本地侧不支持取回载体 {carrier}")

    def remote_hashes(self, root, repository: dict, carrier: str, client_factory=None) -> dict[str, str]:
        if carrier != "kb_entry":
            raise ValueError(f"feishu 驱动不支持载体: {carrier}")
        state = _load_state(Layout(root))
        kb: dict = state.get(_state_key(repository)) or {}
        return {eid: rec["hash"] for eid, rec in kb.items() if rec.get("hash")}

    def fetch(self, root, repository: dict, carrier: str, key: str, client_factory=None):
        raise NotImplementedError("feishu 知识库驱动不支持 pull")

    def pull(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool) -> str:
        raise NotImplementedError("feishu 知识库驱动不支持 pull")

    def push(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool, client_factory=None) -> str:
        if carrier != "kb_entry":
            raise ValueError(f"feishu 驱动不支持载体: {carrier}")
        sid = _space_id(root, repository)
        if not sid:
            raise ValueError("feishu 仓库缺少 space_id（且未配置 feishu.knowledge_space_id）")
        client = client_factory() if client_factory else FeishuClient()
        lay = Layout(root)
        state = _load_state(lay)
        kb: dict = state.setdefault(_state_key(repository), {})
        dom_nodes: dict = state.setdefault(f"{_state_key(repository)}_domains", {})
        fm = dict(canonical.get("frontmatter") or {})
        fm["id"] = key
        action = _push_one(client, sid, kb, dom_nodes, fm,
                           str(canonical.get("body") or ""), dry_run)
        if not dry_run:
            _save_state(lay, state)
        return "skipped" if action == "skipped" else ("created" if action == "created" else "updated")
