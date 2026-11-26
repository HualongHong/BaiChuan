"""主库与多个同步库的顺序同步编排。"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import config as cfgmod
from .exporters.feishu_kb import export_kb
from .exporters.git import export_git
from .exporters.ima import export_ima
from .exporters.obsidian import export_obsidian
from .feishu import FeishuClient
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


def sync_knowledge(root: str | Path, cfg: dict | None = None, dry_run: bool = True,
                   repositories: str | list[dict] | None = None, client_factory=FeishuClient) -> dict:
    """同步所有启用目标；单目标失败不阻断其他目标，也不输出仓库地址。"""
    root = Path(root)
    cfg = cfg or cfgmod.load_config(root)
    repos = parse_repositories(repositories) if repositories is not None else load_repositories()
    summary = {
        "primary": next(repo["name"] for repo in repos if repo["role"] == "primary"),
        "sync": [repo["name"] for repo in repos if repo["role"] == "sync"],
        "results": [], "failed": 0, "dry_run": dry_run,
    }

    for repo in repos:
        record = {"name": repo["name"], "role": repo["role"], "type": repo["type"]}
        if not repo["enabled"]:
            record["status"] = "disabled"
            summary["results"].append(record)
            continue
        try:
            if repo["type"] == "feishu":
                target_cfg = dict(cfg)
                target_cfg["feishu"] = dict(cfg.get("feishu") or {})
                target_cfg["feishu"]["knowledge_space_id"] = repo["space_id"]
                result = export_kb(root, client_factory(), target_cfg, dry_run=dry_run,
                                   state_key=f"kb_repo_{repo['name']}")
            elif repo["type"] == "ima":
                result = export_ima(root, dry_run=dry_run, outbox_override=_ima_outbox(repo))
            elif repo["type"] == "obsidian":
                result = export_obsidian(root, _obsidian_vault(repo), repo["managed_dir"], dry_run=dry_run)
            else:
                result = export_git(root, repo, dry_run=dry_run)
            record["status"] = "planned" if dry_run else "succeeded"
            if result.get("conflicts"):
                record["status"] = "conflict"
                summary["failed"] += 1
            record["result"] = _public_result(repo["type"], result)
        except Exception as e:
            record["status"] = "failed"
            record["error"] = redact_sensitive(str(e))
            summary["failed"] += 1
        summary["results"].append(record)
    summary["ok"] = summary["failed"] == 0
    return summary
