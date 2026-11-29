"""从活的百川 MCP server 内省工具面，冻结/校验 tools.json。

用法：
  python3 -m baichuan.contract.dump_tools            # 再生产物 → tools.generated.json，并 diff 冻结文件
  python3 -m baichuan.contract.dump_tools --freeze   # 首次冻结：写 tools.json 与 tools.generated.json
  python3 -m baichuan.contract.dump_tools --stdout   # 只打印内省结果（JSON）

退出码：0 = 无漂移；1 = 漂移或错误。
"""
from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import sys
import tempfile
from pathlib import Path

from baichuan.contract import CONTRACT_DIR, CONTRACT_VERSION
from baichuan.contract.fixtures import build_workspace, load_servers

FROZEN = CONTRACT_DIR / "tools.json"
GENERATED = CONTRACT_DIR / "tools.generated.json"


async def _list_tools(mcp) -> list[dict]:
    tools = await mcp.list_tools()
    out = []
    for t in tools:
        schema = getattr(t, "inputSchema", None) or getattr(t, "input_schema", None) or {}
        # Python 3.14 起编译器会预先 dedent docstring，旧版本保留缩进；
        # cleandoc 归一化后冻结契约才跨版本稳定（幂等）。
        out.append({
            "name": t.name,
            "description": inspect.cleandoc(getattr(t, "description", "") or ""),
            "inputSchema": schema,
        })
    out.sort(key=lambda x: x["name"])
    return out


def introspect() -> dict:
    with tempfile.TemporaryDirectory(prefix="baichuan-contract-") as tmp:
        ws = build_workspace(Path(tmp))
        servers = load_servers(ws)
        tools: list[dict] = []
        for name in ("kb-steward", "kb-feedback"):
            tools.extend(asyncio.run(_list_tools(servers[name].mcp)))
    return {"contract_version": CONTRACT_VERSION, "servers": ["kb-feedback", "kb-steward"], "tools": tools}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--freeze", action="store_true", help="写冻结文件 tools.json（首次）")
    ap.add_argument("--stdout", action="store_true", help="内省结果打印到 stdout")
    args = ap.parse_args(argv)

    data = introspect()
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"

    if args.stdout:
        sys.stdout.write(text)
        return 0

    GENERATED.write_text(text, encoding="utf-8")
    if args.freeze or not FROZEN.exists():
        FROZEN.write_text(text, encoding="utf-8")
        print("frozen ->", FROZEN)
    if FROZEN.read_text(encoding="utf-8") != text:
        print("DRIFT: tools 内省结果与冻结文件不一致，请 review 后 --freeze", file=sys.stderr)
        return 1
    print("tools:", len(data["tools"]), "no drift")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
