r"""从**活的** MCP Server 内省出工具契约，冻结成机器可读文件。

用法（PowerShell）：
  $env:ROUTER_REPO='<仓库根>'
  & '<仓库根>\.venv\Scripts\python.exe' feishu_bridge\scripts\dump_tools.py

输出：feishu_bridge/contract/tools.generated.json
契约的权威副本是 contract/tools.v2.1.json；本脚本是它的**再生器**，
用来在 feishu_router 变化时发现漂移（tests/test_conformance.py 会比对）。
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
from pathlib import Path

ROUTER = Path(os.environ.get("ROUTER_REPO", "")).resolve()
if not ROUTER.is_dir():
    sys.stderr.write("ROUTER_REPO 未设置或不是目录\n")
    raise SystemExit(2)
sys.path.insert(0, str(ROUTER))

from feishu_router.config import RouterConfig  # noqa: E402
from feishu_router.logs import StructuredLogger  # noqa: E402
from feishu_router.tools import build_server  # noqa: E402


class _StubService:
    """build_server 只在闭包内引用 service，构建期不碰它的任何属性。"""

    acl = None


async def _list_tools(mcp):
    for attr in ("list_tools", "_list_tools"):
        fn = getattr(mcp, attr, None)
        if fn is None:
            continue
        try:
            result = fn()
            if asyncio.iscoroutine(result):
                result = await result
            return result
        except Exception:
            continue
    manager = getattr(mcp, "_tool_manager", None)
    if manager is not None:
        return manager.list_tools()
    raise RuntimeError("找不到列出工具的入口")


async def main() -> int:
    config = RouterConfig(app_id="cli_x", app_secret="placeholder", transport="stdio")
    logger = StructuredLogger(stream=io.StringIO(), level="INFO")
    mcp = build_server(_StubService(), config, logger)
    tools = await _list_tools(mcp)

    out = []
    for t in tools:
        schema = getattr(t, "inputSchema", None) or getattr(t, "input_schema", None) or {}
        out.append(
            {
                "name": t.name,
                "description": getattr(t, "description", "") or "",
                "inputSchema": schema,
            }
        )
    out.sort(key=lambda x: x["name"])

    target = Path(__file__).resolve().parents[1] / "contract" / "tools.generated.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {"contract_version": "v2.1", "tools": out}, ensure_ascii=False, indent=2
        )
        + "\n",
        encoding="utf-8",
    )
    print("tools:", len(out))
    for item in out:
        props = sorted((item["inputSchema"].get("properties") or {}).keys())
        print("  %-24s %s" % (item["name"], props))
    print("->", target)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
