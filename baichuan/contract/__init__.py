"""契约层：百川工具面、错误语义、配置项与 golden 基线的冻结与加载。

纪律（对齐 bridge/contract）：
- 契约是纯数据（JSON），不依赖任何运行时状态；
- 权威副本由再生器（dump_tools.py / dump_golden.py）再生产并 diff 发现漂移；
- 契约文件不得包含真实 ID（cli_/oc_/fb_ 随机值）或本机绝对路径。
"""
from __future__ import annotations

import json
from pathlib import Path

CONTRACT_VERSION = "v1.0"
CONTRACT_DIR = Path(__file__).resolve().parent
CASES_DIR = CONTRACT_DIR / "cases"


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_tools() -> dict:
    return load_json(CONTRACT_DIR / "tools.json")


def load_errors() -> dict:
    return load_json(CONTRACT_DIR / "errors.json")


def load_config_contract() -> dict:
    return load_json(CONTRACT_DIR / "config.json")


def load_golden() -> dict:
    return load_json(CASES_DIR / "golden.json")
