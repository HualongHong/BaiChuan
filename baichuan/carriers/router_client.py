"""经 feishu_router 访问飞书的统一客户端（SPEC v2.2 §4）。

取代已删除的直连 FeishuClient：app 凭据只存在于 router 进程，本客户端只经
BridgePort 携带 FEISHU_ROUTER_ACCESS_KEY（stdio 注入子进程环境或 HTTP
Authorization 头）。baichuan 包内任何模块不得再接触 FEISHU_APP_ID/SECRET。

一套方法族同时服务两类调用方：
- RouterPort 语义（project_id 首位）：bitable 驱动、消息队列消费；
- wiki/docx（project_id 首位）：知识库导出、feedback 推拉。
调用方需要空间标识时用 ``space_id`` 属性（仓库声明优先，缺省经 resolve_route
解析）；旧接口里调用方传入 space_id 的位置由驱动层对齐后传入校验。
"""
from __future__ import annotations

from .feishu_bitable import RouterPort, make_port


class FeishuError(RuntimeError):
    """飞书操作失败（经 router 的失败关闭语义：不可达 / ACCESS_DENIED 一律抛错）。"""


def _node_of(data: dict) -> dict:
    return data.get("node") or data


def _node_token(node: dict) -> str:
    return str(node.get("node_token") or "")


def _doc_token(node: dict) -> str:
    return str(node.get("obj_token") or "")


class RouterClient:
    """项目维度的飞书客户端：路由解析一次、空间与节点操作受 ACL 保护。"""

    def __init__(self, repository: dict, port: RouterPort | None = None,
                 port_factory=make_port):
        self._repository = repository
        self._project_id = str(repository.get("project_id") or "").strip()
        if not self._project_id:
            raise FeishuError(
                "飞书仓库 %r 缺少 project_id（router 项目标识）" % repository.get("name", "")
            )
        self._port = port
        self._port_factory = port_factory
        self._route: dict | None = None

    # ---- 基础 --------------------------------------------------------

    @property
    def repo_name(self) -> str:
        """选中仓库名（默认目标回显，反馈 ①：避免默认客户端静默指错仓库）。"""
        return str(self._repository.get("name") or "")

    @property
    def repository(self) -> dict:
        """构造本客户端的仓库清单项（导出层读取归属声明用）。"""
        return self._repository

    @property
    def project_id(self) -> str:
        return self._project_id

    def _get_port(self) -> RouterPort:
        if self._port is None:
            self._port = self._port_factory(self._repository)
        return self._port

    def resolve_route(self) -> dict:
        """解析并缓存项目路由（含 space_id 与 capabilities）。"""
        if self._route is None:
            self._route = self._get_port().resolve_route(self._project_id)
        return self._route

    @property
    def space_id(self) -> str:
        """权威知识空间：仓库声明优先，缺省经路由解析。"""
        declared = str(self._repository.get("space_id") or "").strip()
        if declared:
            return declared
        return str(self.resolve_route().get("space_id") or "")

    def require_space(self, sid: str = "") -> str:
        """对齐旧调用点传入的 space_id：必须与权威空间一致，否则视为配置陈旧。"""
        sid = (sid or "").strip() or self.space_id
        if not sid:
            raise FeishuError("飞书空间未解析：仓库未声明 space_id 且路由未返回 space_id")
        if sid != self.space_id:
            raise FeishuError(
                "space_id %r 与 router 路由空间不一致（仓库配置陈旧？）" % sid
            )
        return sid

    # ---- RouterPort 直通（project_id 首位，鸭子兼容 RouterPort 协议）----
    def list_records(self, project_id: str, table_role: str) -> list[dict]:
        return self._get_port().list_records(project_id, table_role)

    def append_record(self, project_id: str, table_role: str, fields: dict) -> dict:
        return self._get_port().append_record(project_id, table_role, fields)

    def update_record(self, project_id: str, table_role: str,
                      record_id: str, fields: dict) -> dict:
        return self._get_port().update_record(project_id, table_role, record_id, fields)

    def get_pending_messages(self, project_id: str, limit: int = 10) -> list[dict]:
        return self._get_port().get_pending_messages(project_id, limit)

    def update_message_status(self, project_id: str, message_id: str,
                              status: str) -> dict:
        return self._get_port().update_message_status(project_id, message_id, status)

    # ---- wiki / docx（project_id 首位；SPEC v2.2 §3）-------------------
    def wiki_list_nodes(self, parent_node_token: str = "") -> list[dict]:
        return self._get_port().wiki_list_nodes(self._project_id, parent_node_token)

    def wiki_tree(self) -> list[dict]:
        return self._get_port().wiki_tree(self._project_id)

    def wiki_create_node(self, title: str, parent_node_token: str = "",
                         obj_type: str = "docx") -> dict:
        return _node_of(self._get_port().wiki_create_node(
            self._project_id, title, parent_node_token, obj_type))

    def wiki_update_node_title(self, node_token: str, title: str) -> dict:
        return _node_of(self._get_port().wiki_update_node_title(
            self._project_id, node_token, title))

    def docx_read(self, document_id: str) -> str:
        return self._get_port().docx_read(self._project_id, document_id)

    def docx_append_text(self, document_id: str, lines: list[str]) -> None:
        self._get_port().docx_append_text(self._project_id, document_id, lines)

    def docx_replace_text(self, document_id: str, lines: list[str]) -> None:
        self._get_port().docx_replace_text(self._project_id, document_id, lines)


def default_client() -> RouterClient:
    """按 BAICHUAN_KB_REPOSITORIES 清单构造默认飞书客户端。

    SPEC v2.2：飞书访问统一经 router；清单未配置启用的 feishu 仓库时抛错
    （失败关闭，不静默跳过）。

    选择顺序（反馈 ①）：BAICHUAN_KB_DEFAULT_REPO > primary > 第一个启用的
    feishu 仓库。primary 已降级为「默认目标」标注，不再影响其他行为；
    选中仓库名经 ``RouterClient.repo_name`` 回显，避免默认目标静默指错。
    """
    import os

    from ..repositories import load_repositories

    repos = [r for r in load_repositories()
             if r["type"] == "feishu" and r["enabled"]]
    if not repos:
        raise FeishuError(
            "未配置启用的 feishu 仓库（BAICHUAN_KB_REPOSITORIES）："
            "飞书操作需要 router 项目标识 project_id")
    override = os.environ.get("BAICHUAN_KB_DEFAULT_REPO", "").strip()
    if override:
        selected = next((r for r in repos if r["name"] == override), None)
        if selected is None:
            names = ", ".join(r["name"] for r in repos)
            raise FeishuError(
                f"BAICHUAN_KB_DEFAULT_REPO={override!r} 未匹配启用的 feishu 仓库（可选: {names}）")
    else:
        selected = next((r for r in repos if r["role"] == "primary"), None) or repos[0]
    return RouterClient(selected)
