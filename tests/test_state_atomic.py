"""sync-state 原子写入与队列失败可观测性的回归测试。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from baichuan.carriers.state import load_bases, save_bases
from baichuan.feishu_feedback import _load_state, _save_state
from baichuan.paths import Layout
from baichuan.state_file import write_json_atomic


def test_save_bases_roundtrip_and_no_tmp_left(tmp_path):
    p = tmp_path / ".steward" / "sync-state.json"
    state = {"carriers": {"r1": {"kb_entry": {"k1": "h1"}}}}
    save_bases(p, state)
    assert load_bases(p)["carriers"]["r1"]["kb_entry"] == {"k1": "h1"}
    assert not list(p.parent.glob("*.tmp"))


def test_save_bases_corrupt_file_yields_empty_section(tmp_path):
    p = tmp_path / "sync-state.json"
    p.write_text("{not json", encoding="utf-8")
    assert load_bases(p)["carriers"] == {}


def test_write_json_atomic_replace_semantics(tmp_path):
    p = tmp_path / "state.json"
    write_json_atomic(p, {"v": 1})
    write_json_atomic(p, {"v": 2})
    assert json.loads(p.read_text(encoding="utf-8")) == {"v": 2}
    assert not list(tmp_path.glob("*.tmp"))


def test_feedback_state_save_is_atomic(tmp_path):
    lay = Layout(tmp_path)
    state = {"version": 1, "feedback": {"pushed": {}, "pulled": {},
                                        "index_doc": None}, "kb": {}}
    _save_state(lay, state)
    assert _load_state(lay)["version"] == 1
    assert not list(lay.steward.glob("*.tmp"))


def _load_setup_module():
    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location(
        "live_setup_test_space", root / "scripts" / "live_setup_test_space.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeClient:
    """无标记→创建分支；有标记→读回分支；spaces→列举分支。"""

    def __init__(self, nodes, spaces=None):
        self.nodes = nodes
        self.spaces = spaces or []
        self.created = []

    def wiki_list_spaces(self):
        return self.spaces

    def wiki_list_nodes(self, space_id):
        return self.nodes

    def wiki_create_node(self, space_id, title):
        self.created.append(title)
        return {"obj_token": "doc1"}

    def docx_append_text(self, doc, lines):
        assert doc == "doc1" and lines

    def docx_raw_content(self, doc):
        return "Baichuan 联调写入校验：ok"


def test_setup_script_creates_marker_when_absent(monkeypatch, capsys):
    mod = _load_setup_module()
    fake = _FakeClient(nodes=[])
    monkeypatch.setattr(mod, "FeishuClient", lambda: fake)
    assert mod.main(["--space-id", "sp_test"]) == 0
    out = capsys.readouterr().out
    assert fake.created == ["联调标记（可删）"]
    assert "TEST-SPACE-OK space_id=sp_test" in out


def test_setup_script_reuses_existing_marker(monkeypatch, capsys):
    mod = _load_setup_module()
    fake = _FakeClient(nodes=[{"title": "联调标记（可删）", "obj_token": "doc1"}])
    monkeypatch.setattr(mod, "FeishuClient", lambda: fake)
    assert mod.main(["--space-id", "sp_test"]) == 0
    out = capsys.readouterr().out
    assert fake.created == []
    assert "marker=ok" in out and "TEST-SPACE-OK" in out


def test_setup_script_lists_spaces_when_id_missing(monkeypatch, capsys):
    mod = _load_setup_module()
    fake = _FakeClient(nodes=[], spaces=[{"space_id": "sp_1", "name": "百川测试空间"}])
    monkeypatch.setattr(mod, "FeishuClient", lambda: fake)
    monkeypatch.delenv("FEISHU_SPACE_ID", raising=False)
    assert mod.main([]) == 1
    out = capsys.readouterr().out
    assert "SETUP-SPACE space_id=sp_1 name=百川测试空间" in out
    assert "--space-id" in out
