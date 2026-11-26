"""团队配置（team.yaml）：多用户协同的用户/角色/密钥引用登记。

边界（SECURITY.md 一致）：
- 真实 team.yaml 放运行工作区（Layout.runtime），不入 git；
- 模板 config/team.example.yaml 只含占位符，可提交；
- 用户密钥只登记**环境变量名**（key_env），绝不登记密钥值。
"""
from __future__ import annotations

from pathlib import Path

import yaml

from .paths import Layout

TEAM_VERSION = "team-v1"
ROLES = ("pi", "member", "external")
PURPOSES = ("research", "engineering", "writing", "open")
DEFAULT_NAME = "team.yaml"


def default_team() -> dict:
    return {"schema_version": TEAM_VERSION, "team": "", "purpose": "research",
            "users": [], "hosts": [], "repositories": [],
            "policy": {"conflict": "report-only", "audit": "metadata"}}


def validate_team(data: dict) -> list[str]:
    """返回校验错误列表（空 = 合规）。"""
    errs: list[str] = []
    if not isinstance(data, dict):
        return ["team.yaml 必须是 YAML 对象"]
    if data.get("schema_version") != TEAM_VERSION:
        errs.append(f"schema_version 必须是 {TEAM_VERSION}")
    purpose = data.get("purpose", "research")
    if purpose not in PURPOSES:
        errs.append(f"purpose 必须是 {PURPOSES} 之一")
    users = data.get("users", [])
    if not isinstance(users, list):
        errs.append("users 必须是数组")
        users = []
    seen_env: set[str] = set()
    for i, user in enumerate(users):
        if not isinstance(user, dict):
            errs.append(f"users[{i}] 必须是对象")
            continue
        if user.get("role") not in ROLES:
            errs.append(f"users[{i}].role 必须是 {ROLES} 之一")
        key_env = str(user.get("key_env") or "").strip()
        if key_env:
            if not key_env.replace("_", "").isalnum() or key_env[0].isdigit():
                errs.append(f"users[{i}].key_env 必须是合法环境变量名: {key_env!r}")
            if key_env in seen_env:
                errs.append(f"key_env 重复登记: {key_env}")
            seen_env.add(key_env)
            # 失败关闭：登记值形态像密钥本身（长随机串）即拒绝
            if len(key_env) > 64:
                errs.append(f"users[{i}].key_env 形态异常（应为变量名而非密钥值）")
    for i, host in enumerate(data.get("hosts", []) or []):
        if not isinstance(host, dict) or not str(host.get("node_id") or "").strip():
            errs.append(f"hosts[{i}] 缺少 node_id")
    policy = data.get("policy", {})
    if policy.get("conflict", "report-only") not in ("report-only",):
        errs.append("policy.conflict 当前仅支持 report-only（不做自动合并）")
    if policy.get("audit", "metadata") not in ("none", "metadata"):
        errs.append("policy.audit 当前支持 none | metadata（写审计只记元数据）")
    carriers_known = {"kb_entry", "table_record", "message", "ledger_state", "asset"}
    modes = {"off", "push", "pull", "both"}
    for i, repo in enumerate(data.get("repositories", []) or []):
        if not isinstance(repo, dict):
            errs.append(f"repositories[{i}] 必须是对象")
            continue
        repo_type = str(repo.get("type") or "")
        if repo_type not in ("feishu", "git", "ima", "obsidian", "host", "bitable"):
            errs.append(f"repositories[{i}].type 未支持: {repo_type!r}")
        carriers = repo.get("carriers") or {}
        if not isinstance(carriers, dict):
            errs.append(f"repositories[{i}].carriers 必须是对象")
            continue
        for carrier, mode in carriers.items():
            if carrier not in carriers_known:
                errs.append(f"repositories[{i}] 未注册载体: {carrier}")
            elif mode not in modes:
                errs.append(f"repositories[{i}] 载体 {carrier} mode 非法: {mode}")
        for auth in repo.get("authority", []) or []:
            if carriers.get(auth) != "both":
                errs.append(f"repositories[{i}] authority 载体必须声明 both: {auth}")
    return errs


def load_team(root, name: str = DEFAULT_NAME) -> dict:
    """读取运行工作区的 team.yaml；缺失返回默认空团队。"""
    path = Layout(root).runtime / name
    if not path.is_file():
        return default_team()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return default_team()
    if not isinstance(data, dict):
        raise ValueError("team.yaml 必须是 YAML 对象")
    return data


def team_path(root, name: str = DEFAULT_NAME) -> Path:
    return Layout(root).runtime / name
