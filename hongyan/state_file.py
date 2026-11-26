"""JSON 状态文件的原子写入（零包内依赖，供 feedback 与 carriers 共用）。"""
from __future__ import annotations

import json
import os
from pathlib import Path


def write_json_atomic(path: Path, data: dict) -> None:
    """原子写 JSON：同目录临时文件 + os.replace。

    中断/并发下不会产生半截状态文件（读侧要么看到旧值、要么看到新值）；
    崩溃残留的 *.tmp 无副作用，load 时忽略。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)
