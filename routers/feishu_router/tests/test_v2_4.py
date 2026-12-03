"""SPEC v2.4 增补验证：project_registry 复合主键（两级注册表并存）。

对应 dev-docs/SPEC_v2.4_addendum.md §6 验证清单（D59 验收判据 1/2/3/7/8）。
"""
from __future__ import annotations

import json
import sqlite3

from conftest import (
    KEY_A,
    registry_record,
)
from feishu_router.db import Database
from feishu_router.registry import Registry


class _Rest:
    """按租户返回不同注册表内容的替身。"""

    def __init__(self, records):
        self._records = records

    def list_records(self, app_token, table_id, page_size=500):
        yield from self._records


# ----------------------------------------------------------------------
# 迁移（§6-1）
# ----------------------------------------------------------------------
def _make_v23_db(path):
    """v2.3 形态：单列主键 + tenant_id 列。"""
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE project_registry (
            project_id TEXT PRIMARY KEY, display_name TEXT NOT NULL,
            space_id TEXT NOT NULL, base_app_token TEXT NOT NULL,
            registry_table_id TEXT NOT NULL, metric_table_id TEXT NOT NULL,
            review_table_id TEXT, project_chat_id TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            synced_at TEXT NOT NULL DEFAULT (datetime('now')),
            tenant_id TEXT NOT NULL DEFAULT 'default');
        INSERT INTO project_registry(project_id, display_name, space_id,
            base_app_token, registry_table_id, metric_table_id, tenant_id)
            VALUES('proj_001', '示例', 'sp_1', 'base_1', 'tblR', 'tblM', 'default');
        """
    )
    conn.close()


def test_migration_to_composite_pk_preserves_rows(tmp_path):
    path = tmp_path / "v23.db"
    _make_v23_db(path)

    db = Database(path)
    try:
        info = db.query("PRAGMA table_info(project_registry)")
        pk_cols = [r["name"] for r in sorted(info, key=lambda r: r["pk"]) if r["pk"]]
        assert pk_cols == ["tenant_id", "project_id"]
        row = db.query_one(
            "SELECT * FROM project_registry WHERE project_id='proj_001'"
        )
        assert row is not None and row["tenant_id"] == "default"
        assert row["display_name"] == "示例"  # 数据无损
    finally:
        db.close()

    # 幂等：再开一次不炸、不重复迁移
    db2 = Database(path)
    db2.close()


# ----------------------------------------------------------------------
# 两行并存（§6-2，D59 判据 1）
# ----------------------------------------------------------------------
def test_two_tenants_same_project_coexist(db, config, logger):
    registry = Registry(db, _Rest([]), config, logger)
    rest_meta = _Rest([registry_record(project_id="proj_001", display_name="汇总行")])
    rest_branch = _Rest([registry_record(project_id="proj_001", display_name="项目行")])

    assert registry.sync_for("reg_meta", "tbl_meta", "default", rest_meta).ok
    assert registry.sync_for("reg_a", "tbl_a", "proj001", rest_branch).ok

    rows = db.query(
        "SELECT tenant_id, display_name FROM project_registry"
        " WHERE project_id='proj_001' ORDER BY tenant_id"
    )
    assert [(r["tenant_id"], r["display_name"]) for r in rows] == [
        ("default", "汇总行"),
        ("proj001", "项目行"),
    ]

    # 判据 2：tenant-scoped 读取各回各行
    assert registry.get_project("proj_001", "default").display_name == "汇总行"
    assert registry.get_project("proj_001", "proj001").display_name == "项目行"

    # 再同步 default 不覆盖分支行（v2.3 的 INSERT OR REPLACE 会覆盖）
    assert registry.sync_for("reg_meta", "tbl_meta", "default", rest_meta).ok
    assert registry.get_project("proj_001", "proj001").display_name == "项目行"


# ----------------------------------------------------------------------
# 同租户重复声明即报错（§6-4）
# ----------------------------------------------------------------------
def test_duplicate_project_in_one_batch_fails(db, config, logger):
    rest = _Rest([
        registry_record(project_id="proj_001"),
        registry_record(project_id="proj_001", display_name="重复行"),
    ])
    registry = Registry(db, rest, config, logger)
    result = registry.sync_for("reg_a", "tbl_a", "proj001", rest)
    assert not result.ok
    assert "proj001" in result.error and "proj_001" in result.error


# ----------------------------------------------------------------------
# 归档留痕（§6-5）
# ----------------------------------------------------------------------
def test_archive_writes_audit(db, config, logger):
    registry = Registry(db, _Rest([registry_record(project_id="proj_001")]), config, logger)
    assert registry.sync_for("reg_a", "tbl_a", "proj001",
                             _Rest([registry_record(project_id="proj_001")])).ok
    # 第二次同步：远端空了 -> proj_001 归档并留痕
    result = registry.sync_for("reg_a", "tbl_a", "proj001", _Rest([]))
    assert result.ok and result.archived == 1
    audit = db.query_one(
        "SELECT * FROM write_audit WHERE action='registry_archive'"
        " AND project_id='proj_001' AND tenant_id='proj001'"
    )
    assert audit is not None and audit["result"] == "ok"


# ----------------------------------------------------------------------
# resolve_route 的 tenant_id 与 principal 一致（§6-3，D59 判据 3/7）
# ----------------------------------------------------------------------
def test_resolve_route_tenant_matches_principal(
    db, config, logger, tmp_path
):
    from feishu_router.acl import AccessController
    from feishu_router.anchors import AnchorValidator
    from feishu_router.queue import MessageQueue
    from feishu_router.service import RouterService
    from conftest import FakeRest, hash_key

    fake = FakeRest(
        records=[registry_record(project_id="proj_001")],
        spaces={"space_1": True},
        apps={"base_1": True},
        tables={"base_1": [{"table_id": "tblRegistry"},
                           {"table_id": "tblMetric"}, {"table_id": "tblReview"}]},
    )
    registry = Registry(db, fake, config, logger)
    assert registry.sync_for("reg_a", "tbl_a", "proj001", fake).ok

    controller = AccessController(db, logger)
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps({"policies": [{
        "key_id": "branch", "key_sha256": hash_key(KEY_A),
        "tenant_id": "proj001", "projects": ["proj_001"],
        "read_roles": ["artifact_registry", "metric_long", "wiki"],
        "write_roles": ["metric_long", "wiki"],
    }]}), encoding="utf-8")
    controller.load_policy_file(str(policy_path))
    service = RouterService(
        db, registry, AnchorValidator(fake, logger), MessageQueue(db, logger),
        config, logger, acl=controller,
    )
    principal = controller.principal_for_token(KEY_A)
    assert principal.tenant_id == "proj001"

    result = service.resolve_route("proj_001", principal)
    assert result["ok"] and result["tenant_id"] == "proj001"

    # 判据 7：分支租户调别的项目 -> ACCESS_DENIED（且不区分项目是否存在）
    other = service.resolve_route("proj_002", principal)
    assert other["ok"] is False and other["error"]["code"] == "ACCESS_DENIED"
