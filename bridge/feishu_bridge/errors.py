"""错误码与错误信封（契约 v2.1）。

错误码集合固定为 8 个，来自 feishu_router 的 errors.py；**冻结在契约里**，
插件侧实现必须逐一对应，不得增删。
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

PROJECT_NOT_FOUND = "PROJECT_NOT_FOUND"
PROJECT_ARCHIVED = "PROJECT_ARCHIVED"
BINDING_CONFLICT = "BINDING_CONFLICT"
INVALID_STATUS = "INVALID_STATUS"
ANCHOR_VALIDATION_FAILED = "ANCHOR_VALIDATION_FAILED"
REGISTRY_UNAVAILABLE = "REGISTRY_UNAVAILABLE"
DB_ERROR = "DB_ERROR"
ACCESS_DENIED = "ACCESS_DENIED"

ERROR_CODES = (
    PROJECT_NOT_FOUND,
    PROJECT_ARCHIVED,
    BINDING_CONFLICT,
    INVALID_STATUS,
    ANCHOR_VALIDATION_FAILED,
    REGISTRY_UNAVAILABLE,
    DB_ERROR,
    ACCESS_DENIED,
)


def is_error_code(code: str) -> bool:
    return code in ERROR_CODES


class RouterCallError(Exception):
    """一次失败的工具调用。

    契约规定**所有失败都以信封返回**（ok=false + error.code），
    不抛异常给调用方；本异常只在调用方显式要求「遇错即抛」时产生。
    """

    def __init__(self, code: str, message: str = "", payload: Optional[Mapping[str, Any]] = None):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message
        self.payload: Dict[str, Any] = dict(payload or {})


class ContractViolation(ValueError):
    """返回体不符合契约（结构对不上、错误码不在集合内等）。"""
