"""测试夹具：内存替身 + 临时 SQLite（表结构同 SPEC §5 / §5 v2.1 增补）。"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

PKG_DIR = Path(__file__).resolve().parents[1]

try:  # 已安装（pip install . / CI）就用已安装的包
    import feishu_router as _feishu_router  # noqa: F401
except ImportError:  # 未安装（本地源码开发）才把仓库根加进 sys.path
    if str(PKG_DIR) not in sys.path:
        sys.path.insert(0, str(PKG_DIR))

from feishu_router.acl import AccessController, hash_key  # noqa: E402
from feishu_router.anchors import AnchorValidator  # noqa: E402
from feishu_router.config import RouterConfig  # noqa: E402
from feishu_router.db import Database  # noqa: E402
from feishu_router.logs import StructuredLogger  # noqa: E402
from feishu_router.queue import MessageQueue  # noqa: E402
from feishu_router.registry import Registry  # noqa: E402
from feishu_router.service import RouterService  # noqa: E402

SPACE_ID = "space_1"
BASE_TOKEN = "base_1"
REGISTRY_TABLE = "tblRegistry"
METRIC_TABLE = "tblMetric"
REVIEW_TABLE = "tblReview"
CHAT_ID = "oc_project_chat"

#: 测试用 access key（仅测试环境，永不出现在仓库的配置里）
KEY_A = "test-access-key-a"
KEY_B = "test-access-key-b"


def registry_record(
    project_id="proj_001",
    display_name="示例项目",
    space_id=SPACE_ID,
    base_app_token=BASE_TOKEN,
    registry_table_id=REGISTRY_TABLE,
    metric_table_id=METRIC_TABLE,
    review_table_id=REVIEW_TABLE,
    project_chat_id=CHAT_ID,
    status="active",
):
    return {
        "record_id": "rec_%s" % project_id,
        "fields": {
            "project_id": project_id,
            "display_name": display_name,
            "space_id": space_id,
            "base_app_token": base_app_token,
            "registry_table_id": registry_table_id,
            "metric_table_id": metric_table_id,
            "review_table_id": review_table_id,
            "project_chat_id": project_chat_id,
            "status": status,
        },
    }


def policy(
    key_id="team-a",
    access_key=KEY_A,
    projects=("proj_001",),
    read_roles=("artifact_registry", "metric_long"),
    write_roles=("metric_long",),
    disabled=False,
    field_allow=None,
):
    """构造一条 ACL 策略（key_sha256 只存哈希，不存明文）。"""
    item = {
        "key_id": key_id,
        "key_sha256": hash_key(access_key),
        "tenant_id": "default",
        "projects": list(projects),
        "read_roles": list(read_roles),
        "write_roles": list(write_roles),
        "disabled": bool(disabled),
    }
    if field_allow is not None:
        item["field_allow"] = field_allow
    return item


class FakeRest:
    """飞书 REST 替身：记录调用次数，便于断言同步与校验次数。"""

    def __init__(self, records=None, spaces=None, apps=None, tables=None, fail_records=False):
        self.records = list(records or [])
        self.spaces = dict(spaces or {})
        self.apps = dict(apps or {})
        self.tables = dict(tables or {})
        self.fail_records = fail_records
        self.calls = {
            "list_records": 0,
            "get_space": 0,
            "get_bitable_app": 0,
            "list_tables": 0,
            "get_bot_info": 0,
            "list_table_records": 0,
            "create_records": 0,
            "update_records": 0,
        }
        #: (app_token, table_id) -> 记录列表
        self.table_records = {}
        #: 写调用留痕
        self.created = []
        self.updated = []
        self.fail_writes = False
        self.not_found_records = set()
        self._seq = 0

    # -- 注册表 / 锚点 --------------------------------------------------
    def list_records(self, app_token, table_id, page_size=500):
        self.calls["list_records"] += 1
        if self.fail_records:
            raise RuntimeError("registry unreachable")
        for record in self.records:
            yield record

    def get_space(self, space_id):
        self.calls["get_space"] += 1
        if space_id not in self.spaces:
            raise RuntimeError("space not found: %s" % space_id)
        return {"space": {"space_id": space_id}}

    def get_bitable_app(self, app_token):
        self.calls["get_bitable_app"] += 1
        if app_token not in self.apps:
            raise RuntimeError("app not found: %s" % app_token)
        return {"app": {"app_token": app_token}}

    def list_tables(self, app_token):
        self.calls["list_tables"] += 1
        return list(self.tables.get(app_token, []))

    def get_bot_info(self):
        # 真实接口返回 {"code":0,"msg":...,"bot":{...}}，没有 data 包装层。
        # 替身必须与真实形状一致，否则测试测不到线上会踩的坑。
        self.calls["get_bot_info"] += 1
        return {
            "code": 0,
            "msg": "ok",
            "bot": {"activate_status": 2, "app_name": "test-bot", "open_id": "ou_bot"},
        }

    # -- 受控读写（SPEC v2.1）------------------------------------------
    def list_table_records(
        self, app_token, table_id, page_size=50, filter=None, view_id=None
    ):
        self.calls["list_table_records"] += 1
        items = list(self.table_records.get((app_token, table_id), []))
        if filter:
            items = [
                item
                for item in items
                if all(
                    str(value) in json.dumps(item.get("fields") or {}, ensure_ascii=False)
                    for value in (filter.get("conditions") or [])
                )
            ]
        return {
            "items": items[:page_size],
            "has_more": len(items) > page_size,
            "page_token": "",
            "total": len(items),
        }

    def create_records(self, app_token, table_id, records):
        self.calls["create_records"] += 1
        if self.fail_writes:
            raise RuntimeError("bitable write rejected")
        ids = []
        for fields in records:
            self._seq += 1
            record_id = "rec_new_%d" % self._seq
            entry = {
                "app_token": app_token,
                "table_id": table_id,
                "record_id": record_id,
                "fields": dict(fields),
            }
            self.created.append(entry)
            self.table_records.setdefault((app_token, table_id), []).append(
                {"record_id": record_id, "fields": dict(fields)}
            )
            ids.append(record_id)
        return ids

    def update_records(self, app_token, table_id, records):
        self.calls["update_records"] += 1
        if self.fail_writes:
            raise RuntimeError("bitable write rejected")
        ids = []
        for item in records:
            record_id = item["record_id"]
            if record_id in self.not_found_records:
                raise RuntimeError("record not found: %s" % record_id)
            self.updated.append(
                {
                    "app_token": app_token,
                    "table_id": table_id,
                    "record_id": record_id,
                    "fields": dict(item["fields"]),
                }
            )
            ids.append(record_id)
        return ids


class FakeUserId:
    def __init__(self, open_id):
        self.open_id = open_id


class FakeMention:
    def __init__(self, open_id):
        self.id = FakeUserId(open_id)
        self.key = "@_user_1"
        self.name = "bot"


class FakeMessage:
    def __init__(self, message_id, chat_id, chat_type="group", mentions=None, content='{"text":"hello"}'):
        self.message_id = message_id
        self.chat_id = chat_id
        self.chat_type = chat_type
        self.message_type = "text"
        self.content = content
        self.mentions = list(mentions or [])
        self.create_time = 1700000000000


class FakeSender:
    def __init__(self, open_id):
        self.sender_id = FakeUserId(open_id)
        self.sender_type = "user"


class FakeEventData:
    def __init__(self, message, sender):
        self.message = message
        self.sender = sender


class FakeP2:
    def __init__(self, event):
        self.event = event


def make_event(
    message_id="om_1",
    chat_id="oc_1",
    chat_type="group",
    mentions=None,
    content='{"text":"hello"}',
    sender="ou_user",
):
    message = FakeMessage(message_id, chat_id, chat_type, mentions, content)
    return FakeP2(FakeEventData(message, FakeSender(sender)))


@pytest.fixture
def logger():
    return StructuredLogger(stream=io.StringIO(), level="DEBUG")


@pytest.fixture
def config(tmp_path):
    return RouterConfig(
        app_id="cli_test",
        app_secret="test_secret_value",
        db_path=tmp_path / "router.db",
        transport="stdio",
        group_policy="mention",
        registry_app_token="reg_token",
        registry_table_id="reg_table",
        registry_sync_interval=300,
        anchor_cache_ttl=60,
    )


@pytest.fixture
def db(config):
    database = Database(config.db_path)
    yield database
    database.close()


@pytest.fixture
def fake_rest():
    return FakeRest(
        records=[registry_record()],
        spaces={SPACE_ID: True},
        apps={BASE_TOKEN: True},
        tables={
            BASE_TOKEN: [
                {"table_id": REGISTRY_TABLE},
                {"table_id": METRIC_TABLE},
                {"table_id": REVIEW_TABLE},
            ]
        },
    )


@pytest.fixture
def registry(db, fake_rest, config, logger):
    return Registry(db, fake_rest, config, logger)


@pytest.fixture
def anchors(fake_rest, logger):
    return AnchorValidator(fake_rest, logger, ttl_seconds=60)


@pytest.fixture
def queue(db, logger):
    return MessageQueue(db, logger)


@pytest.fixture
def service(db, registry, anchors, queue, config, logger):
    return RouterService(db, registry, anchors, queue, config, logger)


# ----------------------------------------------------------------------
# ACL 相关夹具（SPEC v2.1）
# ----------------------------------------------------------------------
@pytest.fixture
def policy_file(tmp_path):
    """写一份 ACL 策略文件，返回路径。"""

    def _make(policies, name="access_policy.json"):
        path = tmp_path / name
        path.write_text(
            json.dumps({"policies": policies}, ensure_ascii=False), encoding="utf-8"
        )
        return path

    return _make


@pytest.fixture
def acl(db, logger):
    return AccessController(db, logger)


@pytest.fixture
def restricted_service(db, registry, anchors, queue, config, logger, policy_file):
    """受限模式服务：只装载一条 team-a 策略（proj_001 可读可写）。"""
    controller = AccessController(db, logger)
    controller.load_policy_file(str(policy_file([policy()])))
    return RouterService(db, registry, anchors, queue, config, logger, acl=controller)


@pytest.fixture
def principal_a(restricted_service):
    return restricted_service.acl.principal_for_token(KEY_A)
