"""仓库同步编排：双轨分派。

- 显式声明 carriers 的仓库（或 host 类型）→ 载体引擎（三向哈希、
  双向模式、ledger_state，见 baichuan/carriers/engine.py）；
- 旧式清单（carriers 为兼容推导值）→ 既有导出器路径，v1 行为不变。

单目标失败不阻断其他目标，也不输出仓库地址。
"""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import config as cfgmod
from .carriers import engine as carrier_engine
from .carriers.router_client import RouterClient
from .exporters.feishu_kb import export_kb
from .exporters.git import export_git
from .exporters.ima import export_ima
from .exporters.obsidian import export_obsidian
from .repositories import load_repositories, parse_repositories
from .security import redact_sensitive


def _ima_outbox(repository: dict) -> str:
    if repository.get("outbox"):
        return str(repository["outbox"])
    url = repository["url"]
    if url.startswith("file://"):
        return unquote(urlsplit(url).path)
    if "://" in url:
        raise ValueError("ima 的 url 只支持本地路径或 file:// 路径")
    return url


def _obsidian_vault(repository: dict) -> str:
    value = repository.get("vault") or repository["url"]
    if value.startswith("file://"):
        return unquote(urlsplit(value).path)
    if "://" in value:
        raise ValueError("Obsidian 的 vault 只支持本地路径或 file:// 路径")
    return value


def _public_result(repo_type: str, result: dict) -> dict:
    """限制进入模型上下文的同步结果，不回显空间 ID、URL 或本地绝对路径。"""
    if repo_type == "feishu":
        return {key: result.get(key, []) for key in ("created", "updated", "skipped", "offline")}
    if repo_type == "ima":
        return {"files": result["files"], "written": len(result["written"]),
                "redacted": result["redacted"]}
    if repo_type == "obsidian":
        return {key: result[key] for key in (
            "status", "managed_dir", "files", "created", "updated", "skipped",
            "deleted", "conflicts", "redacted")}
    return {key: result[key] for key in ("status", "files", "branch")} | (
        {"commit": result["commit"]} if result.get("commit") else {})


def _legacy_export(root: Path, cfg: dict, repository: dict, dry_run: bool,
                   client_factory) -> dict:
    """v1 导出器路径（旧式清单的兼容行为）。"""
    repo_type = repository["type"]
    if repo_type == "feishu":
        target_cfg = dict(cfg)
        target_cfg["feishu"] = dict(cfg.get("feishu") or {})
        return export_kb(root, client_factory(repository), target_cfg, dry_run=dry_run,
                         state_key=f"kb_repo_{repository['name']}",
                         unowned_default=bool(repository.get("_default_target")))
    if repo_type == "ima":
        return export_ima(root, dry_run=dry_run, outbox_override=_ima_outbox(repository))
    if repo_type == "obsidian":
        return export_obsidian(root, _obsidian_vault(repository),
                               repository["managed_dir"], dry_run=dry_run)
    return export_git(root, repository, dry_run=dry_run)


def _carrier_record(root: Path, repository: dict, dry_run: bool,
                    client_factory) -> dict:
    """引擎路径结果 → 对外 record 形状（status/result/error）。"""
    res = carrier_engine.sync_repository(
        root, repository, dry_run=dry_run, client_factory=client_factory)
    if res["failed"] == 0:
        status = "planned" if dry_run else "succeeded"
        if any(r.get("status") == "conflict" for r in res["results"]):
            status = "conflict"
        return {"status": status,
                "result": {"carriers": res["results"], "failed": 0}}
    statuses = [r.get("status") for r in res["results"]]
    status = "conflict" if "conflict" in statuses else "failed"
    errors = [f"{r['carrier']}: {r.get('error', '')}" for r in res["results"]
              if r.get("status") == "failed"]
    return {"status": status,
            "result": {"carriers": res["results"], "failed": res["failed"]},
            "error": redact_sensitive("; ".join(errors)) if errors else ""}


def _use_carrier_engine(repository: dict) -> bool:
    return bool(repository.get("carriers_explicit")) or repository["type"] == "host"


def sync_knowledge(root: str | Path, cfg: dict | None = None, dry_run: bool = True,
                   repositories: str | list[dict] | None = None,
                   client_factory=None, repo: str = "") -> dict:
    """同步所有启用目标；单目标失败不阻断其他目标，也不输出仓库地址。

    client_factory：注入测试替身用的「按仓库」工厂（入参 repository，返回
    RouterClient 替身）；缺省按仓库构造 RouterClient（经 feishu_router，
    SPEC v2.2 —— 直连 FeishuClient 已删除）。
    repo：非空时只同步该名称的仓库（kb_export(repo=...) 显式目标）。
    """
    root = Path(root)
    cfg = cfg or cfgmod.load_config(root)
    repos = parse_repositories(repositories) if repositories is not None else load_repositories()
    if repo:
        repos = [r for r in repos if r["name"] == repo]
        if not repos:
            raise ValueError(f"清单中不存在仓库: {repo}")
    # 反馈 ⑤：标注默认目标仓库（无归属条目的去向），供 feishu/bitable
    # 载体按归属表过滤。选择顺序与 default_client() 一致。
    feishu_repos = [r for r in repos if r["type"] in ("feishu", "bitable") and r["enabled"]]
    default_name = ""
    if feishu_repos:
        override = os.environ.get("BAICHUAN_KB_DEFAULT_REPO", "").strip()
        if override and any(r["name"] == override for r in feishu_repos):
            default_name = override
        else:
            primary = next((r for r in feishu_repos if r["role"] == "primary"), None)
            default_name = (primary or feishu_repos[0])["name"]
    for r in repos:
        r["_default_target"] = r["type"] in ("feishu", "bitable") and r["name"] == default_name
    summary = {
        "primary": next((r["name"] for r in repos if r["role"] == "primary"), ""),
        "sync": [r["name"] for r in repos if r["role"] == "sync"],
        "results": [], "failed": 0, "dry_run": dry_run,
    }

    for repo in repos:
        record = {"name": repo["name"], "role": repo["role"], "type": repo["type"]}
        if not repo["enabled"]:
            record["status"] = "disabled"
            summary["results"].append(record)
            continue
        try:
            factory = client_factory or (lambda r: RouterClient(r))
            if _use_carrier_engine(repo):
                record.update(_carrier_record(root, repo, dry_run, factory))
            else:
                result = _legacy_export(root, cfg, repo, dry_run, factory)
                record["status"] = "planned" if dry_run else "succeeded"
                if result.get("conflicts"):
                    record["status"] = "conflict"
                record["result"] = _public_result(repo["type"], result)
        except Exception as e:
            record["status"] = "failed"
            record["error"] = redact_sensitive(str(e))
        summary["results"].append(record)
    summary["failed"] = sum(1 for r in summary["results"]
                            if r.get("status") in ("failed", "conflict"))
    summary["ok"] = summary["failed"] == 0
    return summary
