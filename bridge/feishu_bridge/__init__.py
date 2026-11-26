"""feishu_bridge —— 飞书对接的预留接口层。

三块内容：

1. **契约**（contract/*.json）：9 个工具、8 个错误码、身份模型、事件语义、
   配置项、golden 基线。纯数据，不依赖任何实现，router 删掉也照样有效。
2. **接缝**（protocol.py）：Identity / EventSource / EventSink / ToolExecutor /
   RouterBackend / DataPlane 六个 Protocol，插件按需替换。
3. **客户端**（client.py）：把 Protocol 调用转成 MCP 工具调用的适配器，
   供「插件当 MCP 客户端」这条路线直接使用。
"""

from .contract import (
    CONTRACT_VERSION,
    TOOL_NAMES,
    assert_tool_set,
    load_config,
    load_errors,
    load_events,
    load_golden_cases,
    load_identity,
    load_tools,
    tool_names,
    validate_envelope,
)
from .errors import (
    ACCESS_DENIED,
    ANCHOR_VALIDATION_FAILED,
    BINDING_CONFLICT,
    DB_ERROR,
    ERROR_CODES,
    INVALID_STATUS,
    PROJECT_ARCHIVED,
    PROJECT_NOT_FOUND,
    REGISTRY_UNAVAILABLE,
    ContractViolation,
    RouterCallError,
)
from .types import (
    Envelope,
    ErrorInfo,
    InboundEvent,
    Principal,
    ProjectSummary,
    RouteResult,
    TableRef,
)

__all__ = [
    "ACCESS_DENIED",
    "ANCHOR_VALIDATION_FAILED",
    "BINDING_CONFLICT",
    "CONTRACT_VERSION",
    "ContractViolation",
    "DB_ERROR",
    "ERROR_CODES",
    "Envelope",
    "ErrorInfo",
    "INVALID_STATUS",
    "InboundEvent",
    "PRINCIPAL",
    "PROJECT_ARCHIVED",
    "PROJECT_NOT_FOUND",
    "Principal",
    "ProjectSummary",
    "REGISTRY_UNAVAILABLE",
    "RouteResult",
    "RouterCallError",
    "TOOL_NAMES",
    "TableRef",
    "assert_tool_set",
    "load_config",
    "load_errors",
    "load_events",
    "load_golden_cases",
    "load_identity",
    "load_tools",
    "tool_names",
    "validate_envelope",
]
