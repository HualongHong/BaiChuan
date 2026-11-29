"""端到端冒烟：种子反馈 → triage → 确认入库 → 扫描治理 → 导出，走 server 工具函数。"""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from baichuan.entries import read_entry
from baichuan.paths import Layout
from baichuan.validate import main as validate_main

SERVER = Path(__file__).resolve().parent.parent / "kb-steward" / "server.py"


@pytest.fixture
def steward(repo, monkeypatch):
    spec = importlib.util.spec_from_file_location("kb_steward_server", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "ROOT", repo)
    monkeypatch.setattr(mod, "LAY", Layout(repo))
    return mod


def _seeds(repo):
    seeds = Path(__file__).parent / "fixtures" / "seeds"
    for f in seeds.glob("*.json"):
        shutil.copy(f, Layout(repo).feedback_inbox / f.name)


def test_full_pipeline(repo, steward, make_entry):
    _seeds(repo)

    # ① 维护时拉取（未配置飞书 → 明确跳过）+ 程序自动甄别
    r = steward.steward_run("triage", True)
    assert "dry_run=True" in r and "未配置" in r
    assert list(Layout(repo).candidates.rglob("*.md")) == []

    r = steward.steward_run("triage", False)
    assert "report=run-" in r
    cands = list(Layout(repo).candidates.rglob("*.md"))
    assert len(cands) == 8
    # 自动动作前已打 tag
    tags = subprocess.run(["git", "tag", "--list"], cwd=repo,
                          capture_output=True, text=True).stdout
    assert any(t.startswith("pre-steward-") for t in tags.splitlines())

    # ② 待确认清单
    inbox = json.loads(steward.steward_inbox())
    assert len(inbox["pending_candidates"]) == 8

    # ③ 人类确认：promote 一条 + suppress 一条
    target = inbox["pending_candidates"][0]["path"]
    r = steward.steward_inbox_resolve(target, "promote")
    assert "已确认入库" in r
    promoted = list((repo / "knowledge").rglob("*.md"))
    assert len(promoted) == 1
    fm, _ = read_entry(promoted[0])
    assert fm["lifecycle"] == "active" and fm["source"] == "feedback"

    target2 = json.loads(steward.steward_inbox())["pending_candidates"][0]["path"]
    r = steward.steward_inbox_resolve(target2, "suppress")
    assert "已否决" in r
    assert list((repo / "archive/duplicates").glob("*.md"))

    # ④ 扫描治理：注入重复 / 冲突 / 过期
    make_entry(title="治理重复", body="逐字相同", eid="kb_e2e00000001",
               created="2026-10-01")
    dup = make_entry(title="治理重复", body="逐字相同", eid="kb_e2e00000002",
                     created="2026-11-01")
    r = steward.steward_run("duplicates", False)
    assert "kb_e2e00000002" in json.dumps(r, ensure_ascii=False) or "archived" in r
    assert not dup.exists()

    base = "治理规范要求所有提交在本地通过静态检查后才能推送远端仓库避免低级错误"
    make_entry(title="规范甲", body=base, eid="kb_e2e00000003")
    make_entry(title="规范乙", body=base.replace("要求", "约定"),
               eid="kb_e2e00000004")
    r = steward.steward_run("conflicts", False)
    items = json.loads(steward.steward_inbox())["review_items"]
    assert items

    r = steward.steward_inbox_resolve(items[0]["item_id"], "defer", note="下次再议")
    assert "defer" in r

    old = make_entry(title="过期条目", body="无引用", updated="2025-01-01",
                     eid="kb_e2e00000005")
    r = steward.steward_run("stale", False)
    fm, _ = read_entry(old)
    assert fm["lifecycle"] == "stale"
    r = steward.verify_entry("kb_e2e00000005")
    assert "已恢复 active" in r

    # ⑤ 报告 / 状态 / 策略
    report = steward.steward_report()
    assert "steward_run 完成" in report or "scope=" in report
    status = json.loads(steward.steward_status())
    assert status["candidates_待确认"] == 6
    steward.steward_policy("set", '{"conflict_similarity_threshold": 0.75}')
    assert "0.75" in steward.steward_policy("get")

    # ⑥ 导出：ima 实跑；feishu 未配置 → 跳过提示
    r = steward.kb_export("ima", "push", False)
    assert "[ima]" in r and "manifest" not in r or "[ima]" in r
    assert (repo / "connectors/ima/outbox/manifest.json").is_file()
    r = steward.kb_export("feishu-feedback", "pull", False)
    assert "跳过" in r or "未配置" in r


def test_mit_self_authored_case(repo, steward):
    """完全自编、MIT 许可数据：反馈 → 候选 → 人工确认 → ima 导出。"""
    case_dir = Path(__file__).parent / "fixtures" / "mit_feedback"
    case = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    assert case["license"]["spdx_id"] == "MIT"
    assert "MIT License" in (case_dir / case["license"]["file"]).read_text(encoding="utf-8")

    feedback_path = Layout(repo).feedback_inbox / "mit-self-authored.json"
    feedback_path.write_text(
        json.dumps(case["feedback"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    steward.steward_run("triage", True)
    assert list(Layout(repo).candidates.rglob("*.md")) == []
    steward.steward_run("triage", False)

    candidates = list(Layout(repo).candidates.rglob("*.md"))
    assert len(candidates) == 1
    fm, body = read_entry(candidates[0])
    expected = case["expected"]
    assert fm["domain"] == expected["domain"]
    assert fm["type"] == expected["type"]
    assert fm["feedback_ref"] == case["feedback"]["feedback_id"]
    assert all(text in body for text in expected["body_contains"])

    candidate_path = candidates[0].relative_to(repo).as_posix()
    result = steward.steward_inbox_resolve(candidate_path, "promote")
    assert "已确认入库" in result
    promoted = repo / "knowledge" / expected["domain"] / candidates[0].name
    fm, _ = read_entry(promoted)
    assert fm["lifecycle"] == expected["lifecycle_after_promote"]

    steward.kb_export("ima", "push", False)
    manifest_path = repo / "connectors/ima/outbox/manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert [item["id"] for item in manifest] == [fm["id"]]


def test_multi_repository_export_via_server(repo, steward, make_entry, monkeypatch):
    make_entry(title="多仓库入口", body="正文", eid="kb_000000000105")
    repositories = [
        {"name": "main", "role": "primary", "type": "ima", "outbox": "outbox/main"},
        {"name": "mirror-a", "role": "sync", "type": "ima", "outbox": "outbox/mirror-a"},
        {"name": "mirror-b", "role": "sync", "type": "ima", "outbox": "outbox/mirror-b"},
    ]
    monkeypatch.setenv("BAICHUAN_KB_REPOSITORIES", json.dumps(repositories))

    dry = steward.kb_export("repositories", "push", True)
    assert '"status": "planned"' in dry
    assert not (repo / "outbox/main/manifest.json").exists()

    result = steward.kb_export("all", "push", False)
    assert "[repositories]" in result and '"failed": 0' in result
    for name in ("main", "mirror-a", "mirror-b"):
        manifest = json.loads((repo / f"outbox/{name}/manifest.json").read_text(encoding="utf-8"))
        assert manifest[0]["id"] == "kb_000000000105"


def test_external_runtime_full_pipeline(repo, steward, make_feedback, monkeypatch, tmp_path):
    runtime = tmp_path / "baichuan-runtime"
    monkeypatch.setenv("BAICHUAN_RUNTIME_DIR", str(runtime))
    lay = Layout(repo)
    monkeypatch.setattr(steward, "LAY", lay)
    make_feedback(issue_type="missing", scenario="python 外部工作区测试",
                  suggested_fix="记录外部工作区经验")

    steward.steward_run("triage", True)
    assert not list(lay.candidates.rglob("*.md"))
    steward.steward_run("triage", False)

    candidates = list(lay.candidates.rglob("*.md"))
    assert len(candidates) == 1
    assert not list((repo / "candidates").rglob("*.md"))
    assert not list((repo / "feedback-inbox").glob("*.json"))
    assert (runtime / ".git").is_dir()
    tags = subprocess.run(["git", "tag", "--list"], cwd=runtime,
                          capture_output=True, text=True, check=True).stdout
    assert "pre-steward-" in tags

    inbox = json.loads(steward.steward_inbox())
    candidate_path = inbox["pending_candidates"][0]["path"]
    steward.steward_inbox_resolve(candidate_path, "promote")
    promoted = list(lay.knowledge.rglob("*.md"))
    assert len(promoted) == 1
    assert read_entry(promoted[0])[0]["lifecycle"] == "active"
    assert not list((repo / "knowledge").rglob("*.md"))

    steward.kb_export("ima", "push", False)
    assert (lay.runtime / "connectors/ima/outbox/manifest.json").is_file()
    assert not (repo / "connectors/ima/outbox/manifest.json").exists()
    assert (lay.reports / "latest.json").is_file()
    assert not (repo / ".steward/reports/latest.json").exists()
    assert validate_main(["--root", str(repo)]) == 0


def test_obsidian_mcp_import_and_export(repo, steward, make_entry, monkeypatch, tmp_path):
    vault = tmp_path / "ObsidianVault"
    vault.mkdir()
    (vault / "既有经验.md").write_text("# 既有经验\n\nObsidian 笔记内容", encoding="utf-8")
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    monkeypatch.setenv("OBSIDIAN_MANAGED_DIR", "TeamKnowledge")

    imported = json.loads(steward.kb_import("obsidian", dry_run=False))
    assert len(imported["imported"]) == 1
    make_entry(title="Obsidian MCP", body="正式条目", eid="kb_000000000206")

    dry = steward.kb_export("obsidian", "push", True)
    assert '"dry_run": true' in dry and not (vault / "TeamKnowledge").exists()
    result = steward.kb_export("obsidian", "push", False)
    assert '"status": "succeeded"' in result
    entries = list((vault / "TeamKnowledge").rglob("*.md"))
    assert len(entries) == 1 and read_entry(entries[0])[0]["id"] == "kb_000000000206"
    assert (vault / "既有经验.md").read_text(encoding="utf-8") == "# 既有经验\n\nObsidian 笔记内容"
    reimport = json.loads(steward.kb_import("obsidian", dry_run=True))
    assert reimport["would_import"] == []
