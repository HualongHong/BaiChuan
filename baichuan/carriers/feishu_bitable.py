"""bitable 平台驱动：经 feishu_router 桥接项目语义表（table_record 载体）。

驱动只依赖同步 RouterPort；默认端口用 asyncio 包装 bridge 的 McpRouterClient
（每操作独立会话，v1 正确性优先；生产高频场景建议 http 长连接，后续优化）。
本地镜像：.steward/router-sync/<repo>/<table_role>.jsonl（item_key = role/record_id）。
失败关闭：router 不可达 / ACCESS_DENIED 一律抛错，不降级裸写飞书。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Protocol

from ..paths import Layout
from ..security import redact_sensitive
from .base import canonical_hash

TABLE_ROLES = ("artifact_registry", "metric_long", "review_table")


class RouterPort(Protocol):
    """同步端口：驱动、队列消费与 RouterClient 只依赖此接口（测试注入 fake）。"""

    def resolve_route(self, project_id: str) -> dict: ...

    def list_records(self, project_id: str, table_role: str) -> list[dict]: ...

    def append_record(self, project_id: str, table_role: str, fields: dict) -> dict: ...

    def update_record(self, project_id: str, table_role: str,
                      record_id: str, fields: dict) -> dict: ...

    def get_pending_messages(self, project_id: str, limit: int = 10) -> list[dict]: ...

    def update_message_status(self, project_id: str, message_id: str, status: str) -> dict: ...

    # v2.2：wiki/docx 受控工具（SPEC v2.2 §3）
    def wiki_list_nodes(self, project_id: str,
                        parent_node_token: str = "") -> list[dict]: ...

    def wiki_create_node(self, project_id: str, title: str,
                         parent_node_token: str = "", obj_type: str = "docx") -> dict: ...

    def wiki_update_node_title(self, project_id: str, node_token: str, title: str) -> dict: ...

    def wiki_tree(self, project_id: str) -> list[dict]: ...

    def docx_read(self, project_id: str, document_id: str) -> str: ...

    def docx_append_text(self, project_id: str, document_id: str,
                         lines: list[str]) -> dict: ...

    def docx_replace_text(self, project_id: str, document_id: str,
                          lines: list[str]) -> dict: ...


class BridgePort:
    """默认端口：经 bridge 的 McpRouterClient 访问 router（stdio 或 http）。"""

    def __init__(self, repository: dict):
        # 端点只认 FEISHU_ROUTER_ENDPOINT：仓库 url 回归「知识库地址」记录语义
        # （反馈 ②——url 曾被复用为 router 端点，按文档填知识库地址会把飞书
        # 通道打断，且报错误导为会话/网络问题）。
        self._endpoint = os.environ.get("FEISHU_ROUTER_ENDPOINT", "").strip()
        # SPEC_D59 需求二：按仓库 tenant 选 access key。声明了 tenant 就必须
        # 配该租户的专用 key，缺失即抛错、不回退全局 key——否则分支 bot 的
        # 写入会静默走主应用身份，「副 bot 只碰自己项目」的硬边界被绕过。
        self._tenant = str(repository.get("tenant") or "").strip()
        if self._tenant:
            from ..repositories import tenant_key_env_name

            env_name = tenant_key_env_name(self._tenant)
            self._key = os.environ.get(env_name, "").strip()
            if not self._key:
                raise ValueError(
                    f"仓库 {repository.get('name', '')} 声明了 tenant={self._tenant}："
                    f"环境变量 {env_name} 未配置（该分支 bot 的 router access key；"
                    f"按 SPEC_D59 不回退全局 FEISHU_ROUTER_ACCESS_KEY）"
                )
        else:
            self._key = os.environ.get("FEISHU_ROUTER_ACCESS_KEY", "")

    @staticmethod
    def _stdio_args() -> list:
        """stdio 启动参数：db 路径与 access_policy 文件经环境变量传入，
        避免仓库目录被写入 router.db，也让受限模式（access_policy 非空）
        在 stdio 模式下可用。"""
        args = ["-m", "feishu_router", "--transport", "stdio"]
        db_path = os.environ.get("FEISHU_ROUTER_DB_PATH", "").strip()
        if db_path:
            args += ["--db-path", db_path]
        policy = os.environ.get("FEISHU_ROUTER_POLICY_FILE", "").strip()
        if policy:
            args += ["--access-policy-file", policy]
        return args

    async def _with_client(self, operation):
        import sys

        repo_root = Path(__file__).resolve().parents[2]
        bridge_pkg = repo_root / "bridge"
        if str(bridge_pkg) not in sys.path:
            sys.path.insert(0, str(bridge_pkg))
        from feishu_bridge.client import McpRouterClient

        if self._endpoint:
            async with McpRouterClient.connect_http(
                    self._endpoint,
                    headers={"Authorization": f"Bearer {self._key}"}) as client:
                return await operation(client)
        async with McpRouterClient.connect_stdio(
                sys.executable, self._stdio_args(),
                env={"FEISHU_ROUTER_ACCESS_KEY": self._key}) as client:
            return await operation(client)

    def _call(self, operation) -> Any:
        """同步入口；循环感知（BUG-002）。

        MCP 工具在服务端的事件循环线程里同步执行，此时 asyncio.run()
        会抛 RuntimeError。检测到运行中的循环时，把协程丢到独立线程
        + 独立事件循环执行，两条路径共用同一个 _with_client。
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._with_client(operation))
        result: list[Any] = []
        error: list[BaseException] = []

        def _worker() -> None:
            try:
                result.append(asyncio.run(self._with_client(operation)))
            except BaseException as e:  # 原样上抛，不吞错
                error.append(e)

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        t.join()
        if error:
            raise error[0]
        return result[0] if result else None

    def resolve_route(self, project_id: str) -> dict:
        return self._call(lambda c: c.resolve_route(project_id)).raise_for_status()

    def list_records(self, project_id: str, table_role: str) -> list[dict]:
        # 信封解包：raise_for_status 返回业务字段 dict，协议要求 list[dict]
        data = self._call(
            lambda c: c.list_records(project_id, table_role)).raise_for_status()
        return list(data.get("records") or [])

    def append_record(self, project_id: str, table_role: str, fields: dict) -> dict:
        return self._call(
            lambda c: c.append_record(project_id, table_role, fields)).raise_for_status()

    def update_record(self, project_id: str, table_role: str,
                      record_id: str, fields: dict) -> dict:
        return self._call(
            lambda c: c.update_record(project_id, table_role, record_id, fields)
        ).raise_for_status()

    def get_pending_messages(self, project_id: str, limit: int = 10) -> list[dict]:
        # 信封解包：业务字段为 {"messages": [...]}
        data = self._call(
            lambda c: c.get_pending_messages(project_id, limit)).raise_for_status()
        return list(data.get("messages") or [])

    def update_message_status(self, project_id: str, message_id: str, status: str) -> dict:
        # 客户端契约是 (message_ids: Sequence, status)：message_id 全局唯一，
        # project_id 不参与路由（协议形参保留以对齐 RouterPort）
        return self._call(
            lambda c: c.update_message_status([message_id], status)
        ).raise_for_status()

    # -- v2.2：wiki/docx 受控工具（SPEC v2.2 §3）------------------------
    def wiki_list_nodes(self, project_id: str,
                        parent_node_token: str = "") -> list[dict]:
        data = self._call(
            lambda c: c.wiki_list_nodes(project_id, parent_node_token)
        ).raise_for_status()
        return list(data.get("nodes") or [])

    def wiki_create_node(self, project_id: str, title: str,
                         parent_node_token: str = "", obj_type: str = "docx") -> dict:
        return self._call(
            lambda c: c.wiki_create_node(project_id, title, parent_node_token, obj_type)
        ).raise_for_status()

    def wiki_update_node_title(self, project_id: str, node_token: str,
                               title: str) -> dict:
        return self._call(
            lambda c: c.wiki_update_node_title(project_id, node_token, title)
        ).raise_for_status()

    def wiki_tree(self, project_id: str) -> list[dict]:
        data = self._call(
            lambda c: c.wiki_tree(project_id)).raise_for_status()
        return list(data.get("nodes") or [])

    def docx_read(self, project_id: str, document_id: str) -> str:
        data = self._call(
            lambda c: c.docx_read(project_id, document_id)).raise_for_status()
        return str(data.get("content") or "")

    def docx_append_text(self, project_id: str, document_id: str,
                         lines: list[str]) -> dict:
        return self._call(
            lambda c: c.docx_append_text(project_id, document_id, lines)
        ).raise_for_status()

    def docx_replace_text(self, project_id: str, document_id: str,
                          lines: list[str]) -> dict:
        return self._call(
            lambda c: c.docx_replace_text(project_id, document_id, lines)
        ).raise_for_status()


def make_port(repository: dict) -> RouterPort:
    return BridgePort(repository)


def _mirror_dir(root, repository: dict) -> Path:
    return Layout(root).steward / "router-sync" / repository["name"]


def _role_of_key(key: str) -> tuple[str, str]:
    role, _, record_id = key.partition("/")
    return role, record_id


def _canonical_of_record(record: dict) -> dict:
    return {"fields": dict(sorted((record.get("fields") or {}).items()))}


class BitableDriver:
    carrier = "*"
    platform = "bitable"
    supports_pull = True
    enumerable_remote = True

    def __init__(self, port_factory=make_port):
        self._port_factory = port_factory

    # ---- 本地镜像 ----
    def local_hashes(self, root, repository: dict, carrier: str) -> dict[str, str]:
        if carrier != "table_record":
            raise ValueError(f"bitable 驱动不支持载体: {carrier}")
        return self._read_mirror(root, repository)[0]

    def _read_mirror(self, root, repository: dict) -> tuple[dict[str, str], dict[str, dict]]:
        base = _mirror_dir(root, repository)
        hashes: dict[str, str] = {}
        records: dict[str, dict] = {}
        if not base.is_dir():
            return hashes, records
        for file in sorted(base.glob("*.jsonl")):
            role = file.stem
            for line in file.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                rid = str(rec.get("record_id") or "")
                if not rid:
                    continue
                key = f"{role}/{rid}"
                records[key] = rec
                hashes[key] = canonical_hash(_canonical_of_record(rec))
        return hashes, records

    def fetch_local(self, root, repository: dict, carrier: str, key: str):
        _hashes, records = self._read_mirror(root, repository)
        if key in records:
            return _canonical_of_record(records[key])
        raise KeyError(key)

    # ---- 远端（经 router）----
    def _project(self, repository: dict) -> str:
        return str(repository.get("project_id") or "")

    def remote_hashes(self, root, repository: dict, carrier: str,
                      client_factory=None) -> dict[str, str]:
        if carrier != "table_record":
            raise ValueError(f"bitable 驱动不支持载体: {carrier}")
        port = client_factory(repository) if client_factory else self._port_factory(repository)
        route = port.resolve_route(self._project(repository))
        tables = (route.get("tables") or {})
        out: dict[str, str] = {}
        for role in TABLE_ROLES:
            ref = (tables.get(role) or {}).get("ref")
            if not ref:
                continue
            for record in port.list_records(self._project(repository), role):
                rid = str(record.get("record_id") or "")
                if rid:
                    out[f"{role}/{rid}"] = canonical_hash(_canonical_of_record(record))
        return out

    def fetch(self, root, repository: dict, carrier: str, key: str, client_factory=None):
        if carrier != "table_record":
            raise ValueError(f"bitable 驱动不支持载体: {carrier}")
        role, record_id = _role_of_key(key)
        port = client_factory(repository) if client_factory else self._port_factory(repository)
        for record in port.list_records(self._project(repository), role):
            if str(record.get("record_id") or "") == record_id:
                return _canonical_of_record(record)
        _hashes, records = self._read_mirror(root, repository)
        if key in records:
            return _canonical_of_record(records[key])
        raise KeyError(key)

    def pull(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool) -> str:
        role, record_id = _role_of_key(key)
        dest = _mirror_dir(root, repository) / f"{role}.jsonl"
        existing = {}
        if dest.is_file():
            for line in dest.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        rec = json.loads(line)
                        existing[str(rec.get("record_id") or "")] = rec
                    except json.JSONDecodeError:
                        continue
        if record_id in existing and canonical_hash(_canonical_of_record(
                existing[record_id])) == canonical_hash(canonical):
            return "skipped"
        if not dry_run:
            existing[record_id] = {"record_id": record_id,
                                   "fields": (canonical.get("fields") or {})}
            dest.parent.mkdir(parents=True, exist_ok=True)
            ordered = [existing[k] for k in sorted(existing)]
            dest.write_text("".join(
                json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n"
                for rec in ordered), encoding="utf-8")
        return "updated" if record_id in existing else "created"

    def push(self, root, repository: dict, carrier: str, key: str,
             canonical, dry_run: bool, client_factory=None) -> str:
        if carrier != "table_record":
            raise ValueError(f"bitable 驱动不支持载体: {carrier}")
        role, record_id = _role_of_key(key)
        port = client_factory(repository) if client_factory else self._port_factory(repository)
        fields = {k: redact_sensitive(str(v)) if isinstance(v, str) else v
                  for k, v in (canonical.get("fields") or {}).items()}
        project = self._project(repository)
        if not dry_run:
            if record_id.startswith("local-"):
                port.append_record(project, role, fields)
            else:
                port.update_record(project, role, record_id, fields)
        return "created" if record_id.startswith("local-") else "updated"
