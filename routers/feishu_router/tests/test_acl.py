"""SPEC v2.1 增补 §8 的新测试（ACL / 句柄化 / 写工具 / 审计 / 回归护栏）。

其中 2 条身份测试（HTTP Bearer）在 test_transport.py。
"""

from __future__ import annotations

import json

from conftest import (
    BASE_TOKEN,
    KEY_A,
    KEY_B,
    METRIC_TABLE,
    REGISTRY_TABLE,
    REVIEW_TABLE,
    policy,
    registry_record,
)

from feishu_router.acl import AccessController
from feishu_router.service import RouterService


# ----------------------------------------------------------------------
# ACL（4 条）
# ----------------------------------------------------------------------
def test_acl_without_key_returns_access_denied(restricted_service):
    """1. 受限模式下无 key 调用 -> ACCESS_DENIED。"""
    result = restricted_service.resolve_route("proj_001")
    assert result["ok"] is False
    assert result["error"]["code"] == "ACCESS_DENIED"


def test_acl_project_not_in_allowlist_returns_access_denied(
    restricted_service, registry, fake_rest
):
    """2. 项目存在但不在白名单 -> ACCESS_DENIED。"""
    fake_rest.records = [
        registry_record(),
        registry_record(project_id="proj_002", display_name="示例项目二"),
    ]
    registry.sync()
    result = restricted_service.resolve_route("proj_002")
    assert result["ok"] is False
    assert result["error"]["code"] == "ACCESS_DENIED"


def test_acl_readonly_identity_cannot_use_write_tools(
    db, registry, anchors, queue, config, logger, policy_file
):
    """3. 只读身份调用写工具 -> ACCESS_DENIED。"""
    controller = AccessController(db, logger)
    controller.load_policy_file(
        str(policy_file([policy(key_id="team-ro", access_key=KEY_B, write_roles=())]))
    )
    service = RouterService(db, registry, anchors, queue, config, logger, acl=controller)
    registry.sync()
    readonly = controller.principal_for_token(KEY_B)

    result = service.append_record("proj_001", "metric_long", {"名称": "值"}, readonly)
    assert result["ok"] is False
    assert result["error"]["code"] == "ACCESS_DENIED"


def test_acl_denied_is_indistinguishable_from_missing_project(
    restricted_service, registry, fake_rest
):
    """4. 越权项目与不存在的项目，错误码不可区分。"""
    fake_rest.records = [
        registry_record(),
        registry_record(project_id="proj_002", display_name="示例项目二"),
    ]
    registry.sync()

    forbidden = restricted_service.resolve_route("proj_002")
    missing = restricted_service.resolve_route("proj_999")

    assert forbidden["ok"] is False
    assert missing["ok"] is False
    assert forbidden["error"]["code"] == missing["error"]["code"] == "ACCESS_DENIED"


# ----------------------------------------------------------------------
# 句柄化（1 条）
# ----------------------------------------------------------------------
def test_resolve_route_returns_handles_not_identifiers(
    restricted_service, registry, principal_a
):
    """5. resolve_route 返回体不含 base_app_token / table_id，含 capabilities。"""
    registry.sync()
    result = restricted_service.resolve_route("proj_001", principal_a)
    assert result["ok"] is True

    assert "capabilities" in result
    assert "base_app_token" not in result
    assert "table_id" not in result

    blob = json.dumps(result, ensure_ascii=False)
    assert BASE_TOKEN not in blob
    assert REGISTRY_TABLE not in blob
    assert METRIC_TABLE not in blob
    assert REVIEW_TABLE not in blob

    entry = result["tables"]["metric_long"]
    assert entry["role"] == "metric_long"
    assert entry["ref"].startswith("h_")
    assert "read:metric_long" in result["capabilities"]
    assert "write:metric_long" in result["capabilities"]


# ----------------------------------------------------------------------
# 写工具（3 条）
# ----------------------------------------------------------------------
def test_append_record_only_writes_allowed_role(
    restricted_service, registry, fake_rest, principal_a
):
    """6. append_record 只写 ACL 允许的角色。"""
    registry.sync()

    allowed = restricted_service.append_record(
        "proj_001", "metric_long", {"名称": "值"}, principal_a
    )
    assert allowed["ok"] is True
    assert allowed["table_role"] == "metric_long"
    assert fake_rest.created
    assert fake_rest.created[0]["table_id"] == METRIC_TABLE

    denied = restricted_service.append_record(
        "proj_001", "artifact_registry", {"名称": "值"}, principal_a
    )
    assert denied["ok"] is False
    assert denied["error"]["code"] == "ACCESS_DENIED"


def test_append_record_drops_fields_outside_whitelist(
    db, registry, anchors, queue, config, logger, policy_file, fake_rest
):
    """7. 非白名单字段被剔除（只列字段名，不列字段值）。"""
    controller = AccessController(db, logger)
    controller.load_policy_file(
        str(
            policy_file(
                [policy(field_allow={"metric_long": ["名称"]})]
            )
        )
    )
    service = RouterService(db, registry, anchors, queue, config, logger, acl=controller)
    registry.sync()
    principal = controller.principal_for_token(KEY_A)

    result = service.append_record(
        "proj_001", "metric_long", {"名称": "A", "机密列": "B"}, principal
    )
    assert result["ok"] is True
    assert result["fields_dropped"] == ["机密列"]
    assert fake_rest.created[0]["fields"] == {"名称": "A"}


def test_update_record_with_invalid_record_id_returns_structured_error(
    restricted_service, registry, fake_rest, principal_a
):
    """8. update_record 非法 record_id 返回结构化错误。"""
    registry.sync()
    fake_rest.not_found_records.add("rec_missing")

    result = restricted_service.update_record(
        "proj_001", "metric_long", "rec_missing", {"名称": "x"}, principal_a
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_STATUS"
    assert result["error"]["message"]


# ----------------------------------------------------------------------
# 审计（1 条）
# ----------------------------------------------------------------------
def test_write_audit_row_contains_metadata_only(
    restricted_service, registry, db, principal_a
):
    """9. 写成功后 write_audit 落一行，且该行不含字段值。"""
    registry.sync()
    result = restricted_service.append_record(
        "proj_001", "metric_long", {"名称": "机密值"}, principal_a
    )
    assert result["ok"] is True

    rows = db.query("SELECT * FROM write_audit")
    assert len(rows) == 1
    row = rows[0]
    assert row["action"] == "append"
    assert row["result"] == "ok"
    assert row["project_id"] == "proj_001"
    assert row["table_role"] == "metric_long"
    assert row["key_id"] == "team-a"

    blob = json.dumps(
        {key: row[key] for key in row.keys()}, ensure_ascii=False, default=str
    )
    assert "机密值" not in blob


# ----------------------------------------------------------------------
# 回归护栏（1 条）
# ----------------------------------------------------------------------
def test_list_projects_only_returns_visible_projects(
    restricted_service, registry, fake_rest, principal_a
):
    """12. list_projects 只返回本 principal 可见的项目（跨项目隔离）。"""
    fake_rest.records = [
        registry_record(),
        registry_record(project_id="proj_002", display_name="示例项目二"),
    ]
    registry.sync()

    result = restricted_service.list_projects("all", principal_a)
    assert result["ok"] is True
    assert [p["project_id"] for p in result["projects"]] == ["proj_001"]
    assert result["count"] == 1
