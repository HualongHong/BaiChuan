"""多知识库仓库清单解析与校验（v2：载体化 + 仓库权威）。

v2 变更（见 SPECS/distributed-sync.md WP2）：
- 每仓库声明 carriers: {载体: off|push|pull|both}；缺省时按 v1 旧语义推导
  （全部已注册平台载体 = push）；
- authority: 该仓库作为权威源的载体列表（冲突人工裁决的参考依据）；
- 新增 host 仓库类型：真实主机为 Hub 的形态（本地路径或 file://，全载体）。

role 语义（2026-12 放宽，反馈 ①）：primary 只是「默认导出目标」的标注，
不影响同步行为与权威判定；可缺省（=sync），数量 0 或 1。
默认目标运行时可经 BAICHUAN_KB_DEFAULT_REPO 或 kb_export(repo=...) 显式指定。
"""
from __future__ import annotations

import json
import os
import re
from urllib.parse import urlsplit

from .carriers.base import MODES
from .carriers.registry import known_carriers

ROLES = {"primary", "sync"}
TYPES = {"feishu", "git", "ima", "obsidian", "host", "bitable"}
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def tenant_key_env_name(tenant: str) -> str:
    """按仓库 tenant 派生 access key 环境变量名（SPEC_D59 需求二）。

    如 tenant=proj001 → FEISHU_ROUTER_ACCESS_KEY_PROJ001（大写、- → _）。
    """
    return "FEISHU_ROUTER_ACCESS_KEY_" + tenant.strip().upper().replace("-", "_")


def _default_carriers(role: str) -> tuple[dict, list]:
    """旧清单升级：v1 语义 = kb_entry 单向导出；authority 是纯 v2 语义，
    不在升级时自动推断（权威源只能由用户显式声明 carriers+authority）。"""
    return {"kb_entry": "push"}, []


def _parse_carriers(raw: object, name: str, role: str) -> tuple[dict, list]:
    if raw is None:
        return _default_carriers(role)
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"仓库 {name} 的 carriers 必须是非空对象")
    carriers: dict[str, str] = {}
    authority: list[str] = []
    for carrier, mode in raw.items():
        carrier = str(carrier).strip()
        mode = str(mode).strip()
        if carrier not in known_carriers():
            raise ValueError(f"仓库 {name} 声明了未注册载体: {carrier}")
        if mode not in MODES:
            raise ValueError(f"仓库 {name} 的载体 {carrier} mode 必须是 {MODES} 之一")
        if mode != "off":
            carriers[carrier] = mode
    return carriers, authority


def parse_repositories(raw: str | list[dict]) -> list[dict]:
    """校验清单，要求一个主库、至少一个同步库，且名称唯一。"""
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValueError(f"BAICHUAN_KB_REPOSITORIES 不是合法 JSON: {e.msg}") from e
    else:
        data = raw
    if not isinstance(data, list) or not data:
        raise ValueError("BAICHUAN_KB_REPOSITORIES 必须是非空 JSON 数组")

    repositories: list[dict] = []
    names: set[str] = set()
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(f"仓库第 {index + 1} 项必须是 JSON 对象")
        repo = dict(item)
        name = str(repo.get("name", "")).strip()
        role = str(repo.get("role", "")).strip() or "sync"  # 可缺省，缺省视作 sync
        repo_type = str(repo.get("type", "")).strip()
        if not _NAME_RE.fullmatch(name):
            raise ValueError(f"仓库名称非法: {name!r}")
        if name in names:
            raise ValueError(f"仓库名称重复: {name}")
        if role not in ROLES:
            raise ValueError(f"仓库 {name} 的 role 必须是 primary 或 sync")
        if repo_type not in TYPES:
            raise ValueError(f"仓库 {name} 的 type 必须是 {sorted(TYPES)} 之一")
        enabled = repo.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError(f"仓库 {name} 的 enabled 必须是布尔值")

        url = str(repo.get("url", "")).strip()
        if url.startswith(("http://", "https://")):
            parsed = urlsplit(url)
            if parsed.username is not None or parsed.password is not None:
                raise ValueError(f"仓库 {name} 的 URL 不得包含用户名或密码")
            if repo_type in ("feishu", "bitable"):
                # 反馈 ②：url 曾被复用为 router 端点，按文档填知识库地址会把飞书
                # 通道打断且报错误导。端点只认 FEISHU_ROUTER_ENDPOINT。
                path = parsed.path.rstrip("/")
                if path.endswith(("/mcp", "/sse")) or parsed.port is not None:
                    raise ValueError(
                        f"{repo_type} 仓库 {name} 的 url 形如 router 端点："
                        f"端点请用 FEISHU_ROUTER_ENDPOINT 环境变量；"
                        f"url 只作知识库地址记录（飞书 wiki 链接）或留空")
        space_id = str(repo.get("space_id", "")).strip()
        vault = str(repo.get("vault", "")).strip()
        managed_dir = str(repo.get("managed_dir", "Baichuan")).strip() or "Baichuan"
        if repo_type in ("feishu", "bitable") and not str(repo.get("project_id", "")).strip():
            raise ValueError(f"{repo_type} 仓库 {name} 缺少 project_id（router 项目标识）")
        if repo_type == "git" and not url:
            raise ValueError(f"Git 仓库 {name} 缺少 url")
        if repo_type == "ima" and not (repo.get("outbox") or url):
            raise ValueError(f"ima 仓库 {name} 缺少 outbox 或 url")
        if repo_type == "obsidian" and not (vault or url):
            raise ValueError(f"Obsidian 仓库 {name} 缺少 vault 或 url")
        if repo_type == "host" and not (url or vault):
            raise ValueError(f"host 仓库 {name} 缺少 url（本地路径或 file:// 路径）")

        carriers, carriers_authority = _parse_carriers(repo.get("carriers"), name, role)
        carriers_explicit = "carriers" in repo and isinstance(repo.get("carriers"), dict)
        authority = repo.get("authority")
        if authority is None:
            authority = carriers_authority
        if not isinstance(authority, list) or not all(isinstance(a, str) for a in authority):
            raise ValueError(f"仓库 {name} 的 authority 必须是载体名字符串数组")
        unknown_auth = [a for a in authority if a not in known_carriers()]
        if unknown_auth:
            raise ValueError(f"仓库 {name} 的 authority 含未注册载体: {unknown_auth}")
        not_both = [a for a in authority if carriers.get(a) != "both"]
        if not_both:
            raise ValueError(
                f"仓库 {name} 的 authority 载体必须声明为 both（实际: "
                f"{ {a: carriers.get(a, 'off') for a in not_both} }）")

        repo.update({"name": name, "role": role, "type": repo_type,
                     "space_id": space_id, "url": url, "enabled": enabled,
                     "vault": vault, "managed_dir": managed_dir,
                     "carriers": carriers, "authority": authority,
                     "carriers_explicit": carriers_explicit,
                     "project_id": str(repo.get("project_id", "")).strip()})
        domains_decl = repo.get("domains")
        if domains_decl is not None:
            if (not isinstance(domains_decl, list) or not domains_decl
                    or not all(isinstance(d, str) and d.strip() for d in domains_decl)):
                raise ValueError(f"仓库 {name} 的 domains 必须是非空字符串数组")
            repo["domains"] = sorted({d.strip() for d in domains_decl})
        # 新-A：飞书应用（tenant）声明。本阶段仅解析登记，阶段 3 router 多身份接线消费。
        tenant = repo.get("tenant")
        if tenant is not None:
            tenant = str(tenant).strip()
            if not _NAME_RE.fullmatch(tenant):
                raise ValueError(f"仓库 {name} 的 tenant 标识非法: {tenant!r}")
            repo["tenant"] = tenant
        repositories.append(repo)
        names.add(name)

    primaries = [repo for repo in repositories if repo["role"] == "primary"]
    if len(primaries) > 1:
        raise ValueError("仓库清单只能包含一个 primary")
    if not any(repo["role"] == "sync" for repo in repositories):
        raise ValueError("仓库清单至少包含一个 sync")
    if primaries and not primaries[0]["enabled"]:
        raise ValueError("声明了 primary 则必须启用")
    return repositories


def load_repositories(environ=None) -> list[dict]:
    env = os.environ if environ is None else environ
    raw = env.get("BAICHUAN_KB_REPOSITORIES", "").strip()
    if not raw:
        raise ValueError("未配置 BAICHUAN_KB_REPOSITORIES 多仓库清单")
    repositories = parse_repositories(raw)
    # SPEC v2.2：声明飞书仓库即走 router 子集，调用方密钥必须在位
    # （app 凭据只存在于 router 进程，baichuan 侧不再持有）。
    # SPEC_D59 需求二：声明了 tenant 的仓库按租户 key 校验——缺 key 即报错，
    # 不回退全局 key（硬边界：不得静默用 default 身份操作分支项目）。
    for repo in repositories:
        if not (repo["enabled"] and repo["type"] in ("feishu", "bitable")):
            continue
        tenant = str(repo.get("tenant") or "").strip()
        if tenant:
            env_name = tenant_key_env_name(tenant)
            if not env.get(env_name, "").strip():
                raise ValueError(
                    f"仓库 {repo['name']} 声明了 tenant={tenant}：请配置 {env_name}"
                    f"（该分支 bot 的 router access key；按 SPEC_D59 不回退全局 key）"
                )
        elif not env.get("FEISHU_ROUTER_ACCESS_KEY", "").strip():
            raise ValueError(
                "清单含未声明 tenant 的 feishu/bitable 仓库：请配置"
                " FEISHU_ROUTER_ACCESS_KEY（router ACL 身份；app 凭据不进入本进程）"
            )
    return repositories


def registry_configured() -> bool:
    return bool(os.environ.get("BAICHUAN_KB_REPOSITORIES", "").strip())
