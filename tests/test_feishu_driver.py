"""feishu 平台驱动测试：注入 FakeRouterClient 验证推送语义与 pull 失败关闭。"""
from __future__ import annotations

from conftest import FakeRouterClient
from baichuan.carriers import engine
from baichuan.entries import read_entry, write_entry


def _client_factory(fake):
    # client_factory 语义：按仓库返回 client（SPEC v2.2）
    return lambda repository: fake


def _feishu_repo(name="fs", carriers=None):
    if carriers is None:
        carriers = {"kb_entry": "push"}
    return {"name": name, "role": "sync", "type": "feishu", "space_id": "space_kb",
            "project_id": "proj_kb", "url": "", "vault": "", "managed_dir": "Baichuan",
            "enabled": True, "carriers": carriers, "authority": [],
            "_default_target": True}  # sync_knowledge 的标注：无归属条目落入默认目标


def test_feishu_first_push_then_skip(ws, tmp_path):
    fake = FakeRouterClient(space_id="space_kb")
    repo = _feishu_repo()
    res = engine.sync_repository(ws, repo, dry_run=False, client_factory=_client_factory(fake))
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "ok" and kb["created"] == 1
    assert len(fake.nodes) == 2  # 域节点 + 条目节点
    res2 = engine.sync_repository(ws, repo, dry_run=False, client_factory=_client_factory(fake))
    kb2 = next(r for r in res2["results"] if r["carrier"] == "kb_entry")
    assert kb2["skipped"] == 1 and kb2["created"] == 0


def test_feishu_local_change_updates_remote(ws, tmp_path):
    fake = FakeRouterClient(space_id="space_kb")
    repo = _feishu_repo()
    engine.sync_repository(ws, repo, dry_run=False, client_factory=_client_factory(fake))
    local_file = ws / "knowledge" / "domain" / "kb_111111111111_条目一.md"
    fm, body = read_entry(local_file)
    fm["updated"] = "2026-02-02"
    write_entry(local_file, fm, body + "（修订）")
    res = engine.sync_repository(ws, repo, dry_run=False, client_factory=_client_factory(fake))
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["updated"] == 1
    # 远端文档内容已替换（docx_replace_text 先清空再写）
    doc_id = next(n["obj_token"] for n in fake.nodes.values()
                  if n["title"] == "条目一")
    assert any("修订" in line for line in fake.docs[doc_id])


def test_feishu_pull_mode_fails_closed(ws, tmp_path):
    fake = FakeRouterClient(space_id="space_kb")
    repo = _feishu_repo(carriers={"kb_entry": "both"})
    res = engine.sync_repository(ws, repo, dry_run=False, client_factory=_client_factory(fake))
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "failed"
    assert "不支持 pull" in kb["error"]


def test_feishu_dry_run_writes_nothing(ws, tmp_path):
    fake = FakeRouterClient(space_id="space_kb")
    repo = _feishu_repo()
    res = engine.sync_repository(ws, repo, dry_run=True, client_factory=_client_factory(fake))
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["planned_push"] == ["kb_111111111111"]
    assert fake.nodes == {} and fake.docs == {}


def test_feishu_ledger_state_fetch_local_returns_content(ws, tmp_path):
    # 回归：fetch_local 的 ledger_state 分支引用未导入的 ledger_local 曾会 NameError
    from baichuan.carriers.feishu_remote import FeishuKbDriver

    ledger = ws / ".steward" / "ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text('{"event":"test"}\n', encoding="utf-8")
    got = FeishuKbDriver().fetch_local(ws, _feishu_repo(), "ledger_state", "ledger.jsonl")
    assert got == {"content": '{"event":"test"}\n'}
