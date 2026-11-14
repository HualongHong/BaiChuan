"""边界断言：feedback 不入 git 远端；ima outbox 只含 knowledge/。"""
from __future__ import annotations

import subprocess
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent


def test_gitignore_covers_feedback_and_steward_state():
    text = (SRC / ".gitignore").read_text(encoding="utf-8")
    assert "feedback-inbox/*" in text
    assert "connectors/feishu/inbox/*" in text
    assert "connectors/ima/inbox/*" in text
    assert ".env.*" in text
    assert "*.pem" in text
    assert ".steward/reports/" in text
    assert ".steward/ledger.jsonl" in text
    assert ".steward/sync-state.json" in text


def test_git_tracked_files_exclude_feedback(repo, make_feedback):
    make_feedback(scenario="不应被 git 跟踪")
    out = subprocess.run(["git", "ls-files"], cwd=repo, capture_output=True, text=True).stdout
    tracked = out.splitlines()
    assert not any(t.startswith("feedback-inbox/") and t.endswith(".json") for t in tracked)
    assert ".gitignore" in tracked
    assert "kb-config.yaml" in tracked


def test_secrets_and_import_staging_are_ignored(repo):
    private_paths = [
        ".env",
        ".env.local",
        "credentials.json",
        "client-key.pem",
        ".kimi-code/mcp.json",
        "feedback-inbox/private.txt",
        "connectors/feishu/inbox/private.md",
        "connectors/ima/inbox/private.md",
    ]
    for path in private_paths:
        result = subprocess.run(["git", "check-ignore", "-q", "--", path], cwd=repo)
        assert result.returncode == 0, f"未被忽略: {path}"

    example = subprocess.run(["git", "check-ignore", "-q", "--", ".env.example"], cwd=repo)
    assert example.returncode == 1


def test_policy_tracked_but_reports_ignored(repo):
    (repo / ".steward/policy.yaml").write_text("conflict_similarity_threshold: 0.7\n",
                                               encoding="utf-8")
    (repo / ".steward/reports/run-x.json").write_text("{}", encoding="utf-8")
    out = subprocess.run(["git", "status", "--porcelain", "--ignored"],
                         cwd=repo, capture_output=True, text=True).stdout
    assert ".steward/policy.yaml" not in [l[3:] for l in out.splitlines() if l.startswith("!!")]
    # git 会折叠完全未跟踪且被忽略的目录：!! .steward/reports/ 或 !! .steward/
    ignored_lines = [l for l in out.splitlines() if l.startswith("!!")]
    assert any("run-x.json" in l or ".steward/reports" in l or l[3:].rstrip("/") == ".steward"
               for l in ignored_lines), out
