"""多知识库仓库清单解析与校验。"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from urllib.parse import urlsplit

ROLES = {"primary", "sync"}
TYPES = {"feishu", "git", "ima", "obsidian"}
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def parse_repositories(raw: str | list[dict]) -> list[dict]:
    """校验清单，要求一个主库、至少一个同步库，且名称唯一。"""
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValueError(f"HONGYAN_KB_REPOSITORIES 不是合法 JSON: {e.msg}") from e
    else:
        data = raw
    if not isinstance(data, list) or not data:
        raise ValueError("HONGYAN_KB_REPOSITORIES 必须是非空 JSON 数组")

    repositories: list[dict] = []
    names: set[str] = set()
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(f"仓库第 {index + 1} 项必须是 JSON 对象")
        repo = dict(item)
        name = str(repo.get("name", "")).strip()
        role = str(repo.get("role", "")).strip()
        repo_type = str(repo.get("type", "")).strip()
        if not _NAME_RE.fullmatch(name):
            raise ValueError(f"仓库名称非法: {name!r}")
        if name in names:
            raise ValueError(f"仓库名称重复: {name}")
        if role not in ROLES:
            raise ValueError(f"仓库 {name} 的 role 必须是 primary 或 sync")
        if repo_type not in TYPES:
            raise ValueError(f"仓库 {name} 的 type 必须是 feishu、git、ima 或 obsidian")
        enabled = repo.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError(f"仓库 {name} 的 enabled 必须是布尔值")

        url = str(repo.get("url", "")).strip()
        if url.startswith(("http://", "https://")):
            parsed = urlsplit(url)
            if parsed.username is not None or parsed.password is not None:
                raise ValueError(f"仓库 {name} 的 URL 不得包含用户名或密码")
        space_id = str(repo.get("space_id", "")).strip()
        vault = str(repo.get("vault", "")).strip()
        managed_dir = str(repo.get("managed_dir", "HongYan")).strip()
        if repo_type == "feishu" and not space_id:
            raise ValueError(f"飞书仓库 {name} 缺少 space_id")
        if repo_type == "git" and not url:
            raise ValueError(f"Git 仓库 {name} 缺少 url")
        if repo_type == "ima" and not (repo.get("outbox") or url):
            raise ValueError(f"ima 仓库 {name} 缺少 outbox 或 url")
        if repo_type == "obsidian" and not (vault or url):
            raise ValueError(f"Obsidian 仓库 {name} 缺少 vault 或 url")

        repo.update({"name": name, "role": role, "type": repo_type,
                     "space_id": space_id, "url": url, "enabled": enabled,
                     "vault": vault, "managed_dir": managed_dir})
        repositories.append(repo)
        names.add(name)

    primaries = [repo for repo in repositories if repo["role"] == "primary"]
    if len(primaries) != 1:
        raise ValueError("仓库清单必须且只能包含一个 primary")
    if not any(repo["role"] == "sync" for repo in repositories):
        raise ValueError("仓库清单至少包含一个 sync")
    if not primaries[0]["enabled"]:
        raise ValueError("primary 仓库必须启用")
    return repositories


def load_repositories(environ: Mapping[str, str] | None = None) -> list[dict]:
    env = os.environ if environ is None else environ
    raw = env.get("HONGYAN_KB_REPOSITORIES", "").strip()
    if not raw:
        raise ValueError("未配置 HONGYAN_KB_REPOSITORIES 多仓库清单")
    return parse_repositories(raw)


def registry_configured() -> bool:
    return bool(os.environ.get("HONGYAN_KB_REPOSITORIES", "").strip())
