"""接缝抽象（Protocol）。

这一层是「预留接口」的**主体**：把 router 拆成若干可替换的接缝，
插件可以按需替换其中任意一个，其余保持不动。

五个接缝：

- IdentityProvider：把宿主上下文解析成 Principal
- EventSource / EventSink：订阅飞书事件并投递标准化事件
- ToolExecutor：按工具名 + 参数执行，返回原始信封
- RouterBackend：插件侧看到的门面（9 个工具的语义化方法）
- DataPlane：受控读写（list / append / update records）

所有 Protocol 都是**结构化子类型**：实现方不需要继承，只要方法签名对得上。
"""

from __future__ import annotations

from typing import (
    Any,
    Dict,
    List,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    runtime_checkable,
)

from .types import InboundEvent, Principal


@runtime_checkable
class IdentityProvider(Protocol):
    """把调用方身份解析成 Principal。

    现役实现是 router 的 AccessController.resolve(ctx)，解析顺序：
    HTTP Authorization: Bearer > stdio 会话 key > clientInfo.name 兜底；
    受限模式下取不到身份一律失败关闭（ACCESS_DENIED）。
    """

    def resolve(self, context: Any = None) -> Principal:
        ...


@runtime_checkable
class EventSource(Protocol):
    """事件来源。插件接管后可换成宿主自己的推送通道。"""

    def start(self) -> None:
        ...

    def stop(self, timeout: float = 5.0) -> None:
        ...


@runtime_checkable
class EventSink(Protocol):
    """事件接收端：与 EventSource 成对，负责去重、判定 @、入队。"""

    def accept(self, event: InboundEvent) -> bool:
        ...


@runtime_checkable
class ToolExecutor(Protocol):
    """按工具名执行，返回**原始信封**（未解析）。"""

    async def call_tool(self, name: str, arguments: Mapping[str, Any]) -> Any:
        ...

    def tool_names(self) -> Sequence[str]:
        ...


@runtime_checkable
class DataPlane(Protocol):
    """受控读写（SPEC v2.1）。table_role 取三个语义角色之一或 ref 句柄。"""

    def list_records(
        self,
        project_id: str,
        table_role: str,
        page_size: int = 50,
        filter: Optional[Mapping[str, Any]] = None,
        view_id: Optional[str] = None,
    ) -> Mapping[str, Any]:
        ...

    def append_record(
        self, project_id: str, table_role: str, fields: Any
    ) -> Mapping[str, Any]:
        ...

    def update_record(
        self,
        project_id: str,
        table_role: str,
        record_id: str,
        fields: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        ...


@runtime_checkable
class RouterBackend(Protocol):
    """插件侧看到的「飞书对接」门面。

    九个方法与九个 MCP 工具一一对应；返回**信封体**（ok 字段在外层），
    调用方自行决定要不要 raise_for_status()。

    方法是 **async**：MCP 调用天然是异步的。若在进程内直接复用 router 的
    同步 service，用 asyncio.to_thread 卸载即可（router 的 tools.py 就是这么做的）。
    """

    async def resolve_route(self, project_id: str) -> Mapping[str, Any]:
        ...

    async def list_projects(self, status: str = "active") -> Mapping[str, Any]:
        ...

    async def get_project_by_chat(self, chat_id: str) -> Mapping[str, Any]:
        ...

    async def bind_chat_to_project(
        self, chat_id: str, project_id: str, overwrite: bool = False
    ) -> Mapping[str, Any]:
        ...

    async def get_pending_messages(
        self, project_id: str, limit: int = 10
    ) -> Mapping[str, Any]:
        ...

    async def update_message_status(
        self, message_ids: Sequence[str], status: str
    ) -> Mapping[str, Any]:
        ...

    async def list_records(
        self,
        project_id: str,
        table_role: str,
        page_size: int = 50,
        filter: Optional[Mapping[str, Any]] = None,
        view_id: Optional[str] = None,
    ) -> Mapping[str, Any]:
        ...

    async def append_record(
        self, project_id: str, table_role: str, fields: Any
    ) -> Mapping[str, Any]:
        ...

    async def update_record(
        self,
        project_id: str,
        table_role: str,
        record_id: str,
        fields: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        ...
