"""§11.1 单元测试（7 条，逐条对应 SPEC §11.1）。"""

from __future__ import annotations

from conftest import BASE_TOKEN, METRIC_TABLE, REGISTRY_TABLE, SPACE_ID, registry_record


def test_resolve_route_unknown_project_returns_project_not_found(service, registry):
    """1. resolve_route 对不存在的 project_id 返回 PROJECT_NOT_FOUND。"""
    registry.sync()
    result = service.resolve_route("proj_999")
    assert result["ok"] is False
    assert result["error"]["code"] == "PROJECT_NOT_FOUND"


def test_resolve_route_archived_project_returns_project_archived(service, registry, fake_rest):
    """2. resolve_route 对 archived 项目返回 PROJECT_ARCHIVED。"""
    fake_rest.records = [registry_record(status="archived")]
    registry.sync()
    result = service.resolve_route("proj_001")
    assert result["ok"] is False
    assert result["error"]["code"] == "PROJECT_ARCHIVED"


def test_resolve_route_anchor_failure_returns_anchor_validation_failed(
    service, registry, fake_rest
):
    """3. resolve_route 在锚点校验失败时返回 ANCHOR_VALIDATION_FAILED。"""
    registry.sync()
    fake_rest.spaces.pop(SPACE_ID)
    result = service.resolve_route("proj_001")
    assert result["ok"] is False
    assert result["error"]["code"] == "ANCHOR_VALIDATION_FAILED"


def test_bind_chat_conflicts_by_default_and_overwrite_succeeds(service, registry):
    """4. bind_chat_to_project 默认冲突拒绝，overwrite=true 成功覆盖。"""
    registry.sync()
    first = service.bind_chat_to_project("oc_1", "proj_001")
    assert first["ok"] is True
    assert first["overwritten"] is False

    conflict = service.bind_chat_to_project("oc_1", "proj_001")
    assert conflict["ok"] is False
    assert conflict["error"]["code"] == "BINDING_CONFLICT"
    assert "proj_001" in conflict["error"]["message"]

    registry.sync()
    registry._db.execute(
        "INSERT OR REPLACE INTO project_registry("
        "project_id, display_name, space_id, base_app_token, registry_table_id,"
        " metric_table_id, status) VALUES('proj_002','二号',?,?,?,?,'active')",
        (SPACE_ID, BASE_TOKEN, REGISTRY_TABLE, METRIC_TABLE),
    )
    forced = service.bind_chat_to_project("oc_1", "proj_002", overwrite=True)
    assert forced["ok"] is True
    assert forced["overwritten"] is True
    assert forced["project_id"] == "proj_002"


def test_get_pending_messages_returns_distinct_batches(service, db, registry, logger):
    """5. get_pending_messages 连续两次调用返回不同批次，不重复。"""
    from feishu_router.queue import MessageQueue

    registry.sync()
    queue = MessageQueue(db, logger)
    for index in range(3):
        queue.enqueue(
            message_id="om_%d" % index,
            chat_id="oc_1",
            content="c%d" % index,
            project_id="proj_001",
        )

    first = service.get_pending_messages(project_id="proj_001", limit=2)
    assert first["ok"] is True
    assert first["count"] == 2

    second = service.get_pending_messages(project_id="proj_001", limit=2)
    assert second["ok"] is True
    assert second["count"] == 1
    first_ids = {m["message_id"] for m in first["messages"]}
    second_ids = {m["message_id"] for m in second["messages"]}
    assert not (first_ids & second_ids)


def test_list_projects_does_not_leak_resource_identifiers(service, registry):
    """6. list_projects 返回结果中不包含 space_id / base_app_token / table_id。"""
    registry.sync()
    result = service.list_projects()
    assert result["ok"] is True
    assert result["count"] == 1
    project = result["projects"][0]
    assert set(project.keys()) == {"project_id", "display_name", "status", "synced_at"}
    forbidden = {"space_id", "base_app_token", "registry_table_id", "metric_table_id",
                 "review_table_id", "tables"}
    assert not (forbidden & set(project.keys()))


def test_registry_sync_adds_then_archives_missing_projects(registry, fake_rest):
    """7. 飞书侧新增项目后写入本地；删除后 status 变 archived 而非删除。"""
    fake_rest.records = [registry_record(project_id="proj_001")]
    registry.sync()
    assert registry.get_project("proj_001") is not None

    fake_rest.records = [
        registry_record(project_id="proj_001"),
        registry_record(project_id="proj_002", display_name="二号项目"),
    ]
    registry.sync()
    assert registry.get_project("proj_002") is not None

    fake_rest.records = [registry_record(project_id="proj_001")]
    registry.sync()
    removed = registry.get_project("proj_002")
    assert removed is not None, "项目不得被删除"
    assert removed.status == "archived"
