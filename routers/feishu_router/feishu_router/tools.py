"""MCP 工具层：暴露 SPEC §7 的 6 个工具 + SPEC v2.1 增补的 3 个受控读写工具
+ SPEC v2.2 增补的 7 个 wiki/docx 受控工具。

共 16 个工具。三个要点：

1. **身份解析**：每个工具调用都通过 `ctx` 解析调用方身份（HTTP Bearer 头 > stdio 会话 key >
   clientInfo.name 兜底），解析结果作为 principal 传给业务层。
2. **句柄化**：`resolve_route` 不再返回 `base_app_token` / `table_id`，只返回不透明 `ref`；
   wiki/docx 工具的空间由服务端从注册表解析，调用方不得传 space_id。
3. **不阻塞事件循环**：业务层是同步实现（SQLite + httpx），这里用 `asyncio.to_thread` 卸载，
   避免飞书 API 往返卡住同一进程里的其他请求。
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Tuple

from mcp.server.fastmcp import FastMCP

try:  # pragma: no cover - 兼容不同 mcp 版本的导出路径
    from mcp.server.fastmcp import Context
except ImportError:  # pragma: no cover
    from mcp.server.fastmcp.server import Context

from .config import RouterConfig
from .errors import RouterError, fail
from .logs import StructuredLogger
from .service import RouterService

SERVER_NAME = "feishu-project-router"

INSTRUCTIONS = (
    "飞书项目路由 MCP Server（v2.2）。确定性路由：project_id -> 空间/群 -> 项目语义表句柄。"
    "数据层标识（base_app_token / table_id）不再返回，只返回不透明 ref 句柄；"
    "请用 resolve_route 拿到的 tables[].ref 或语义角色名调用 list_records / append_record / update_record。"
    "v2.2 起新增 wiki/docx 受控工具（wiki_list_nodes / wiki_create_node / wiki_update_node_title / "
    "wiki_tree / docx_read / docx_append_text / docx_replace_text）：空间由服务端解析，"
    "授权经 access_policy 的 wiki 虚拟角色；正文内容 router 不做过滤，脱敏是调用方职责。"
    "所有工具都按调用方身份做过项目级 ACL 判定，越权返回 ACCESS_DENIED。"
    "所有失败返回 {ok:false, error:{code, message}}，错误码固定为 "
    "PROJECT_NOT_FOUND / PROJECT_ARCHIVED / BINDING_CONFLICT / INVALID_STATUS / "
    "ANCHOR_VALIDATION_FAILED / REGISTRY_UNAVAILABLE / DB_ERROR / ACCESS_DENIED。"
)


def build_server(
    service: RouterService,
    config: RouterConfig,
    logger: StructuredLogger,
    lifespan: Optional[Any] = None,
) -> FastMCP:
    mcp = FastMCP(
        name=SERVER_NAME,
        instructions=INSTRUCTIONS,
        host=config.http_host,
        port=config.http_port,
        streamable_http_path="/mcp",
        lifespan=lifespan,
    )

    def _log_call(tool: str, result: Dict[str, Any], **context: Any) -> Dict[str, Any]:
        code = ""
        if not result.get("ok"):
            code = (result.get("error") or {}).get("code", "")
        logger.info(
            "tool_call",
            tool=tool,
            ok=bool(result.get("ok")),
            error_code=code,
            project_id=context.get("project_id", "") or "",
            chat_id=context.get("chat_id", "") or "",
        )
        return result

    def _resolve_principal(ctx: Any) -> Tuple[Any, Optional[Dict[str, Any]]]:
        """解析调用方身份；失败返回错误信封（受限模式下失败关闭）。"""
        try:
            return service.acl.resolve(ctx), None
        except RouterError as exc:
            return None, fail(exc.code, exc.message)

    # ------------------------------------------------------------------
    # 1. resolve_route（句柄化）
    # ------------------------------------------------------------------
    @mcp.tool(
        name="resolve_route",
        description=(
            "解析项目路由。返回 space_id、chat_id、capabilities（能力集）与三张语义表"
            "（artifact_registry / metric_long / review_table，可为 null）的**不透明 ref 句柄**。"
            "**不返回** base_app_token / table_id：数据层只能经受控工具访问。"
            "返回前必须通过锚点校验；项目不存在返回 PROJECT_NOT_FOUND，已归档返回 PROJECT_ARCHIVED，"
            "锚点校验失败返回 ANCHOR_VALIDATION_FAILED，越权返回 ACCESS_DENIED。"
        ),
    )
    async def resolve_route(project_id: str, ctx: Context) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("resolve_route", error, project_id=project_id)
        result = await asyncio.to_thread(service.resolve_route, project_id, principal)
        return _log_call("resolve_route", result, project_id=project_id)

    # ------------------------------------------------------------------
    # 2. get_pending_messages
    # ------------------------------------------------------------------
    @mcp.tool(
        name="get_pending_messages",
        description=(
            "拉取指定项目下 status='pending' 的消息，按 id 升序返回，并原子置为 processing。"
            "limit 默认 10、上限 50（超出截断）。无绑定的消息（project_id 为空）不会被返回。"
            "只能读取当前身份有权访问的项目。"
        ),
    )
    async def get_pending_messages(
        project_id: str, limit: int = 10, ctx: Context = None
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call(
                "get_pending_messages", error, project_id=project_id
            )
        result = await asyncio.to_thread(
            service.get_pending_messages, project_id, limit, principal
        )
        return _log_call(
            "get_pending_messages", result, project_id=project_id
        )

    # ------------------------------------------------------------------
    # 3. bind_chat_to_project
    # ------------------------------------------------------------------
    @mcp.tool(
        name="bind_chat_to_project",
        description=(
            "把群聊绑定到项目。已存在绑定且 overwrite=false 时返回 BINDING_CONFLICT（附现有绑定信息）；"
            "overwrite=true 时改绑。绑定后由后台异步回填该会话排队消息的 project_id。"
            "只能绑定到当前身份有权访问的项目。"
        ),
    )
    async def bind_chat_to_project(
        chat_id: str,
        project_id: str,
        overwrite: bool = False,
        ctx: Context = None,
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call(
                "bind_chat_to_project", error, chat_id=chat_id, project_id=project_id
            )
        result = await asyncio.to_thread(
            service.bind_chat_to_project, chat_id, project_id, overwrite, principal
        )
        return _log_call(
            "bind_chat_to_project", result, chat_id=chat_id, project_id=project_id
        )

    # ------------------------------------------------------------------
    # 4. update_message_status
    # ------------------------------------------------------------------
    @mcp.tool(
        name="update_message_status",
        description=(
            "把指定消息状态更新为 done 或 failed（只接受这两个值）。"
            "failed 的消息保留在队列中并把 retry_count 加 1，不自动重试。"
            "只能操作当前身份有权访问的项目下的消息。"
        ),
    )
    async def update_message_status(
        message_ids: List[str], status: str, ctx: Context = None
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("update_message_status", error)
        result = await asyncio.to_thread(
            service.update_message_status, message_ids, status, principal
        )
        return _log_call("update_message_status", result)

    # ------------------------------------------------------------------
    # 5. list_projects
    # ------------------------------------------------------------------
    @mcp.tool(
        name="list_projects",
        description=(
            "列出当前身份**可见**的项目。status 可选 active / archived / all，默认 active。"
            "返回仅包含 project_id、display_name、status、synced_at，"
            "不返回 space_id、app_token、table_id。"
        ),
    )
    async def list_projects(
        status: str = "active", ctx: Context = None
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("list_projects", error)
        result = await asyncio.to_thread(service.list_projects, status, principal)
        return _log_call("list_projects", result)

    # ------------------------------------------------------------------
    # 6. get_project_by_chat
    # ------------------------------------------------------------------
    @mcp.tool(
        name="get_project_by_chat",
        description=(
            "按群聊查询已绑定的项目。用于 Agent 在群内交互时确认当前上下文。"
            "无绑定时返回 {ok:true, project:null}；绑定项目无权访问时返回 ACCESS_DENIED。"
            "不返回资源标识。"
        ),
    )
    async def get_project_by_chat(
        chat_id: str, ctx: Context = None
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("get_project_by_chat", error, chat_id=chat_id)
        result = await asyncio.to_thread(
            service.get_project_by_chat, chat_id, principal
        )
        return _log_call("get_project_by_chat", result, chat_id=chat_id)

    # ------------------------------------------------------------------
    # 7. list_records（v2.1 受控读）
    # ------------------------------------------------------------------
    @mcp.tool(
        name="list_records",
        description=(
            "读取项目某张语义表的记录。table_role 取 artifact_registry / metric_long / review_table，"
            "或 resolve_route 返回的 tables[].ref 句柄。"
            "只能读当前身份有权访问的项目与角色；越权返回 ACCESS_DENIED。"
            "page_size 默认 50、上限 500。"
        ),
    )
    async def list_records(
        project_id: str,
        table_role: str,
        page_size: int = 50,
        filter: Optional[Dict[str, Any]] = None,
        view_id: Optional[str] = None,
        ctx: Context = None,
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("list_records", error, project_id=project_id)
        result = await asyncio.to_thread(
            service.list_records,
            project_id,
            table_role,
            page_size,
            filter,
            view_id,
            principal,
        )
        return _log_call("list_records", result, project_id=project_id)

    # ------------------------------------------------------------------
    # 8. append_record（v2.1 受控写）
    # ------------------------------------------------------------------
    @mcp.tool(
        name="append_record",
        description=(
            "向项目某张语义表追加记录。table_role 取 artifact_registry / metric_long / review_table，"
            "或 resolve_route 返回的 tables[].ref 句柄。"
            "fields 是字段字典（也接受字典列表做批量追加）。"
            "写操作受 ACL 写能力、角色白名单与字段白名单约束，"
            "被剔除的字段名在 fields_dropped 中列出；越权返回 ACCESS_DENIED。"
        ),
    )
    async def append_record(
        project_id: str,
        table_role: str,
        fields: Any,
        ctx: Context = None,
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("append_record", error, project_id=project_id)
        result = await asyncio.to_thread(
            service.append_record, project_id, table_role, fields, principal
        )
        return _log_call("append_record", result, project_id=project_id)

    # ------------------------------------------------------------------
    # 9. update_record（v2.1 受控写）
    # ------------------------------------------------------------------
    @mcp.tool(
        name="update_record",
        description=(
            "更新项目某张语义表中的一条记录。table_role 取 artifact_registry / metric_long / "
            "review_table，或 resolve_route 返回的 tables[].ref 句柄。"
            "fields 是字段字典；写操作受 ACL 写能力、角色白名单与字段白名单约束。"
            "record_id 不存在时返回结构化错误；越权返回 ACCESS_DENIED。"
        ),
    )
    async def update_record(
        project_id: str,
        table_role: str,
        record_id: str,
        fields: Dict[str, Any],
        ctx: Context = None,
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("update_record", error, project_id=project_id)
        result = await asyncio.to_thread(
            service.update_record,
            project_id,
            table_role,
            record_id,
            fields,
            principal,
        )
        return _log_call("update_record", result, project_id=project_id)

    # ------------------------------------------------------------------
    # 10-16. wiki/docx 受控工具（SPEC v2.2 §3）
    # ------------------------------------------------------------------
    @mcp.tool(
        name="wiki_list_nodes",
        description=(
            "列出项目 wiki 空间的子节点。space_id 由服务端从注册表解析，调用方不得传入。"
            "返回 node_token / obj_token / obj_type / title / has_child 等 L1 协作层标识；"
            "需要 wiki:read 能力，越权返回 ACCESS_DENIED。"
        ),
    )
    async def wiki_list_nodes(
        project_id: str, parent_node_token: str = "", ctx: Context = None
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("wiki_list_nodes", error, project_id=project_id)
        result = await asyncio.to_thread(
            service.wiki_list_nodes, project_id, parent_node_token, principal
        )
        return _log_call("wiki_list_nodes", result, project_id=project_id)

    @mcp.tool(
        name="wiki_create_node",
        description=(
            "在项目 wiki 空间创建实体节点（默认 docx，node_type=origin）。"
            "title 必填；parent_node_token 可选。返回创建后的节点记录。"
            "需要 wiki:write 能力；写操作落审计（只记元数据）。"
        ),
    )
    async def wiki_create_node(
        project_id: str,
        title: str,
        parent_node_token: str = "",
        obj_type: str = "docx",
        ctx: Context = None,
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("wiki_create_node", error, project_id=project_id)
        result = await asyncio.to_thread(
            service.wiki_create_node,
            project_id, title, parent_node_token, obj_type, principal
        )
        return _log_call("wiki_create_node", result, project_id=project_id)

    @mcp.tool(
        name="wiki_update_node_title",
        description=(
            "更新项目 wiki 空间内节点的标题。需要 wiki:write 能力；写操作落审计。"
        ),
    )
    async def wiki_update_node_title(
        project_id: str, node_token: str, title: str, ctx: Context = None
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call(
                "wiki_update_node_title", error, project_id=project_id
            )
        result = await asyncio.to_thread(
            service.wiki_update_node_title,
            project_id, node_token, title, principal
        )
        return _log_call("wiki_update_node_title", result, project_id=project_id)

    @mcp.tool(
        name="wiki_tree",
        description=(
            "递归列出项目 wiki 空间全部节点（服务端 walk，扁平返回）。"
            "feedback 拉取等全量扫描场景用。需要 wiki:read 能力。"
        ),
    )
    async def wiki_tree(
        project_id: str, ctx: Context = None
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("wiki_tree", error, project_id=project_id)
        result = await asyncio.to_thread(
            service.wiki_tree, project_id, principal
        )
        return _log_call("wiki_tree", result, project_id=project_id)

    @mcp.tool(
        name="docx_read",
        description=(
            "读取项目 wiki 空间内 docx 文档的纯文本内容。"
            "需要 wiki:read 能力；返回 {\"content\": ...}。"
        ),
    )
    async def docx_read(
        project_id: str, document_id: str, ctx: Context = None
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("docx_read", error, project_id=project_id)
        result = await asyncio.to_thread(
            service.docx_read, project_id, document_id, principal
        )
        return _log_call("docx_read", result, project_id=project_id)

    @mcp.tool(
        name="docx_append_text",
        description=(
            "向项目 wiki 空间内 docx 文档追加文本块（空行跳过，单行截断 2000 字符，"
            "单次 ≤500 行）。正文内容 router 不过滤，脱敏是调用方职责。"
            "需要 wiki:write 能力；写操作落审计。"
        ),
    )
    async def docx_append_text(
        project_id: str, document_id: str, lines: List[str], ctx: Context = None
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("docx_append_text", error, project_id=project_id)
        result = await asyncio.to_thread(
            service.docx_append_text, project_id, document_id, lines, principal
        )
        return _log_call("docx_append_text", result, project_id=project_id)

    @mcp.tool(
        name="docx_replace_text",
        description=(
            "整文替换项目 wiki 空间内 docx 文档：先批量删除根块下全部子块再追加新行。"
            "单次 ≤500 行，单行截断 2000 字符。需要 wiki:write 能力；写操作落审计。"
        ),
    )
    async def docx_replace_text(
        project_id: str, document_id: str, lines: List[str], ctx: Context = None
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("docx_replace_text", error, project_id=project_id)
        result = await asyncio.to_thread(
            service.docx_replace_text, project_id, document_id, lines, principal
        )
        return _log_call("docx_replace_text", result, project_id=project_id)

    # ------------------------------------------------------------------
    # 17. report_progress（SPEC v2.3 §6：项目 bot → 元 bot 的进展汇报通道）
    # ------------------------------------------------------------------
    @mcp.tool(
        name="report_progress",
        description=(
            "向项目 metric_long 表写入一条结构化进展汇报（日期/类别=进展汇报/摘要/metrics），"
            "供上层治理 bot 聚合生成每日整体进展框架。需要 metric_long 写权限；"
            "summary ≤2000 字符，metrics 序列化 ≤2000 字符；写操作落审计。"
        ),
    )
    async def report_progress(
        project_id: str, summary: str, metrics: Any = None, ctx: Context = None
    ) -> Dict[str, Any]:
        principal, error = _resolve_principal(ctx)
        if error is not None:
            return _log_call("report_progress", error, project_id=project_id)
        result = await asyncio.to_thread(
            service.report_progress, project_id, summary, metrics, principal
        )
        return _log_call("report_progress", result, project_id=project_id)

    return mcp
