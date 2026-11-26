r"""用**真的 service 层**跑出 golden cases，冻结成回归基线。

用法（PowerShell）：
  $env:ROUTER_REPO='<仓库根>'
  $env:TMPDIR='<可写目录>'
  & '<仓库根>\.venv\Scripts\python.exe' feishu_bridge\scripts\dump_golden.py

输出：feishu_bridge/contract/cases/golden.v2.1.json
每个 case = {tool, arguments, response}；response 就是线上真实的返回体，
插件侧实现必须能产出同样的形状。

build_all_cases() 同时被 tests/test_conformance.py 复用：
测试拿它跟冻结的 golden 文件逐条比对，router 行为一变就红。
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROUTER = Path(os.environ.get("ROUTER_REPO", "")).resolve()


def _import_router():
    """导入 router 源码与测试夹具；router 不在就抛 ImportError（调用方负责跳过）。"""
    if not ROUTER.is_dir():
        raise ImportError("ROUTER_REPO 未设置或不是目录：%s" % ROUTER)
    for p in (str(ROUTER), str(ROUTER / "tests")):
        if p not in sys.path:
            sys.path.insert(0, p)

    # router 的 conftest 必须用独立模块名加载：pytest 已经在 sys.modules 里
    # 放了一个叫 conftest 的模块（就是本包那个），直接 import 会拿错。
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "router_conftest", str(ROUTER / "tests" / "conftest.py")
    )
    C = importlib.util.module_from_spec(spec)
    sys.modules["router_conftest"] = C
    spec.loader.exec_module(C)

    from feishu_router.acl import AccessController
    from feishu_router.anchors import AnchorValidator
    from feishu_router.config import RouterConfig
    from feishu_router.db import Database
    from feishu_router.logs import StructuredLogger
    from feishu_router.queue import MessageQueue
    from feishu_router.registry import Registry
    from feishu_router.service import RouterService

    return {
        "C": C,
        "AccessController": AccessController,
        "AnchorValidator": AnchorValidator,
        "RouterConfig": RouterConfig,
        "Database": Database,
        "StructuredLogger": StructuredLogger,
        "MessageQueue": MessageQueue,
        "Registry": Registry,
        "RouterService": RouterService,
    }


def _build(mods, tmp, logger, db, records, policy):
    C = mods["C"]
    config = mods["RouterConfig"](
        app_id="cli_test",
        app_secret="test_secret_value",
        db_path=tmp / "router.db",
        transport="stdio",
        group_policy="mention",
        registry_app_token="reg_token",
        registry_table_id="reg_table",
        registry_sync_interval=300,
        anchor_cache_ttl=60,
    )
    rest = C.FakeRest(
        records=records,
        spaces={C.SPACE_ID: True},
        apps={C.BASE_TOKEN: True},
        tables={
            C.BASE_TOKEN: [
                {"table_id": C.REGISTRY_TABLE},
                {"table_id": C.METRIC_TABLE},
                {"table_id": C.REVIEW_TABLE},
            ]
        },
    )
    registry = mods["Registry"](db, rest, config, logger)
    anchors = mods["AnchorValidator"](rest, logger, ttl_seconds=60)
    queue = mods["MessageQueue"](db, logger)
    acl = mods["AccessController"](db, logger)
    if policy is not None:
        policy_path = tmp / "policy.json"
        policy_path.write_text(
            json.dumps({"policies": policy}, ensure_ascii=False), encoding="utf-8"
        )
        acl.load_policy_file(str(policy_path))
    service = mods["RouterService"](db, registry, anchors, queue, config, logger, acl=acl)
    registry.sync()
    return service, acl, registry, rest


def build_all_cases() -> list:
    """跑出全部 golden case。依赖 router 源码；不在则抛 ImportError。"""
    mods = _import_router()
    C = mods["C"]

    tmpdir = os.environ.get("TMPDIR") or None
    tmp = Path(tempfile.mkdtemp(prefix="golden_", dir=tmpdir))
    logger = mods["StructuredLogger"](stream=io.StringIO(), level="DEBUG")
    db = mods["Database"](tmp / "router.db")

    records = [
        C.registry_record(),
        C.registry_record(project_id="proj_archived", display_name="已归档项目",
                          status="archived"),
    ]
    service, acl, registry, rest = _build(mods, tmp, logger, db, records, [C.policy()])
    principal = acl.principal_for_token(C.KEY_A)

    rest.table_records[(C.BASE_TOKEN, C.METRIC_TABLE)] = [
        {"record_id": "rec_metric_1", "fields": {"单元ID": "EX-11", "数值": 1.5}},
        {"record_id": "rec_metric_2", "fields": {"单元ID": "EX-12", "数值": 2.5}},
    ]

    tmp_open = Path(tempfile.mkdtemp(prefix="golden_open_", dir=tmpdir))
    db_open = mods["Database"](tmp_open / "router.db")
    open_service, _, _, _ = _build(mods, tmp_open, logger, db_open, records, None)

    cases = []

    def add(tool, arguments, fn):
        try:
            response = fn()
        except Exception as exc:
            response = {
                "ok": False,
                "error": {"code": getattr(exc, "code", "DB_ERROR"), "message": str(exc)},
            }
        cases.append({"tool": tool, "arguments": arguments, "response": response})

    # 受限模式（team-a：proj_001 可读 artifact_registry/metric_long，可写 metric_long）
    add("resolve_route", {"project_id": "proj_001"},
        lambda: service.resolve_route("proj_001", principal))
    add("resolve_route", {"project_id": "proj_missing"},
        lambda: service.resolve_route("proj_missing", principal))
    add("list_projects", {"status": "active"},
        lambda: service.list_projects("active", principal))
    add("get_project_by_chat", {"chat_id": C.CHAT_ID},
        lambda: service.get_project_by_chat(C.CHAT_ID, principal))
    add("bind_chat_to_project",
        {"chat_id": "oc_new_chat", "project_id": "proj_001", "overwrite": False},
        lambda: service.bind_chat_to_project("oc_new_chat", "proj_001", False, principal))
    add("bind_chat_to_project",
        {"chat_id": "oc_new_chat", "project_id": "proj_001", "overwrite": False},
        lambda: service.bind_chat_to_project("oc_new_chat", "proj_001", False, principal))
    add("get_pending_messages", {"project_id": "proj_001", "limit": 10},
        lambda: service.get_pending_messages("proj_001", 10, principal))
    add("update_message_status", {"message_ids": ["om_missing"], "status": "done"},
        lambda: service.update_message_status(["om_missing"], "done", principal))
    add("list_records",
        {"project_id": "proj_001", "table_role": "metric_long", "page_size": 50},
        lambda: service.list_records("proj_001", "metric_long", 50, None, None, principal))
    add("list_records",
        {"project_id": "proj_001", "table_role": "review_table", "page_size": 50},
        lambda: service.list_records("proj_001", "review_table", 50, None, None, principal))
    add("append_record",
        {"project_id": "proj_001", "table_role": "metric_long",
         "fields": {"单元ID": "EX-13", "数值": 3.5, "不应出现": "x"}},
        lambda: service.append_record("proj_001", "metric_long",
                                      {"单元ID": "EX-13", "数值": 3.5, "不应出现": "x"},
                                      principal))
    add("append_record",
        {"project_id": "proj_001", "table_role": "artifact_registry", "fields": {"名称": "x"}},
        lambda: service.append_record("proj_001", "artifact_registry", {"名称": "x"}, principal))
    add("update_record",
        {"project_id": "proj_001", "table_role": "metric_long",
         "record_id": "rec_metric_1", "fields": {"数值": 9.5}},
        lambda: service.update_record("proj_001", "metric_long", "rec_metric_1",
                                      {"数值": 9.5}, principal))

    # 开放模式：产出 PROJECT_NOT_FOUND / PROJECT_ARCHIVED / INVALID_STATUS
    add("resolve_route", {"project_id": "proj_missing"},
        lambda: open_service.resolve_route("proj_missing", None))
    add("resolve_route", {"project_id": "proj_archived"},
        lambda: open_service.resolve_route("proj_archived", None))
    add("list_projects", {"status": "all"},
        lambda: open_service.list_projects("all", None))
    add("update_message_status", {"message_ids": ["om_missing"], "status": "done"},
        lambda: open_service.update_message_status(["om_missing"], "done", None))
    add("update_message_status", {"message_ids": ["om_missing"], "status": "bogus"},
        lambda: open_service.update_message_status(["om_missing"], "bogus", None))
    add("list_records",
        {"project_id": "proj_001", "table_role": "not_a_role", "page_size": 50},
        lambda: open_service.list_records("proj_001", "not_a_role", 50, None, None, None))

    # 锚点校验失败：独立实例（避开 60s TTL 缓存），把空间从替身里摘掉
    tmp_anchor = Path(tempfile.mkdtemp(prefix="golden_anchor_", dir=tmpdir))
    db_anchor = mods["Database"](tmp_anchor / "router.db")
    anchor_service, _, _, anchor_rest = _build(
        mods, tmp_anchor, logger, db_anchor, [C.registry_record()], None
    )
    anchor_rest.spaces.pop(C.SPACE_ID, None)
    add("resolve_route", {"project_id": "proj_001"},
        lambda: anchor_service.resolve_route("proj_001", None))
    db_anchor.close()

    # DB 错误：让队列读取抛错，service 应翻译成 DB_ERROR
    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated db failure")

    service._queue.get_pending = _boom
    add("get_pending_messages", {"project_id": "proj_001", "limit": 10},
        lambda: service.get_pending_messages("proj_001", 10, principal))

    # 注册表不可用：空缓存 + 同步失败
    tmp_unavail = Path(tempfile.mkdtemp(prefix="golden_unavail_", dir=tmpdir))
    db_unavail = mods["Database"](tmp_unavail / "router.db")
    unavail_service, _, _, unavail_rest = _build(mods, tmp_unavail, logger, db_unavail,
                                                 [], None)
    unavail_rest.fail_records = True
    add("resolve_route", {"project_id": "proj_001"},
        lambda: unavail_service.resolve_route("proj_001", None))
    db_unavail.close()

    db.close()
    db_open.close()
    return cases


def main() -> int:
    cases = build_all_cases()
    target = Path(__file__).resolve().parents[1] / "contract" / "cases" / "golden.v2.1.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {"contract_version": "v2.1",
             "source": "feishu_router RouterService (真 service 层)",
             "cases": cases},
            ensure_ascii=False, indent=2,
        ) + "\n",
        encoding="utf-8",
    )
    codes = {}
    for case in cases:
        resp = case["response"]
        code = "ok" if resp.get("ok") else (resp.get("error") or {}).get("code", "?")
        codes[code] = codes.get(code, 0) + 1
    print("cases:", len(cases))
    print("code coverage:", codes)
    print("->", target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
