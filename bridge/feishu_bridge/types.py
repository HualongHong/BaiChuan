"""契约里的领域类型。

设计原则：**客户端侧只依赖这里的类型**，不依赖 router 的内部类，
这样 router 被彻底清除后，插件这一侧不需要改代码。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .errors import ContractViolation, RouterCallError


@dataclass(frozen=True)
class ErrorInfo:
    code: str
    message: str = ""


@dataclass
class Envelope:
    """工具返回信封。

    成功：ok=true，业务字段**平铺**在顶层。
    失败：ok=false，error={code, message}。
    """

    payload: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, payload: Any) -> "Envelope":
        if not isinstance(payload, Mapping):
            raise ContractViolation("返回体不是对象：%r" % type(payload).__name__)
        if "ok" not in payload:
            raise ContractViolation("返回体缺少 ok 字段：%r" % (dict(payload),))
        return cls(payload=dict(payload))

    @property
    def ok(self) -> bool:
        return bool(self.payload.get("ok"))

    @property
    def error(self) -> Optional[ErrorInfo]:
        raw = self.payload.get("error")
        if not isinstance(raw, Mapping):
            return None
        return ErrorInfo(code=str(raw.get("code") or ""), message=str(raw.get("message") or ""))

    @property
    def data(self) -> Dict[str, Any]:
        """成功时的业务字段（去掉 ok / error 两键）。"""
        return {k: v for k, v in self.payload.items() if k not in ("ok", "error")}

    def raise_for_status(self) -> Dict[str, Any]:
        """失败就抛 RouterCallError；成功返回业务字段。"""
        if self.ok:
            return self.data
        err = self.error
        raise RouterCallError(
            err.code if err else "DB_ERROR",
            err.message if err else "未知错误",
            self.payload,
        )


@dataclass(frozen=True)
class Principal:
    """调用方身份（ACL 的输入）。

    字段与 router 的 Principal 对齐，但**独立定义**——router 删掉后本类型仍有效。
    """

    key_id: str = ""
    tenant_id: str = "default"
    projects: Sequence[str] = ()
    read_roles: Sequence[str] = ()
    write_roles: Sequence[str] = ()
    field_allow: Optional[Mapping[str, Sequence[str]]] = None
    source: str = ""


@dataclass(frozen=True)
class InboundEvent:
    """标准化后的入站消息事件。

    router 内部是「回调 -> 入队」，插件接管后要保持同样的判定与去重语义，
    所以这里把事件形状固定下来。
    """

    message_id: str
    chat_id: str
    chat_type: str = ""
    message_type: str = ""
    content: str = ""
    sender_open_id: str = ""
    mentioned: bool = False
    project_id: Optional[str] = None


@dataclass(frozen=True)
class ProjectSummary:
    """项目摘要——**不含任何资源标识**（base_app_token / table_id）。"""

    project_id: str
    display_name: str = ""
    status: str = "active"
    synced_at: str = ""


@dataclass(frozen=True)
class TableRef:
    """语义表的不透明句柄。"""

    role: str
    ref: str


@dataclass
class RouteResult:
    """resolve_route 的成功返回。"""

    project_id: str
    display_name: str = ""
    space_id: str = ""
    chat_id: Optional[str] = None
    capabilities: List[str] = field(default_factory=list)
    tables: Dict[str, Optional[TableRef]] = field(default_factory=dict)
    resolved_at: str = ""
