"""节点级编排：多主机协同的启动对齐与角色检查。

分布式纪律（SPECS §3）：节点间不直连，只经共享仓库交换载体；
无中心选主——owner 角色唯一性只做检查报告，冲突一律人工裁决。
"""
from __future__ import annotations

import socket
from pathlib import Path

from .carriers import engine as carrier_engine
from .paths import Layout
from .repositories import load_repositories, parse_repositories
from .security import redact_sensitive
from .team import load_team


def local_node_id() -> str:
    """本机节点标识：team.yaml hosts 按 hostname 匹配；无登记用 hostname。"""
    return socket.gethostname()


def my_host_entry(root) -> dict | None:
    """team.yaml hosts 中匹配本机的条目（node_id 匹配 hostname 或 local_node）。"""
    team = load_team(root)
    nid = local_node_id()
    for host in team.get("hosts", []) or []:
        if str(host.get("node_id") or "") in (nid, "local", "localhost"):
            return host
    return None


def check_hosts(root) -> dict:
    """owner 唯一性检查（失败关闭为报告，不自动选主）。"""
    team = load_team(root)
    hosts = team.get("hosts", []) or []
    owners = [h for h in hosts if h.get("role") == "owner"]
    replicas = [h for h in hosts if h.get("role") == "replica"]
    other = [h for h in hosts if h.get("role") not in ("owner", "replica")]
    report = {"hosts": len(hosts), "owners": len(owners), "replicas": len(replicas),
              "unknown_roles": [h.get("node_id", "") for h in other],
              "ok": len(owners) <= 1 and not other}
    if len(owners) > 1:
        report["warning"] = "多个 owner 节点（无自动选主）：请以人工裁决保留唯一 owner"
    return report


def node_bootstrap(root, repositories: str | list[dict] | None = None,
                   dry_run: bool = True, client_factory=None) -> dict:
    """启动对齐：经全部启用仓库交换载体（推拉双向，冲突报告不阻断）。

    节点经共享仓库与对等方汇聚：本机增量推上去、远端增量拉回来。
    """
    root = Path(root)
    repos = (parse_repositories(repositories)
             if repositories is not None else load_repositories())
    lay = Layout(root)
    lay.steward.mkdir(parents=True, exist_ok=True)
    summary = {"node_id": local_node_id(), "dry_run": dry_run,
               "hosts": check_hosts(root), "results": [], "failed": 0}
    for repo in repos:
        if not repo.get("enabled", True):
            continue
        try:
            res = carrier_engine.sync_repository(
                root, repo, dry_run=dry_run, client_factory=client_factory)
        except Exception as e:
            res = {"name": repo["name"], "ok": False, "failed": 1,
                   "results": [], "error": redact_sensitive(str(e))}
        summary["results"].append({"name": repo["name"], "type": repo["type"],
                                   "ok": res.get("ok", False),
                                   "conflicts": [c for r in res.get("results", [])
                                                 for c in r.get("conflicts", [])]})
        if not res.get("ok", False):
            summary["failed"] += 1
    summary["ok"] = summary["failed"] == 0 and summary["hosts"]["ok"]
    return summary
