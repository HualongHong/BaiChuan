"""§11.2 集成测试（4 条，逐条对应 SPEC §11.2）。"""

from __future__ import annotations

import time

from conftest import CHAT_ID, FakeMention, make_event

from feishu_router.db import Database
from feishu_router.events import EventIngestor
from feishu_router.queue import MessageQueue


def test_duplicate_message_id_queued_once(db, config, logger):
    """1. 模拟飞书事件插入同一 message_id 两次，队列中只存在一条记录。"""
    queue = MessageQueue(db, logger)
    ingestor = EventIngestor(queue, config, logger, bot_open_id="ou_bot")
    event = make_event(message_id="om_same", chat_id="oc_1", mentions=[FakeMention("ou_bot")])
    assert ingestor.handle_receive_v1(event) is True
    assert ingestor.handle_receive_v1(event) is False
    assert len(db.query("SELECT * FROM inbound_queue")) == 1


def test_get_pending_transitions_pending_to_processing(service, db, config, logger):
    """2. get_pending_messages 拉取后，消息状态从 pending 变为 processing。"""
    queue = MessageQueue(db, logger)
    queue.enqueue(
        message_id="om_p",
        chat_id="oc_1",
        content="hello",
        project_id="proj_001",
    )
    result = service.get_pending_messages(project_id="proj_001")
    assert result["ok"] is True
    assert result["count"] == 1
    row = db.query_one("SELECT status, locked_at FROM inbound_queue WHERE message_id='om_p'")
    assert row["status"] == "processing"
    assert row["locked_at"] is not None


def test_restart_does_not_revert_processing_to_pending(tmp_path, logger):
    """3. 进程重启后，processing 状态的消息不自动回退为 pending。"""
    db_path = tmp_path / "restart.db"
    first = Database(db_path)
    queue = MessageQueue(first, logger)
    queue.enqueue(message_id="om_r", chat_id="oc_1", content="x", project_id="proj_001")
    queue.get_pending("proj_001")
    first.close()

    second = Database(db_path)
    try:
        row = second.query_one("SELECT status FROM inbound_queue WHERE message_id='om_r'")
        assert row["status"] == "processing", "重启不得把 processing 回退成 pending"
        reopened = MessageQueue(second, logger)
        assert reopened.get_pending("proj_001") == []
    finally:
        second.close()


def test_binding_backfills_queued_messages_asynchronously(service, db, registry, logger):
    """4. 先插入无绑定的消息，再调用 bind_chat_to_project，project_id 被异步回填。"""
    registry.sync()
    queue = MessageQueue(db, logger)
    queue.enqueue(message_id="om_b", chat_id=CHAT_ID, content="hello")
    row = db.query_one("SELECT project_id FROM inbound_queue WHERE message_id='om_b'")
    assert row["project_id"] is None

    result = service.bind_chat_to_project(CHAT_ID, "proj_001")
    assert result["ok"] is True

    deadline = time.time() + 5.0
    while time.time() < deadline:
        row = db.query_one("SELECT project_id FROM inbound_queue WHERE message_id='om_b'")
        if row["project_id"] == "proj_001":
            break
        time.sleep(0.05)
    assert row["project_id"] == "proj_001", "绑定后应异步回填 project_id"
