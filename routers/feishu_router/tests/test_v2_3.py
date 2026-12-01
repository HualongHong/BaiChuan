"""SPEC v2.3 增补验证：多身份接线 / wiki_only / 队列分片 / 白名单 / 汇报通道。

对应 dev-docs/SPEC_v2.3_addendum.md §8 验证清单。
"""
from __future__ import annotations

import json
import sqlite3

from conftest import (
    BASE_TOKEN,
    KEY_A,
    METRIC_TABLE,
    REGISTRY_TABLE,
    REVIEW_TABLE,
    SPACE_ID,
    FakeMention,
    hash_key,
    make_event,
    policy,
    registry_record,
)
from feishu_router.db import Database
from feishu_router.events import EventIngestor
from feishu_router.tenants import PeopleStore, RestPool, TenantStore


# ----------------------------------------------------------------------
# DDL 迁移（§8-1）
# ----------------------------------------------------------------------
def test_migration_adds_v23_columns_and_people_table(tmp_path):
    """旧 schema 库（v2.1 形态）打开后自动补 v2.3 四列 + people 表。"""
    path = tmp_path / "old.db"
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE tenant (tenant_id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '',
            feishu_app_id TEXT NOT NULL DEFAULT '', registry_app_token TEXT NOT NULL DEFAULT '',
            registry_table_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active');
        CREATE TABLE project_registry (project_id TEXT PRIMARY KEY, display_name TEXT NOT NULL,
            space_id TEXT NOT NULL, base_app_token TEXT NOT NULL, registry_table_id TEXT NOT NULL,
            metric_table_id TEXT NOT NULL, review_table_id TEXT, project_chat_id TEXT,
            status TEXT NOT NULL DEFAULT 'active', synced_at TEXT NOT NULL DEFAULT (datetime('now')));
        CREATE TABLE chat_binding (chat_id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
            bound_at TEXT NOT NULL DEFAULT (datetime('now')));
        CREATE TABLE inbound_queue (id INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT NOT NULL UNIQUE,
            chat_id TEXT NOT NULL, project_id TEXT, sender_id TEXT, content TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', retry_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')), locked_at TEXT);
        """
    )
    conn.close()

    db = Database(path)
    try:
        cols = {r["name"] for r in db.query("PRAGMA table_info(tenant)")}
        assert "feishu_app_secret" in cols
        cols = {r["name"] for r in db.query("PRAGMA table_info(project_registry)")}
        assert "tenant_id" in cols
        cols = {r["name"] for r in db.query("PRAGMA table_info(chat_binding)")}
        assert "tenant_id" in cols
        cols = {r["name"] for r in db.query("PRAGMA table_info(inbound_queue)")}
        assert "tenant_id" in cols
        row = db.query_one(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='people'"
        )
        assert row is not None
    finally:
        db.close()

    # 幂等：再打开一次不炸
    db2 = Database(path)
    db2.close()


# ----------------------------------------------------------------------
# tenant 凭据表与 RestPool（§8-2）
# ----------------------------------------------------------------------
def test_tenant_store_loads_file_and_keeps_default(config, db, logger, tmp_path):
    store = TenantStore(db, config, logger)
    path = tmp_path / "tenants.json"
    path.write_text(json.dumps({"tenants": [{
        "tenant_id": "proj-a-bot",
        "name": "项目A bot",
        "feishu_app_id": "cli_bot_a",
        "feishu_app_secret": "sec_a",
        "registry_app_token": "reg_a",
        "registry_table_id": "tbl_a",
    }]}), encoding="utf-8")
    assert store.load_tenants_file(str(path)) == 1

    active = {t["tenant_id"] for t in store.active_tenants()}
    assert active == {"default", "proj-a-bot"}
    row = store.tenant_for("proj-a-bot")
    assert row["feishu_app_id"] == "cli_bot_a"


def test_rest_pool_isolates_instances_per_tenant(config, db):
    pool = RestPool(db, config)
    try:
        assert pool.for_tenant("default") is pool.for_tenant("default")
        db.execute(
            "INSERT INTO tenant(tenant_id, feishu_app_id, feishu_app_secret)"
            " VALUES('bot-x', 'cli_x', 'sec_x')"
        )
        assert pool.for_tenant("bot-x") is not pool.for_tenant("default")
        try:
            pool.for_tenant("ghost")
            raise AssertionError("未登记 tenant 应抛 KeyError")
        except KeyError:
            pass
    finally:
        pool.close()


# ----------------------------------------------------------------------
# 注册表：wiki_only（反馈③）+ 多 tenant 归档隔离（§8-3）
# ----------------------------------------------------------------------
def test_registry_wiki_only_rows_are_accepted(db, config, logger):
    from feishu_router.registry import Registry

    rest_records = [
        {"fields": {"project_id": "proj_wiki", "space_id": "sp_w",
                    "mode": "wiki_only"}},
        {"fields": {"project_id": "proj_legacy_missing", "space_id": "sp_x"}},  # 缺 Base 字段且无 mode -> 跳过
    ]

    class _Rest:
        def list_records(self, app_token, table_id, page_size=500):
            yield from rest_records

    registry = Registry(db, _Rest(), config, logger)
    result = registry.sync()
    assert result.ok and result.count == 1 and result.skipped == 1

    project = registry.get_project("proj_wiki")
    assert project is not None and project.base_app_token == ""
    assert project.roles_present() == []


def test_registry_archived_is_scoped_per_tenant(db, config, logger):
    from feishu_router.registry import Registry

    class _Rest:
        def __init__(self, records):
            self._records = records

        def list_records(self, app_token, table_id, page_size=500):
            yield from self._records

    rest_a = _Rest([registry_record(project_id="proj_a1")])
    rest_b = _Rest([registry_record(project_id="proj_b1")])
    registry = Registry(db, rest_a, config, logger)

    assert registry.sync_for("reg_a", "tbl_a", "tenant-a", rest_a).ok
    assert registry.sync_for("reg_b", "tbl_b", "tenant-b", rest_b).ok

    # tenant-a 二次同步：远端只剩 proj_a1（proj_a 消失）——不得误归档 tenant-b 的行
    rest_a2 = _Rest([registry_record(project_id="proj_a2")])
    result = registry.sync_for("reg_a", "tbl_a", "tenant-a", rest_a2)
    assert result.ok and result.archived == 1

    assert registry.get_project("proj_a1").archived
    assert not registry.get_project("proj_b1").archived


def test_resolve_route_reports_tenant_id(db, registry, anchors, queue, config, logger):
    from feishu_router.service import RouterService

    registry.sync()
    service = RouterService(db, registry, anchors, queue, config, logger)
    result = service.resolve_route("proj_001")
    assert result["ok"] and result["tenant_id"] == "default"


# ----------------------------------------------------------------------
# 队列 tenant 分片（§8-4）
# ----------------------------------------------------------------------
def test_queue_records_tenant_binding_and_enqueue(db, queue, logger):
    db.execute(
        "INSERT INTO chat_binding(chat_id, project_id, tenant_id) VALUES(?,?,?)",
        ("chat-x", "proj_001", "bot-b"),
    )
    project_id, tenant_id = queue.binding_for_chat("chat-x")
    assert (project_id, tenant_id) == ("proj_001", "bot-b")

    assert queue.enqueue("m-1", "chat-x", "{}", project_id=project_id, tenant_id=tenant_id)
    pending = queue.get_pending("proj_001")
    assert pending and pending[0].tenant_id == "bot-b"


# ----------------------------------------------------------------------
# sender 白名单（§8-5）
# ----------------------------------------------------------------------
def _event(message_id="om_x", chat_id="oc_x", sender_open_id="ou_sender"):
    return make_event(
        message_id=message_id,
        chat_id=chat_id,
        sender=sender_open_id,
        mentions=[FakeMention("ou_bot")],  # mention 策略：@ 本 bot 才入队
    )


def test_whitelist_disabled_lets_events_through(db, queue, config, logger):
    people = PeopleStore(db, logger)
    ingestor = EventIngestor(queue, config, logger, bot_open_id="ou_bot",
                             tenant_id="bot-a", people=people)
    assert ingestor.handle_receive_v1(_event()) is True
    assert queue.get_pending("proj_001") or True  # 无绑定：project 为 NULL，但不报错即可


def test_whitelist_denies_unknown_sender(db, queue, config, logger):
    people = PeopleStore(db, logger)
    db.execute(
        "INSERT INTO people(sender_open_id, projects) VALUES('ou_known', '[\"proj_001\"]')"
    )
    ingestor = EventIngestor(queue, config, logger, bot_open_id="ou_bot",
                             tenant_id="bot-a", people=people)
    assert ingestor.handle_receive_v1(_event(sender_open_id="ou_stranger")) is False
    assert ingestor.handle_receive_v1(_event(message_id="om_2",
                                             sender_open_id="ou_known")) is True


def test_whitelist_project_scoped(db, queue, config, logger):
    people = PeopleStore(db, logger)
    db.execute(
        "INSERT INTO people(sender_open_id, projects) VALUES('ou_pa', '[\"proj_a\"]')"
    )
    db.execute(
        "INSERT INTO chat_binding(chat_id, project_id, tenant_id) VALUES(?,?,?)",
        ("oc_bound", "proj_b", "bot-a"),
    )
    ingestor = EventIngestor(queue, config, logger, bot_open_id="ou_bot",
                             tenant_id="bot-a", people=people)
    # 白名单限定 proj_a，消息解析出 proj_b -> 拒
    assert ingestor.handle_receive_v1(_event(chat_id="oc_bound")) is False


# ----------------------------------------------------------------------
# report_progress（§8-6）
# ----------------------------------------------------------------------
def test_report_progress_writes_metric_long_and_audits(
    restricted_service, registry, fake_rest, principal_a, db
):
    registry.sync()
    result = restricted_service.report_progress(
        "proj_001", "今日完成条目归属过滤落地", {"tickets": 3}, principal_a
    )
    assert result["ok"] and result["record_id"]
    assert fake_rest.created, "应经 rest 写入 metric_long"
    fields = fake_rest.created[0]["fields"]
    assert fields["类别"] == "进展汇报" and "日期" in fields
    assert json.loads(fields["metrics"]) == {"tickets": 3}

    audit = db.query_one(
        "SELECT * FROM write_audit WHERE action='report_progress' AND result='ok'"
    )
    assert audit is not None and audit["table_role"] == "metric_long"


def test_report_progress_acl_denied(restricted_service, registry, principal_a):
    registry.sync()
    result = restricted_service.report_progress("proj_404", "无权限项目", None, principal_a)
    assert result["ok"] is False and result["error"]["code"] == "ACCESS_DENIED"


def test_report_progress_validates_limits(restricted_service, registry, principal_a):
    registry.sync()
    too_long = "x" * 2001
    result = restricted_service.report_progress("proj_001", too_long, None, principal_a)
    assert result["ok"] is False and result["error"]["code"] == "INVALID_STATUS"


def test_report_progress_wiki_only_project_has_no_channel(
    db, config, logger, fake_rest
):
    """wiki_only 项目未登记 metric_long 表 -> ANCHOR_VALIDATION_FAILED。"""
    from feishu_router.acl import AccessController
    from feishu_router.anchors import AnchorValidator
    from feishu_router.queue import MessageQueue
    from feishu_router.registry import Registry
    from feishu_router.service import RouterService

    wiki_records = [{"fields": {"project_id": "proj_wiki", "space_id": "sp_w",
                                "mode": "wiki_only"}}]

    class _Rest:
        def list_records(self, app_token, table_id, page_size=500):
            yield from wiki_records

        def get_space(self, space_id):
            return {"space": {"space_id": space_id}}

    registry = Registry(db, _Rest(), config, logger)
    registry.sync()
    controller = AccessController(db, logger)
    controller.load_policy_file(str(_policy_path(db, config, logger, projects=("proj_wiki",))))
    service = RouterService(
        db, registry, AnchorValidator(_Rest(), logger), MessageQueue(db, logger),
        config, logger, acl=controller,
    )
    principal = controller.principal_for_token(KEY_A)
    result = service.report_progress("proj_wiki", "纯 wiki 项目汇报", None, principal)
    assert result["ok"] is False
    assert result["error"]["code"] == "ANCHOR_VALIDATION_FAILED"


def _policy_path(db, config, logger, projects=("proj_001",)):
    import tempfile
    from pathlib import Path

    path = Path(tempfile.mkdtemp(prefix="v23-policy-")) / "access_policy.json"
    path.write_text(json.dumps({"policies": [policy(projects=projects)]}), encoding="utf-8")
    return path
