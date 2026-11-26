#!/usr/bin/env python3
"""用 lark-cli 创建「项目注册表」多维表格。

Router 的映射事实源是飞书侧的「项目注册表」多维表格（SPEC §4.2）。
本脚本替你把这张表建出来，并打印出启动 Router 需要的两个参数。

前置条件：
    1. 已安装 lark-cli（npm i -g @larksuite/cli）并完成 config init；
    2. 应用已开通多维表格读写权限。

用法：
    python examples/create_registry_base.py            # 真的建
    python examples/create_registry_base.py --dry-run  # 只打印将要执行的命令

建完把输出的 base_token / table_id 传给 Router：
    python -m feishu_router --registry-app-token <base_token> --registry-table-id <table_id>
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys

REGISTRY_NAME = "项目注册表"
TABLE_NAME = "项目注册表"

#: SPEC §4.2 规定的注册表字段（9 个）
FIELDS = [
    {"type": "text", "name": "project_id"},
    {"type": "text", "name": "display_name"},
    {"type": "text", "name": "space_id"},
    {"type": "text", "name": "base_app_token"},
    {"type": "text", "name": "registry_table_id"},
    {"type": "text", "name": "metric_table_id"},
    {"type": "text", "name": "review_table_id"},
    {"type": "text", "name": "project_chat_id"},
    {
        "type": "select",
        "name": "status",
        "multiple": False,
        "options": [
            {"name": "active", "hue": "Blue"},
            {"name": "archived", "hue": "Gray"},
        ],
    },
]


def find_lark_cli() -> list[str]:
    for name in ("lark-cli.cmd", "lark-cli.exe", "lark-cli"):
        found = shutil.which(name)
        if found:
            return [found]
    raise SystemExit(
        "lark-cli 未找到。请先执行： npm i -g @larksuite/cli"
    )


def run(args: list[str], dry_run: bool) -> dict:
    cmd = find_lark_cli() + args
    if dry_run:
        print("  $ " + " ".join(cmd))
        return {}
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise SystemExit("lark-cli 失败: %s\n%s" % (" ".join(args), proc.stderr.strip()))
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise SystemExit("lark-cli 返回非 JSON: %s" % proc.stdout[:400])
    if isinstance(payload, dict) and payload.get("ok") is False:
        raise SystemExit("lark-cli 返回 ok=false: %s" % json.dumps(payload, ensure_ascii=False)[:400])
    return payload.get("data", payload) if isinstance(payload, dict) else {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="创建项目注册表多维表格")
    parser.add_argument("--name", default=REGISTRY_NAME, help="Base 名称")
    parser.add_argument("--dry-run", action="store_true", help="只打印命令，不真的执行")
    args = parser.parse_args(argv)

    print("[1/2] 创建 Base: %s" % args.name)
    created = run(
        ["base", "+base-create", "--name", args.name, "--time-zone", "Asia/Shanghai"],
        args.dry_run,
    )
    base = created.get("base", created) if created else {}
    base_token = base.get("base_token") or base.get("token") or base.get("app_token") or ""
    if not base_token:
        print("    (dry-run，跳过)")
    else:
        print("    base_token = %s" % base_token)
        print("    url        = %s" % base.get("url", ""))

    print("[2/2] 创建表: %s" % TABLE_NAME)
    table = run(
        [
            "base",
            "+table-create",
            "--base-token",
            base_token or "<base_token>",
            "--name",
            TABLE_NAME,
            "--fields",
            json.dumps(FIELDS, ensure_ascii=False),
        ],
        args.dry_run,
    )
    tbl = table.get("table", table) if table else {}
    table_id = tbl.get("id") or tbl.get("table_id") or tbl.get("token") or ""
    if not table_id:
        print("    (dry-run，跳过)")
    else:
        print("    table_id = %s" % table_id)

    print("")
    print("接下来：")
    print("  1) 在表里填入项目行（至少填 project_id / space_id / base_app_token /")
    print("     registry_table_id / metric_table_id 五列）；")
    print("     base_app_token 必须是解析后的真实 app_token，不是 wiki 链接里的 token。")
    print("  2) 启动 Router：")
    print("     python -m feishu_router \\")
    print("       --registry-app-token %s \\n       --registry-table-id %s" % (base_token, table_id))
    return 0


if __name__ == "__main__":
    sys.exit(main())
