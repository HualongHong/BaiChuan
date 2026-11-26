"""pytest 配置：把包目录放进 sys.path，并自动定位 router 源码。

router 不在时，契约一致性测试会 skip（不是 fail）——
插件仓里只留契约与接缝层也能跑测试。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PKG_PARENT = ROOT
if str(PKG_PARENT) not in sys.path:
    sys.path.insert(0, str(PKG_PARENT))

SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _detect_router() -> str:
    env = os.environ.get("ROUTER_REPO")
    if env:
        return str(Path(env).resolve())
    for candidate in (
        ROOT.parent / "tools" / "feishu_router",
        ROOT.parent / "routers" / "feishu_router",
        ROOT / "feishu_router",
    ):
        if candidate.is_dir():
            return str(candidate.resolve())
    return ""


os.environ.setdefault("ROUTER_REPO", _detect_router())
