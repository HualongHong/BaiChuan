#!/usr/bin/env python3
"""百川侧飞书实机联调最小检查（默认只读）。

步骤：
  1. 用 FEISHU_APP_ID / FEISHU_APP_SECRET 换取 tenant_access_token（auth 连通性）；
  2. 若解析到 space_id（--space-id > FEISHU_SPACE_ID > kb-config.yaml 的
     feishu.knowledge_space_id），列举 wiki 空间根节点并计数（读权限）。

输出 LIVE-OK / LIVE-SKIP / LIVE-FAIL 行；token 与 secret 绝不打印。
退出码：0 = 全部通过（跳过视为通过）；1 = 存在失败。

典型用法（凭据由 scripts/live_inject.py 经管道注入，不落盘）：
    <JSON 管道> | python3 scripts/live_inject.py -- python3 scripts/live_check.py
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

sys.path.insert(0, str(REPO_ROOT / "scripts"))
from feishu_admin import FeishuClient, FeishuError  # noqa: E402


def _space_id(arg: str) -> str:
    if arg:
        return arg
    env = os.environ.get("FEISHU_SPACE_ID", "")
    if env:
        return env
    try:
        from baichuan.config import load_config

        cfg = load_config(REPO_ROOT)
        return str((cfg.get("feishu") or {}).get("knowledge_space_id") or "")
    except Exception:
        return ""


def main() -> int:
    ap = argparse.ArgumentParser(description="百川侧飞书实机联调最小检查（只读）")
    ap.add_argument("--space-id", default="", help="wiki 空间 id（默认取环境变量/配置文件）")
    ap.add_argument("--base-url", default="", help="API 根（默认 FEISHU_BASE_URL 或官方域名）")
    args = ap.parse_args()

    client = FeishuClient(base=args.base_url or None)

    try:
        client.tenant_token()
    except FeishuError as e:
        print(f"LIVE-FAIL 1/2 auth: {e}")
        return 1
    print("LIVE-OK 1/2 auth tenant_access_token")

    sid = _space_id(args.space_id)
    if not sid:
        print("LIVE-SKIP 2/2 wiki (未提供 space_id)")
        return 0
    try:
        nodes = client.wiki_list_nodes(sid)
    except FeishuError as e:
        print(f"LIVE-FAIL 2/2 wiki: {e}")
        return 1
    print(f"LIVE-OK 2/2 wiki nodes={len(nodes)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
