"""机器人身份解析（SPEC §6.1 群策略 mention 的前提）。

背景：/open-apis/bot/v3/info 的真实返回体是
    {"code":0,"msg":"ok","bot":{"activate_status":2,"app_name":...,"open_id":"ou_xxx"}}
bot 对象挂在**顶层**的 bot 键下，**没有 data 包装层**。
早期实现用只取 data 层的 _request()，结果恒为空 dict，bot open_id 永远取不到。

本文件锁住两条口径：

1. 解析层要能从真实形状里取出 open_id；
2. **取不到就报错，不降级**——群「mention」策略不允许退化成「任何 @ 都算」，
   否则整群闲聊会被灌进队列（与 SPEC §6.1「群聊消息默认只处理 @机器人 的消息」不符）。

下面的应用名与 open_id 都是通用占位值，不对应任何真实应用。
"""

from __future__ import annotations

import pytest
from conftest import FakeMention, make_event

from feishu_router.events import BotIdentityUnavailable, EventIngestor
from feishu_router.queue import MessageQueue
from feishu_router.rest import FeishuRest, bot_open_id_of

#: 通用占位值：不对应任何真实应用
BOT_OPEN_ID = "ou_example_bot_open_id"

REAL_BOT_PAYLOAD = {
    "code": 0,
    "msg": "ok",
    "bot": {
        "activate_status": 2,
        "app_name": "示例应用 · 项目协作",
        "open_id": BOT_OPEN_ID,
    },
}


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeHttpClient:
    """最小 httpx 替身：只实现 rest.py 用到的 post/get。"""

    def __init__(self, bot_payload):
        self._bot_payload = bot_payload
        self.paths = []

    def post(self, path, json=None):
        return FakeResponse(
            {"code": 0, "msg": "ok", "tenant_access_token": "t-xxx", "expire": 7200}
        )

    def get(self, path, headers=None):
        self.paths.append(path)
        return FakeResponse(self._bot_payload)


def test_bot_open_id_from_real_payload_shape():
    """真实返回体：bot 挂在顶层，取 open_id。"""
    assert bot_open_id_of(REAL_BOT_PAYLOAD) == BOT_OPEN_ID


def test_bot_open_id_from_flat_and_data_shapes():
    """bot 平铺、或裹在 data 下也认，调用方不必再判一次结构。"""
    assert bot_open_id_of({"open_id": "ou_flat"}) == "ou_flat"
    assert bot_open_id_of({"data": {"open_id": "ou_data"}}) == "ou_data"


def test_bot_open_id_missing_returns_empty_string():
    """解析层只负责如实返回：取不到就是空串，由上层决定怎么处理（这里是不放行）。"""
    assert bot_open_id_of({}) == ""
    assert bot_open_id_of(None) == ""
    assert bot_open_id_of({"code": 0, "msg": "ok"}) == ""


def test_rest_get_bot_info_returns_bot_object_not_empty():
    """REST 层必须剥出 bot 对象：走只取 data 层的 _request() 会得到空 dict。"""
    client = FakeHttpClient(REAL_BOT_PAYLOAD)
    rest = FeishuRest("cli_test", "secret", http_client=client)
    info = rest.get_bot_info()
    assert info["open_id"] == BOT_OPEN_ID
    assert bot_open_id_of(info) == BOT_OPEN_ID
    assert "/open-apis/bot/v3/info" in client.paths


def test_mention_policy_only_accepts_messages_at_the_bot(db, config, logger):
    """bot 身份解析出来后，@别人的群消息必须被跳过。"""
    queue = MessageQueue(db, logger)
    bot_open_id = bot_open_id_of(REAL_BOT_PAYLOAD)
    assert bot_open_id == BOT_OPEN_ID
    ingestor = EventIngestor(queue, config, logger, bot_open_id=bot_open_id)

    at_other = make_event(
        message_id="om_other", chat_id="oc_1", mentions=[FakeMention("ou_someone_else")]
    )
    assert ingestor.handle_receive_v1(at_other) is False
    assert len(db.query("SELECT * FROM inbound_queue")) == 0

    at_bot = make_event(
        message_id="om_bot", chat_id="oc_1", mentions=[FakeMention(bot_open_id)]
    )
    assert ingestor.handle_receive_v1(at_bot) is True
    assert len(db.query("SELECT * FROM inbound_queue")) == 1

def test_group_message_rejected_when_bot_identity_unresolved(db, config, logger):
    """取不到 bot open_id 时，群消息必须报错并被拒绝，不能当成 @机器人。"""
    queue = MessageQueue(db, logger)
    ingestor = EventIngestor(queue, config, logger)  # 没有 bot_open_id

    event = make_event(
        message_id="om_no_identity", chat_id="oc_1", mentions=[FakeMention("ou_someone_else")]
    )
    assert ingestor.handle_receive_v1(event) is False
    assert len(db.query("SELECT * FROM inbound_queue")) == 0

    log = logger.stream.getvalue()
    assert "bot_identity_unavailable" in log
    assert "ERROR" in log


def test_mentions_bot_raises_when_identity_unresolved(db, config, logger):
    """判定入口本身抛错：宁可失败，也不返回「有 @ 就算」。"""
    queue = MessageQueue(db, logger)
    ingestor = EventIngestor(queue, config, logger)

    with pytest.raises(BotIdentityUnavailable):
        ingestor._mentions_bot([FakeMention("ou_someone_else")])


def test_p2p_message_unaffected_when_bot_identity_unresolved(db, config, logger):
    """私聊不走 @ 判定：身份没解析出来也不该被牵连。"""
    queue = MessageQueue(db, logger)
    ingestor = EventIngestor(queue, config, logger)

    event = make_event(message_id="om_p2p", chat_id="oc_p2p", chat_type="p2p")
    assert ingestor.handle_receive_v1(event) is True
    assert len(db.query("SELECT * FROM inbound_queue")) == 1
