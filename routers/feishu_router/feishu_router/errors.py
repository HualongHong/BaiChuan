"""SPEC 错误信封。

失败一律返回结构化错误，不把异常抛给调用方。
错误码集合固定：v2.0 的 7 个 + SPEC v2.1 增补的 ACCESS_DENIED，共 8 个。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

PROJECT_NOT_FOUND = "PROJECT_NOT_FOUND"
PROJECT_ARCHIVED = "PROJECT_ARCHIVED"
BINDING_CONFLICT = "BINDING_CONFLICT"
INVALID_STATUS = "INVALID_STATUS"
ANCHOR_VALIDATION_FAILED = "ANCHOR_VALIDATION_FAILED"
REGISTRY_UNAVAILABLE = "REGISTRY_UNAVAILABLE"
DB_ERROR = "DB_ERROR"
#: SPEC v2.1 增补：第 8 个错误码。越权与"不存在"必须不可区分。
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


class RouterError(Exception):
    """带 SPEC 错误码的内部异常，由 service 层翻译成错误信封。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ConfigError(Exception):
    """启动期配置错误：依赖版本不符、缺 app_id/app_secret 等。"""


def ok(data: Optional[Any] = None) -> Dict[str, Any]:
    return {"ok": True, "data": data if data is not None else {}}


def fail(code: str, message: str) -> Dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}
