"""运行期配置。

严格按 SPEC §9 的启动参数：

    --app-id                  飞书应用 App ID（必填，或环境变量 FEISHU_APP_ID）
    --app-secret              飞书应用 App Secret（必填，或环境变量 FEISHU_APP_SECRET）
    --db-path                 SQLite 路径（默认 ./router.db）
    --transport               stdio | http（默认 stdio）
    --http-host               Streamable HTTP 监听地址（默认 127.0.0.1）
    --http-port               Streamable HTTP 端口（默认 8765）
    --group-policy            mention | open（默认 mention）
    --registry-app-token      项目注册表所在多维表格的 app_token（必填，或环境变量
                              FEISHU_ROUTER_REGISTRY_APP_TOKEN）
    --registry-table-id       项目注册表的 table_id（必填，或环境变量
                              FEISHU_ROUTER_REGISTRY_TABLE_ID）
    --registry-sync-interval  注册表同步间隔秒数（默认 300）
    --anchor-cache-ttl        锚点校验结果缓存秒数（默认 60）
    --log-level               DEBUG | INFO | WARNING（默认 INFO）

SPEC v2.1 增补新增三个：

    --access-key              stdio 会话级身份（推荐改用环境变量 FEISHU_ROUTER_ACCESS_KEY）
    --access-policy-file      ACL JSON 文件路径，启动时幂等导入 access_policy
    --read-only               一键关闭全部写工具

环境变量：v2.0 的 FEISHU_APP_ID / FEISHU_APP_SECRET，加上 v2.1 的
FEISHU_ROUTER_ACCESS_KEY；registry 两个参数支持环境变量是为了让启动命令可以不
含任何标识符（argv 对本机所有用户可见，联调注入时会被 live_inject 拒绝）。
"""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

from .errors import ConfigError

LARK_OAPI_MIN = (1, 7, 3)
MCP_MIN = (1, 28)
MCP_MAX = (2, 0)  # 排他

DEFAULT_DB_PATH = Path("./router.db")
DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 8765
DEFAULT_GROUP_POLICY = "mention"
DEFAULT_SYNC_INTERVAL = 300
DEFAULT_ANCHOR_TTL = 60
DEFAULT_LOG_LEVEL = "INFO"

TRANSPORTS = ("stdio", "http")
GROUP_POLICIES = ("mention", "open")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def version_tuple(raw: str):
    parts = []
    for chunk in str(raw).split("."):
        digits = ""
        for ch in chunk:
            if ch.isdigit():
                digits += ch
            else:
                break
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def check_dependency_versions() -> dict:
    """启动时校验依赖版本；不满足 SPEC 约束直接拒绝启动。"""
    import importlib.metadata as md

    found = {}
    try:
        lark_version = md.version("lark-oapi")
    except md.PackageNotFoundError:
        raise ConfigError(
            "缺少依赖 lark-oapi>=1.7.3：请执行 pip install \"lark-oapi>=1.7.3\""
        )
    if version_tuple(lark_version) < LARK_OAPI_MIN:
        raise ConfigError(
            "lark-oapi %s 低于 SPEC 要求的 >=1.7.3，拒绝启动" % lark_version
        )
    found["lark-oapi"] = lark_version

    try:
        mcp_version = md.version("mcp")
    except md.PackageNotFoundError:
        raise ConfigError('缺少依赖 mcp>=1.28,<2：请执行 pip install "mcp>=1.28,<2"')
    if not (MCP_MIN <= version_tuple(mcp_version) < MCP_MAX):
        raise ConfigError(
            "mcp %s 不在 SPEC 要求的 >=1.28,<2 区间，拒绝启动" % mcp_version
        )
    found["mcp"] = mcp_version
    return found


@dataclass
class RouterConfig:
    app_id: str = ""
    app_secret: str = ""
    db_path: Path = DEFAULT_DB_PATH
    transport: str = "stdio"
    http_host: str = DEFAULT_HTTP_HOST
    http_port: int = DEFAULT_HTTP_PORT
    group_policy: str = DEFAULT_GROUP_POLICY
    registry_app_token: str = ""
    registry_table_id: str = ""
    registry_sync_interval: int = DEFAULT_SYNC_INTERVAL
    anchor_cache_ttl: int = DEFAULT_ANCHOR_TTL
    log_level: str = DEFAULT_LOG_LEVEL
    # --- SPEC v2.1 增补 ---
    access_key: str = ""
    access_policy_file: str = ""
    read_only: bool = False
    # --- SPEC v2.3 增补 ---
    tenants_file: str = ""
    people_file: str = ""

    def require(self) -> None:
        missing = []
        if not self.app_id:
            missing.append("app_id（--app-id / FEISHU_APP_ID）")
        if not self.app_secret:
            missing.append("app_secret（--app-secret / FEISHU_APP_SECRET）")
        if not self.registry_app_token:
            missing.append("registry_app_token（--registry-app-token）")
        if not self.registry_table_id:
            missing.append("registry_table_id（--registry-table-id）")
        if missing:
            raise ConfigError("缺少必需参数：%s" % "；".join(missing))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="feishu_router",
        description="Feishu Project Router MCP Server（v2.1）",
    )
    parser.add_argument("--app-id", default=None, help="飞书应用 App ID")
    parser.add_argument("--app-secret", default=None, help="飞书应用 App Secret")
    parser.add_argument("--db-path", default=None, help="SQLite 路径（默认 ./router.db）")
    parser.add_argument("--transport", choices=list(TRANSPORTS), default=None)
    parser.add_argument("--http-host", default=None, help="HTTP 监听地址（默认 127.0.0.1）")
    parser.add_argument("--http-port", type=int, default=None, help="HTTP 端口（默认 8765）")
    parser.add_argument("--group-policy", choices=list(GROUP_POLICIES), default=None)
    parser.add_argument("--registry-app-token", default=None, help="项目注册表 app_token")
    parser.add_argument("--registry-table-id", default=None, help="项目注册表 table_id")
    parser.add_argument(
        "--registry-sync-interval", type=int, default=None, help="注册表同步间隔秒数（默认 300）"
    )
    parser.add_argument(
        "--anchor-cache-ttl", type=int, default=None, help="锚点校验缓存秒数（默认 60）"
    )
    parser.add_argument("--log-level", choices=list(LOG_LEVELS), default=None)
    # --- SPEC v2.1 增补 ---
    parser.add_argument(
        "--access-key",
        default=None,
        help="stdio 会话级身份；推荐改用环境变量 FEISHU_ROUTER_ACCESS_KEY（不落进程列表）",
    )
    parser.add_argument(
        "--access-policy-file",
        default=None,
        help="ACL JSON 文件路径，启动时幂等导入 access_policy",
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        default=False,
        help="一键关闭全部写工具",
    )
    # --- SPEC v2.3 增补 ---
    parser.add_argument(
        "--tenants-file",
        default=None,
        help="多身份 JSON 文件路径（tenant 凭据表，启动时幂等导入）",
    )
    parser.add_argument(
        "--people-file",
        default=None,
        help="sender 白名单 JSON 文件路径（D3，启动时幂等导入）",
    )
    return parser


def config_from_args(argv: Optional[Sequence[str]] = None) -> RouterConfig:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    env = os.environ

    def pick(cli_value, env_key, default):
        if cli_value:
            return cli_value
        if env_key:
            from_env = env.get(env_key)
            if from_env:
                return from_env
        return default

    db_raw = pick(args.db_path, None, str(DEFAULT_DB_PATH))
    return RouterConfig(
        app_id=pick(args.app_id, "FEISHU_APP_ID", ""),
        app_secret=pick(args.app_secret, "FEISHU_APP_SECRET", ""),
        db_path=Path(db_raw).expanduser(),
        transport=pick(args.transport, None, "stdio"),
        http_host=pick(args.http_host, None, DEFAULT_HTTP_HOST),
        http_port=int(pick(args.http_port, None, DEFAULT_HTTP_PORT)),
        group_policy=pick(args.group_policy, None, DEFAULT_GROUP_POLICY),
        registry_app_token=pick(args.registry_app_token,
                                "FEISHU_ROUTER_REGISTRY_APP_TOKEN", ""),
        registry_table_id=pick(args.registry_table_id,
                               "FEISHU_ROUTER_REGISTRY_TABLE_ID", ""),
        registry_sync_interval=int(
            pick(args.registry_sync_interval, None, DEFAULT_SYNC_INTERVAL)
        ),
        anchor_cache_ttl=int(pick(args.anchor_cache_ttl, None, DEFAULT_ANCHOR_TTL)),
        log_level=str(pick(args.log_level, None, DEFAULT_LOG_LEVEL)).upper(),
        # --- SPEC v2.1 增补 ---
        access_key=str(pick(args.access_key, "FEISHU_ROUTER_ACCESS_KEY", "")),
        access_policy_file=str(pick(args.access_policy_file, None, "")),
        read_only=bool(args.read_only),
        # --- SPEC v2.3 增补 ---
        tenants_file=str(pick(args.tenants_file, "FEISHU_ROUTER_TENANTS_FILE", "")),
        people_file=str(pick(args.people_file, "FEISHU_ROUTER_PEOPLE_FILE", "")),
    )
