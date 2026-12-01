"""测试共享设施：临时仓库构造、假飞书 transport。"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SRC))

# 载体同步测试共用的最小工作区配置（单 domain，无飞书）
WS_CONFIG = """schema_version: "kb-v1"
domains:
  domain:
    path: "knowledge/domain/"
    dedup_scope: "cross-domain"
    promotion_threshold: { recall: 3, retention: 0.7 }
stale_threshold_days: 90
pre_merge_tag_prefix: "pre-steward-"
triage:
  default_domain: "domain"
  domain_hints:
    domain: []
  domain_type:
    domain: "domain-knowledge"
conflict_similarity_threshold: 0.6
feishu:
  feedback_space_id: ""
  knowledge_space_id: ""
stale_check_repos: []
export:
  ima_outbox: "connectors/ima/outbox/"
"""


def make_ws_entry(eid: str, title: str, body: str = "正文") -> tuple[dict, str]:
    return {
        "id": eid, "convention": "kb-v1", "title": title,
        "type": "domain-knowledge", "domain": "domain",
        "tags": ["t"], "created": "2026-01-01", "updated": "2026-01-01",
        "lifecycle": "active", "quality": 5, "source": "manual",
    }, body


@pytest.fixture
def ws(tmp_path):
    """载体同步测试的轻量工作区（区别于 repo fixture 的全量拷贝）。"""
    from baichuan.entries import write_entry

    root = tmp_path / "ws"
    (root / "knowledge" / "domain").mkdir(parents=True)
    (root / "kb-config.yaml").write_text(WS_CONFIG, encoding="utf-8")
    fm, body = make_ws_entry("kb_111111111111", "条目一")
    write_entry(root / "knowledge" / "domain" / "kb_111111111111_条目一.md", fm, body)
    return root


@pytest.fixture
def repo(tmp_path):
    """复制真实仓库到 tmp（排除运行态），初始化 git 并提交一次，供 tag 类测试使用。"""
    root = tmp_path / "repo"
    shutil.copytree(SRC, root,
                    ignore=shutil.ignore_patterns(
                        ".git", ".venv", "__pycache__", ".pytest_cache",
                        "external",  # 本地参考项目目录（不入库、与工作区无关，体积大）
                    ))
    # copytree 的 ignore 只匹配 basename：手动清空运行态目录。
    # 运行态目录不被 git 跟踪，全新克隆（如 CI）里不存在，按 Layout 重建。
    from baichuan.paths import Layout

    Layout(root).ensure()
    for f in (root / "feedback-inbox").glob("*.json"):
        f.unlink()
    for f in (root / "connectors/ima/outbox").rglob("*"):
        if f.is_file() and f.name != ".gitkeep":
            f.unlink()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@baichuan.local"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Baichuan Test"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True)
    return root


def _entry_factory(root: Path, domain: str = "coding", title: str = "示例条目",
               body: str = "正文内容", lifecycle: str = "active",
               created: str = "2026-11-01", updated: str = "2026-11-01",
               eid: str = "kb_a1b2c3d4e5f6", source: str = "manual",
               tags: list | None = None, **extra) -> Path:
    from baichuan.config import domains, load_config
    from baichuan.entries import write_entry

    cfg = load_config(root)
    decl = domains(cfg)[domain]
    fm = {
        "id": eid, "convention": "kb-v1", "title": title,
        "type": extra.pop("type", "discipline"), "domain": domain,
        "tags": tags or ["test"], "created": created, "updated": updated,
        "lifecycle": lifecycle, "quality": 5, "source": source,
    }
    fm.update(extra)
    p = root / decl["path"] / f"{eid}_{title[:12]}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    write_entry(p, fm, body)
    return p


def _feedback_factory(root: Path, issue_type: str = "missing", scenario: str = "场景",
                      suggested_fix: str = "修正方向", target_entry: str = "",
                      source_agent: str = "test-agent", **kw) -> dict:
    from baichuan import feedback as fbmod

    rec = {"issue_type": issue_type, "scenario": scenario, "target_entry": target_entry,
           "suggested_fix": suggested_fix, "source_agent": source_agent, **kw}
    fbmod.write_feedback(root, rec)
    return rec


@pytest.fixture
def make_entry(repo):
    return lambda **kw: _entry_factory(repo, **kw)


@pytest.fixture
def make_feedback(repo):
    return lambda **kw: _feedback_factory(repo, **kw)


class FakeFeishu:
    """可注入的飞书 transport + 内存 wiki/docx 状态。"""

    def __init__(self):
        self.nodes: dict[str, dict] = {}      # node_token -> node
        self.docs: dict[str, list[str]] = {}  # document_id -> 行
        self.calls: list[tuple] = []
        self._n = 0
        self.app_id = "fake"
        self.app_secret = "fake"

    def _new(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}{self._n:04d}"

    # ---- transport 接口 ----
    def __call__(self, method, url, payload=None, headers=None, timeout=30, raw=None):
        path = url.split("open-apis", 1)[-1]
        self.calls.append((method, path))
        qpath = path.split("?", 1)[0]  # 路由用：去掉 query string
        j = payload or {}
        if qpath == "/auth/v3/tenant_access_token/internal":
            return {"status": 200, "json": {"code": 0, "tenant_access_token": "tok-fake"}}
        if qpath.startswith("/wiki/v2/spaces/") and qpath.endswith("/nodes") and method == "POST":
            sid = qpath.split("/")[4]
            node_token = self._new("node")
            obj_type = j.get("obj_type", "docx")
            obj_token = j.get("obj_token") or self._new("doc")
            if obj_token not in self.docs:
                self.docs[obj_token] = []
            self.nodes[node_token] = {"node_token": node_token, "obj_token": obj_token,
                                      "title": j.get("title", ""), "obj_type": obj_type,
                                      "space_id": sid,
                                      "parent_node_token": j.get("parent_node_token", ""),
                                      "has_child": False}
            return {"status": 200, "json": {"code": 0, "data": {"node": self.nodes[node_token]}}}
        m = qpath.split("/")
        if qpath.startswith("/wiki/v2/spaces/") and "nodes" in m and method == "GET":
            from urllib.parse import parse_qs, urlparse
            sid = m[4]
            parent = parse_qs(urlparse(url).query).get("parent_node_token", [""])[0]
            items = [n for n in self.nodes.values()
                     if n["space_id"] == sid and n["parent_node_token"] == parent]
            return {"status": 200, "json": {"code": 0, "data": {"items": items, "has_more": False}}}
        if qpath.startswith("/wiki/v2/spaces/") and "nodes" in m and method == "PUT":
            node_token = m[6]
            self.nodes[node_token]["title"] = j.get("title", "")
            return {"status": 200, "json": {"code": 0, "data": {"node": self.nodes[node_token]}}}
        if qpath.endswith("/raw_content") and method == "GET":
            doc_id = m[4]
            return {"status": 200, "json": {"code": 0,
                    "data": {"content": "\n".join(self.docs.get(doc_id, []))}}}
        if qpath.endswith("/children") and method == "POST":
            doc_id = m[4]
            lines = []
            for b in j.get("children", []):
                el = b.get("text", {}).get("elements", [])
                lines.append("".join(e.get("text_run", {}).get("content", "") for e in el))
            self.docs.setdefault(doc_id, []).extend(lines)
            return {"status": 200, "json": {"code": 0, "data": {}}}
        if qpath.endswith("/children") and method == "GET":
            doc_id = m[4]
            return {"status": 200, "json": {"code": 0,
                    "data": {"items": [{"block_id": f"b{i}"} for i in range(len(self.docs.get(doc_id, [])))]}}}
        if qpath.endswith("/batch_delete") and method == "DELETE":
            doc_id = m[4]
            self.docs[doc_id] = []
            return {"status": 200, "json": {"code": 0, "data": {}}}
        return {"status": 404, "json": {"code": 999, "msg": f"fake 未实现: {method} {qpath}"}}

    # ---- 测试辅助 ----
    def add_external_doc(self, space_id: str, title: str, content: str) -> str:
        """模拟外部成员在 feedback 空间直接提交的文档。"""
        node_token = self._new("node")
        doc_id = self._new("doc")
        self.docs[doc_id] = content.splitlines()
        self.nodes[node_token] = {"node_token": node_token, "obj_token": doc_id,
                                  "title": title, "obj_type": "docx", "space_id": space_id,
                                  "parent_node_token": "", "has_child": False}
        return node_token

    def node_tokens(self) -> list[str]:
        return list(self.nodes)


def load_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


class FakeRouterClient:
    """RouterClient 的内存替身：模拟项目 wiki 空间的节点/文档状态。

    与 FakeFeishu 不同，本替身直接实现 baichuan/carriers/router_client.py
    的 RouterClient 鸭子接口（project 维度，无 transport 层）。
    """

    def __init__(self, space_id: str = "space_test", project_id: str = "proj_test"):
        self._space_id = space_id
        self._project_id = project_id
        # 对齐 RouterClient 契约：导出层读取仓库归属声明用
        self.repository = {"name": "fake", "type": "feishu",
                           "space_id": space_id, "project_id": project_id}
        self.nodes: dict[str, dict] = {}      # node_token -> node
        self.docs: dict[str, list[str]] = {}  # document_id -> 行
        self.created_titles: list[str] = []
        self._n = 0

    @property
    def project_id(self) -> str:
        return self._project_id

    @property
    def space_id(self) -> str:
        return self._space_id

    def require_space(self, sid: str = "") -> str:
        sid = (sid or "").strip()
        if sid and sid != self._space_id:
            from baichuan.carriers.router_client import FeishuError
            raise FeishuError("space 不一致")
        return self._space_id

    def wiki_create_node(self, title: str, parent_node_token: str = "",
                         obj_type: str = "docx") -> dict:
        self._n += 1
        node_token, obj_token = f"node{self._n:04d}", f"doc{self._n:04d}"
        self.nodes[node_token] = {
            "node_token": node_token, "obj_token": obj_token, "title": title,
            "obj_type": obj_type, "parent_node_token": parent_node_token,
            "has_child": False,
        }
        self.created_titles.append(title)
        return dict(self.nodes[node_token])

    def wiki_list_nodes(self, parent_node_token: str = "") -> list[dict]:
        return [dict(n) for n in self.nodes.values()
                if n["parent_node_token"] == parent_node_token]

    def wiki_tree(self) -> list[dict]:
        return [dict(n) for n in self.nodes.values()]

    def wiki_update_node_title(self, node_token: str, title: str) -> dict:
        self.nodes[node_token]["title"] = title
        return dict(self.nodes[node_token])

    def docx_read(self, document_id: str) -> str:
        return "\n".join(self.docs.get(document_id, []))

    def docx_append_text(self, document_id: str, lines: list[str]) -> None:
        self.docs.setdefault(document_id, []).extend(lines)

    def docx_replace_text(self, document_id: str, lines: list[str]) -> None:
        self.docs[document_id] = list(lines)

    # ---- 测试辅助 ----
    def add_external_doc(self, parent_node_token: str, title: str, content: str) -> dict:
        """在指定父节点下放入一篇「外部」文档（pull 场景）。"""
        node = self.wiki_create_node(title, parent_node_token=parent_node_token)
        self.docs[node["obj_token"]] = content.splitlines()
        return node
