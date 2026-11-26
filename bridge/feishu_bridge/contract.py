"""契约加载与校验。

契约文件是**纯 JSON**，放在 contract/ 下，插件与 router 共用一份。
本模块只依赖标准库——可以直接塞进任何插件仓。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from .errors import ContractViolation

CONTRACT_VERSION = "v2.1"

#: 契约里约定的 9 个工具名
TOOL_NAMES: Tuple[str, ...] = (
    "resolve_route",
    "get_pending_messages",
    "bind_chat_to_project",
    "update_message_status",
    "list_projects",
    "get_project_by_chat",
    "list_records",
    "append_record",
    "update_record",
)


def contract_dir() -> Path:
    """契约目录：包内 contract/（源码树）。"""
    candidate = Path(__file__).resolve().parent.parent / "contract"
    if candidate.is_dir():
        return candidate
    raise ContractViolation("找不到契约目录：%s" % candidate)


def _load(name: str) -> Dict[str, Any]:
    path = contract_dir() / name
    if not path.is_file():
        raise ContractViolation("契约文件缺失：%s" % path)
    return json.loads(path.read_text(encoding="utf-8"))


def load_tools() -> Dict[str, Any]:
    """9 个工具的完整契约（名称 / 描述 / 入参 JSON Schema）。"""
    return _load("tools.v2.1.json")


def tool_names() -> Tuple[str, ...]:
    return tuple(t["name"] for t in load_tools()["tools"])


def load_errors() -> Dict[str, Any]:
    return _load("errors.v2.1.json")


def load_identity() -> Dict[str, Any]:
    return _load("identity.v2.1.json")


def load_events() -> Dict[str, Any]:
    return _load("events.v2.1.json")


def load_config() -> Dict[str, Any]:
    return _load("config.v2.1.json")


def load_golden_cases() -> List[Dict[str, Any]]:
    path = contract_dir() / "cases" / "golden.v2.1.json"
    if not path.is_file():
        raise ContractViolation("golden 基线缺失：%s" % path)
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


def validate_envelope(payload: Mapping[str, Any]) -> None:
    """校验一个返回体是否符合契约；不符合抛 ContractViolation。"""
    from .errors import ERROR_CODES

    if not isinstance(payload, Mapping):
        raise ContractViolation("返回体不是对象")
    if "ok" not in payload:
        raise ContractViolation("返回体缺少 ok 字段")
    if payload.get("ok"):
        return
    error = payload.get("error")
    if not isinstance(error, Mapping):
        raise ContractViolation("失败返回体缺少 error 对象")
    code = str(error.get("code") or "")
    if code not in ERROR_CODES:
        raise ContractViolation("错误码不在契约集合内：%r" % code)
    if "message" not in error:
        raise ContractViolation("错误信封缺少 message")


def assert_tool_set(names: Sequence[str]) -> None:
    """确认某实现暴露的工具集合与契约一致。"""
    missing = sorted(set(TOOL_NAMES) - set(names))
    extra = sorted(set(names) - set(TOOL_NAMES))
    if missing or extra:
        raise ContractViolation(
            "工具集合与契约不符：缺 %s / 多 %s" % (missing, extra)
        )
