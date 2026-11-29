"""SPEC v2.2 §7 验证：wiki/docx 受控工具的 ACL、返回体、审计与写纪律。

替身策略：FakeRest 子类补 wiki/docx 假实现，不改动 conftest 的既有替身
（避免影响 v2.0/v2.1 用例的调用计数断言）。
"""

from __future__ import annotations

import pytest

from feishu_router.acl import AccessController
from feishu_router.service import DOCS_LINE_MAX

from conftest import (
    BASE_TOKEN,
    KEY_A,
    REGISTRY_TABLE,
    REVIEW_TABLE,
    SPACE_ID,
    METRIC_TABLE,
    FakeRest,
    policy,
    registry_record,
)


class FakeWikiRest(FakeRest):
    """在既有 bitable 替身上补 wiki/docx 假实现。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.calls.update({
            "wiki_list_nodes": 0,
            "wiki_create_node": 0,
            "wiki_update_node_title": 0,
            "wiki_tree": 0,
            "docx_raw_content": 0,
            "docx_append_text": 0,
            "docx_replace_text": 0,
        })
        #: (space_id, parent) -> 节点列表
        self.wiki_nodes = {}
        self.created_nodes = []
        self.appended = []
        self.replaced = []
        self.docs = {}
        self.fail_wiki = False

    def wiki_list_nodes(self, space_id, parent_node_token=""):
        self.calls["wiki_list_nodes"] += 1
        if self.fail_wiki:
            raise RuntimeError("wiki unreachable")
        return list(self.wiki_nodes.get((space_id, parent_node_token), []))

    def wiki_create_node(self, space_id, title, parent_node_token="", obj_type="docx"):
        self.calls["wiki_create_node"] += 1
        if self.fail_wiki:
            raise RuntimeError("wiki unreachable")
        node = {
            "space_id": space_id,
            "node_token": "nd_%s_%d" % (space_id, len(self.created_nodes) + 1),
            "obj_token": "doc_%d" % (len(self.created_nodes) + 1),
            "obj_type": obj_type,
            "title": title,
            "parent_node_token": parent_node_token,
            "node_type": "origin",
        }
        self.created_nodes.append(node)
        return {"node": node}

    def wiki_update_node_title(self, space_id, node_token, title):
        self.calls["wiki_update_node_title"] += 1
        if self.fail_wiki:
            raise RuntimeError("wiki unreachable")
        return {"node": {"node_token": node_token, "title": title}}

    def wiki_tree(self, space_id):
        self.calls["wiki_tree"] += 1
        if self.fail_wiki:
            raise RuntimeError("wiki unreachable")
        out = []

        def walk(parent):
            for node in self.wiki_nodes.get((space_id, parent), []):
                out.append(node)
                if node.get("has_child"):
                    walk(node["node_token"])

        walk("")
        return out

    def docx_raw_content(self, document_id):
        self.calls["docx_raw_content"] += 1
        if self.fail_wiki:
            raise RuntimeError("wiki unreachable")
        return self.docs.get(document_id, "")

    def docx_append_text(self, document_id, lines):
        self.calls["docx_append_text"] += 1
        if self.fail_wiki:
            raise RuntimeError("wiki unreachable")
        kept = [line[:2000] for line in lines if line.strip()]
        self.appended.append((document_id, kept))
        return len(kept)

    def docx_replace_text(self, document_id, lines):
        self.calls["docx_replace_text"] += 1
        if self.fail_wiki:
            raise RuntimeError("wiki unreachable")
        self.replaced.append((document_id, list(lines)))


@pytest.fixture
def wiki_rest():
    rest = FakeWikiRest(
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
    rest.wiki_nodes = {
        (SPACE_ID, ""): [
            {"node_token": "nd_root", "obj_token": "doc_root", "obj_type": "docx",
             "title": "根", "has_child": True},
        ],
        (SPACE_ID, "nd_root"): [
            {"node_token": "nd_child", "obj_token": "doc_child", "obj_type": "docx",
             "title": "子", "has_child": False},
        ],
    }
    rest.docs = {"doc_child": "第一行\n第二行"}
    return rest


@pytest.fixture
def wiki_service(db, wiki_rest, config, logger):
    from feishu_router.anchors import AnchorValidator
    from feishu_router.queue import MessageQueue
    from feishu_router.registry import Registry
    from feishu_router.service import RouterService

    registry = Registry(db, wiki_rest, config, logger)
    anchors = AnchorValidator(wiki_rest, logger, ttl_seconds=60)
    queue = MessageQueue(db, logger)
    return RouterService(db, registry, anchors, queue, config, logger)


@pytest.fixture
def wiki_restricted_service(db, wiki_rest, config, logger, policy_file):
    from feishu_router.anchors import AnchorValidator
    from feishu_router.queue import MessageQueue
    from feishu_router.registry import Registry
    from feishu_router.service import RouterService

    controller = AccessController(db, logger)
    controller.load_policy_file(str(policy_file([
        policy(read_roles=("artifact_registry", "wiki"), write_roles=("wiki",)),
    ])))
    registry = Registry(db, wiki_rest, config, logger)
    anchors = AnchorValidator(wiki_rest, logger, ttl_seconds=60)
    queue = MessageQueue(db, logger)
    return RouterService(db, registry, anchors, queue, config, logger, acl=controller)


# ----------------------------------------------------------------------
# 基本行为
# ----------------------------------------------------------------------

def test_wiki_create_node_uses_project_space(wiki_service, wiki_rest):
    result = wiki_service.wiki_create_node("proj_001", "【coding】", parent_node_token="")
    assert result["ok"] is True
    node = result["node"]["node"]
    assert node["space_id"] == SPACE_ID
    assert wiki_rest.calls["wiki_create_node"] == 1


def test_wiki_list_nodes_and_tree(wiki_service):
    nodes = wiki_service.wiki_list_nodes("proj_001")
    assert nodes["ok"] is True
    assert nodes["count"] == 1
    tree = wiki_service.wiki_tree("proj_001")
    assert tree["count"] == 2
    assert {n["node_token"] for n in tree["nodes"]} == {"nd_root", "nd_child"}


def test_docx_read_returns_content(wiki_service):
    result = wiki_service.docx_read("proj_001", "doc_child")
    assert result["ok"] is True
    assert result["content"] == "第一行\n第二行"


def test_docx_append_and_replace(wiki_service, wiki_rest):
    appended = wiki_service.docx_append_text("proj_001", "doc_child", ["a", "", "b"])
    assert appended["ok"] is True
    assert appended["appended"] == 2  # 空行跳过
    assert wiki_rest.appended[-1] == ("doc_child", ["a", "b"])

    replaced = wiki_service.docx_replace_text("proj_001", "doc_child", ["x"])
    assert replaced["ok"] is True
    assert wiki_rest.replaced[-1] == ("doc_child", ["x"])


def test_docx_lines_validation(wiki_service):
    bad = wiki_service.docx_append_text("proj_001", "doc_child", "不是数组")
    assert bad["ok"] is False
    assert bad["error"]["code"] == "INVALID_STATUS"
    too_many = wiki_service.docx_replace_text(
        "proj_001", "doc_child", ["x"] * (DOCS_LINE_MAX + 1)
    )
    assert too_many["ok"] is False
    assert too_many["error"]["code"] == "INVALID_STATUS"


# ----------------------------------------------------------------------
# ACL 与不可区分性
# ----------------------------------------------------------------------

def test_wiki_write_denied_when_role_missing(db, wiki_rest, config, logger, policy_file):
    from feishu_router.anchors import AnchorValidator
    from feishu_router.queue import MessageQueue
    from feishu_router.registry import Registry
    from feishu_router.service import RouterService

    controller = AccessController(db, logger)
    # 只给了 bitable 角色，没有 wiki
    controller.load_policy_file(str(policy_file([
        policy(read_roles=("artifact_registry",), write_roles=("metric_long",)),
    ])))
    registry = Registry(db, wiki_rest, config, logger)
    anchors = AnchorValidator(wiki_rest, logger, ttl_seconds=60)
    service = RouterService(
        db, registry, anchors, MessageQueue(db, logger), config, logger, acl=controller
    )
    principal = service.acl.principal_for_token(KEY_A)
    result = service.wiki_create_node("proj_001", "标题", principal=principal)
    assert result["ok"] is False
    assert result["error"]["code"] == "ACCESS_DENIED"


def test_wiki_denied_indistinguishable_from_missing_project(
    wiki_restricted_service, db, logger, policy_file
):
    """越权与项目不存在都返回 ACCESS_DENIED（SPEC v2.2 §2）。"""
    principal = wiki_restricted_service.acl.principal_for_token(KEY_A)
    denied = wiki_restricted_service.wiki_create_node(
        "proj_002", "标题", principal=principal
    )
    assert denied["ok"] is False
    assert denied["error"]["code"] == "ACCESS_DENIED"
    ok_case = wiki_restricted_service.wiki_create_node(
        "proj_001", "标题", principal=principal
    )
    assert ok_case["ok"] is True


def test_wiki_allowed_with_role(wiki_restricted_service):
    principal = wiki_restricted_service.acl.principal_for_token(KEY_A)
    result = wiki_restricted_service.docx_read("proj_001", "doc_child", principal)
    assert result["ok"] is True


def test_resolve_route_exposes_wiki_capabilities(wiki_restricted_service):
    principal = wiki_restricted_service.acl.principal_for_token(KEY_A)
    route = wiki_restricted_service.resolve_route("proj_001", principal)
    assert "wiki:read" in route["capabilities"]
    assert "wiki:write" in route["capabilities"]


def test_readonly_mode_rejects_wiki_write(db, wiki_rest, config, logger, policy_file):
    from feishu_router.anchors import AnchorValidator
    from feishu_router.queue import MessageQueue
    from feishu_router.registry import Registry
    from feishu_router.service import RouterService

    controller = AccessController(db, logger, read_only=True)
    controller.load_policy_file(str(policy_file([
        policy(read_roles=("wiki",), write_roles=("wiki",)),
    ])))
    registry = Registry(db, wiki_rest, config, logger)
    anchors = AnchorValidator(wiki_rest, logger, ttl_seconds=60)
    service = RouterService(
        db, registry, anchors, MessageQueue(db, logger), config, logger, acl=controller
    )
    principal = service.acl.principal_for_token(KEY_A)
    result = service.wiki_create_node("proj_001", "标题", principal=principal)
    assert result["ok"] is False
    assert result["error"]["code"] == "ACCESS_DENIED"


# ----------------------------------------------------------------------
# 审计与返回体
# ----------------------------------------------------------------------

def test_wiki_write_audit_metadata_only(wiki_restricted_service, db):
    principal = wiki_restricted_service.acl.principal_for_token(KEY_A)
    result = wiki_restricted_service.wiki_create_node(
        "proj_001", "标题", principal=principal
    )
    assert result["ok"] is True
    rows = db.query("SELECT * FROM write_audit WHERE action='create_node'")
    assert len(rows) == 1
    row = rows[0]
    assert row["table_role"] == "wiki"
    assert row["result"] == "ok"
    assert "标题" not in str(dict(row))  # 审计只记元数据，不记内容


def test_wiki_read_is_audited(wiki_restricted_service, db):
    principal = wiki_restricted_service.acl.principal_for_token(KEY_A)
    result = wiki_restricted_service.docx_read("proj_001", "doc_child", principal)
    assert result["ok"] is True
    rows = db.query("SELECT * FROM write_audit WHERE action='docx_read'")
    assert len(rows) == 1
    assert rows[0]["record_id"] == "doc_child"


def test_wiki_returns_no_data_layer_identifiers(wiki_service):
    """返回体是 L1 协作层标识：允许 node_token/space_id，禁止 base_app_token/裸 table_id。"""
    result = wiki_service.wiki_create_node("proj_001", "标题")
    body = str(result)
    assert BASE_TOKEN not in body
    assert REGISTRY_TABLE not in body


def test_wiki_upstream_error_mapping(wiki_service, wiki_rest):
    wiki_rest.fail_wiki = True
    result = wiki_service.wiki_list_nodes("proj_001")
    assert result["ok"] is False
    assert result["error"]["code"] == "ANCHOR_VALIDATION_FAILED"
