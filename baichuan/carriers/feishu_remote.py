"""feishu 平台驱动：飞书知识空间作为 kb_entry 的推送目标（pull 不支持）。

经 RouterClient 访问（SPEC v2.2）：空间以 router 路由为准，仓库 space_id 仅作
声明参考；驱动不再接触 app 凭据。

- remote_hashes 取 sync-state 中记录的内容 hash（导出时写入）；
- 远端被人工修改的检测不在 v1 范围（飞书定位为消费端；权威源请用 git/host，
  见 SPECS/distributed-sync.md §3 与 README 多仓库章节）；
- 无 hash 记录（旧 state）时条目按首同步重推，幂等。
"""
from __future__ import annotations

from pathlib import Path

from ..carriers.router_client import RouterClient
from ..config import load_config
from ..paths import Layout
from . import kb_entry_local, ledger_local


def _push_one(client, sid, kb, dom_nodes, fm, body, dry_run):
    """延迟导入：feishu_kb 依赖 carriers.base，顶层导入会形成循环。"""
    from ..exporters.feishu_kb import push_one

    return push_one(client, sid, kb, dom_nodes, fm, body, dry_run)


def _load_state(root):
    """延迟导入：feishu_feedback 依赖 carriers.router_client，顶层导入会循环。"""
    from ..feishu_feedback import _load_state as load

    return load(Layout(root))


def _save_state(root, state):
    from ..feishu_feedback import _save_state as save

    return save(Layout(root), state)


def _state_key(repository: dict) -> str:
    return f"kb_repo_{repository['name']}"


class FeishuKbDriver:
    carrier = "*"
    platform = "feishu"
    supports_pull = False  # 飞书文档无法无损还原 canonical（脱敏行格式）

    def local_hashes(self, root, repository: dict, carrier: str) -> dict[str, str]:
        if carrier != "kb_entry":
            raise ValueError(f"feishu 驱动不支持载体: {carrier}")
        hashes = kb_entry_local.local_hashes(root)
        if repository.get("type") in ("feishu", "bitable"):
            # 反馈 ⑤：按归属表过滤，防止 A 项目条目被推入 B 项目空间
            from ..ownership import owned_entry_ids

            cfg = load_config(root)
            keep = owned_entry_ids(root, cfg, repository,
                                   unowned_default=bool(repository.get("_default_target")))
            return {k: v for k, v in hashes.items() if k in keep}
        return hashes

    def fetch_local(self, root, repository: dict, carrier: str, key: str):
        if carrier == "kb_entry":
            return kb_entry_local.fetch_local(root, key)
        if carrier == "ledger_state":
            return ledger_local.fetch_local(root)
        raise ValueError(f"本地侧不支持取回载体 {carrier}")

    def remote_hashes(self, root, repository: dict, carrier: str, client_factory=None) -> dict[str, str]:
        if carrier != "kb_entry":
            raise ValueError(f"feishu 驱动不支持载体: {carrier}")
        state = _load_state(root)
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
        client = client_factory(repository) if client_factory else RouterClient(repository)
        sid = client.space_id
        if not sid:
            raise ValueError("feishu 仓库空间未解析（space_id 与路由均为空）")
        lay = Layout(root)
        state = _load_state(root)
        kb: dict = state.setdefault(_state_key(repository), {})
        dom_nodes: dict = state.setdefault(f"{_state_key(repository)}_domains", {})
        fm = dict(canonical.get("frontmatter") or {})
        fm["id"] = key
        action = _push_one(client, sid, kb, dom_nodes, fm,
                           str(canonical.get("body") or ""), dry_run)
        if not dry_run:
            _save_state(root, state)
        return "skipped" if action == "skipped" else ("created" if action == "created" else "updated")
