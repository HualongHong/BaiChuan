"""host 驱动的端到端场景矩阵：真实临时目录验证三向同步语义。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hongyan.carriers import engine
from hongyan.carriers.host import _guard, _hub_dir
from hongyan.entries import read_entry, write_entry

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


def _entry(eid: str, title: str, body: str = "正文") -> dict:
    return {
        "id": eid, "convention": "kb-v1", "title": title,
        "type": "domain-knowledge", "domain": "domain",
        "tags": ["t"], "created": "2026-01-01", "updated": "2026-01-01",
        "lifecycle": "active", "quality": 5, "source": "manual",
    }, body


@pytest.fixture
def ws(tmp_path):
    root = tmp_path / "ws"
    (root / "knowledge" / "domain").mkdir(parents=True)
    (root / "kb-config.yaml").write_text(WS_CONFIG, encoding="utf-8")
    fm, body = _entry("kb_111111111111", "条目一")
    write_entry(root / "knowledge" / "domain" / "kb_111111111111_条目一.md", fm, body)
    return root


def _host_repo(tmp_path, name="hub", carriers=None):
    hub = tmp_path / name
    hub.mkdir(exist_ok=True)
    if carriers is None:
        carriers = {"kb_entry": "both", "ledger_state": "both"}
    return {"name": name, "role": "sync", "type": "host", "url": str(hub),
            "space_id": "", "vault": "", "managed_dir": "HongYan",
            "enabled": True, "carriers": carriers, "authority": []}


def _hub_files(hub: Path) -> list[str]:
    base = hub / "knowledge"
    return sorted(p.name for p in base.rglob("*.md")) if base.is_dir() else []


def test_first_push_creates_remote_and_baseline(ws, tmp_path):
    repo = _host_repo(tmp_path)
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "ok" and kb["created"] == 1
    hub = tmp_path / "hub"
    assert _hub_files(hub) == ["kb_111111111111_条目一.md"]
    # base 已落盘；再来一次全 skip
    state = json.loads((ws / ".steward" / "sync-state.json").read_text(encoding="utf-8"))
    assert "kb_111111111111" in state["carriers"]["hub"]["kb_entry"]
    res2 = engine.sync_repository(ws, repo, dry_run=False)
    kb2 = next(r for r in res2["results"] if r["carrier"] == "kb_entry")
    assert kb2["skipped"] == 1 and kb2["status"] == "ok"


def test_local_change_pushes_incrementally(ws, tmp_path):
    repo = _host_repo(tmp_path)
    engine.sync_repository(ws, repo, dry_run=False)
    fm, body = _entry("kb_222222222222", "条目二")
    write_entry(ws / "knowledge" / "domain" / "kb_222222222222_条目二.md", fm, body)
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["created"] == 1 and "kb_222222222222" in kb["pushed"]


def test_remote_change_pulls_back_when_both(ws, tmp_path):
    repo = _host_repo(tmp_path)
    engine.sync_repository(ws, repo, dry_run=False)
    hub_file = tmp_path / "hub" / "knowledge" / "domain" / "kb_111111111111_条目一.md"
    fm, body = read_entry(hub_file)
    fm["title"] = "远端改标题"
    fm["updated"] = "2026-02-02"
    write_entry(hub_file, fm, body + "（远端补充）")
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "ok" and kb["pulled"] == ["kb_111111111111"]
    local_fm, local_body = read_entry(
        ws / "knowledge" / "domain" / "kb_111111111111_条目一.md")
    assert local_fm["title"] == "远端改标题" and "远端补充" in local_body


def test_dual_change_reports_conflict_without_touching(ws, tmp_path):
    repo = _host_repo(tmp_path)
    engine.sync_repository(ws, repo, dry_run=False)
    hub_file = tmp_path / "hub" / "knowledge" / "domain" / "kb_111111111111_条目一.md"
    fm, body = read_entry(hub_file)
    fm["updated"] = "2026-02-02"
    write_entry(hub_file, fm, body + "（远端改）")
    local_file = ws / "knowledge" / "domain" / "kb_111111111111_条目一.md"
    fm_l, body_l = read_entry(local_file)
    fm_l["updated"] = "2026-03-03"
    write_entry(local_file, fm_l, body_l + "（本地改）")
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "conflict" and kb["conflicts"] == ["kb_111111111111"]
    # 两侧内容均未被覆盖
    assert "本地改" in read_entry(local_file)[1]
    assert "远端改" in read_entry(hub_file)[1]
    # base 保持上次一致值：再来一次仍是 conflict（不漂移）
    res2 = engine.sync_repository(ws, repo, dry_run=False)
    kb2 = next(r for r in res2["results"] if r["carrier"] == "kb_entry")
    assert kb2["status"] == "conflict"


def test_remote_disappearance_is_conflict_not_deletion(ws, tmp_path):
    repo = _host_repo(tmp_path)
    engine.sync_repository(ws, repo, dry_run=False)
    hub_file = tmp_path / "hub" / "knowledge" / "domain" / "kb_111111111111_条目一.md"
    hub_file.unlink()  # 远端"删除"
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["status"] == "conflict" and kb["conflicts"] == ["kb_111111111111"]
    assert (ws / "knowledge" / "domain" / "kb_111111111111_条目一.md").is_file()


def test_push_mode_does_not_pull_remote_changes(ws, tmp_path):
    repo = _host_repo(tmp_path, carriers={"kb_entry": "push"})
    engine.sync_repository(ws, repo, dry_run=False)
    hub_file = tmp_path / "hub" / "knowledge" / "domain" / "kb_111111111111_条目一.md"
    fm, body = read_entry(hub_file)
    fm["updated"] = "2026-02-02"
    write_entry(hub_file, fm, body + "（远端改）")
    res = engine.sync_repository(ws, repo, dry_run=False)
    kb = next(r for r in res["results"] if r["carrier"] == "kb_entry")
    assert kb["planned_pull"] == ["kb_111111111111"] and kb["pulled"] == []
    assert "远端改" not in read_entry(
        ws / "knowledge" / "domain" / "kb_111111111111_条目一.md")[1]


def test_ledger_state_roundtrip(ws, tmp_path):
    repo = _host_repo(tmp_path)
    (ws / ".steward").mkdir(parents=True)
    (ws / ".steward" / "ledger.jsonl").write_text(
        '{"entry_id": "kb_111111111111", "event": "recalled"}\n', encoding="utf-8")
    res = engine.sync_repository(ws, repo, dry_run=False)
    ledger_rec = next(r for r in res["results"] if r["carrier"] == "ledger_state")
    assert ledger_rec["status"] == "ok" and ledger_rec["created"] == 1
    hub_ledger = tmp_path / "hub" / ".hongyan-state" / "ledger.jsonl"
    assert hub_ledger.is_file()
    # 远端改台账 → 拉回
    hub_ledger.write_text('{"entry_id": "kb_x", "event": "retained"}\n', encoding="utf-8")
    res2 = engine.sync_repository(ws, repo, dry_run=False)
    ledger_rec2 = next(r for r in res2["results"] if r["carrier"] == "ledger_state")
    assert ledger_rec2["pulled"] == ["ledger.jsonl"]
    assert "retained" in (ws / ".steward" / "ledger.jsonl").read_text(encoding="utf-8")


def test_missing_driver_reports_failed(tmp_path):
    # table_record 对 host 无驱动实现：通配命中后明确报"不支持"（失败关闭）
    repo = {"name": "x", "role": "sync", "type": "host", "url": str(tmp_path / "h"),
            "space_id": "", "vault": "", "managed_dir": "HongYan", "enabled": True,
            "carriers": {"table_record": "push"}, "authority": []}
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "kb-config.yaml").write_text(WS_CONFIG, encoding="utf-8")
    res = engine.sync_repository(ws, repo, dry_run=False)
    assert res["failed"] == 1
    assert res["results"][0]["status"] == "failed"
    assert "不支持" in res["results"][0]["error"]


def test_unregistered_platform_driver_reports_not_implemented(ws, tmp_path):
    # 无通配驱动的平台 + 未注册驱动载体 → 标准"驱动未实现"
    repo = {"name": "x", "role": "sync", "type": "ima", "url": str(tmp_path / "o"),
            "space_id": "", "vault": "", "managed_dir": "HongYan", "enabled": True,
            "carriers": {"table_record": "push"}, "authority": []}
    res = engine.sync_repository(ws, repo, dry_run=False)
    assert res["failed"] == 1
    assert "驱动未实现" in res["results"][0]["error"]


def test_guard_rejects_escape(tmp_path):
    hub = tmp_path / "hub"
    hub.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="越界"):
        _guard(hub, outside)
    assert _guard(hub, hub / "a.txt") == (hub / "a.txt").resolve()


def test_hub_dir_accepts_file_url(tmp_path):
    repo = {"url": "file://" + str(tmp_path / "hub")}
    assert _hub_dir(repo) == (tmp_path / "hub").resolve()
