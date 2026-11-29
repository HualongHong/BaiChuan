"""边界断言：feedback 不入 git 远端；ima outbox 只含 knowledge/。"""
from __future__ import annotations

import subprocess
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent


def test_gitignore_covers_feedback_and_steward_state():
    text = (SRC / ".gitignore").read_text(encoding="utf-8")
    assert "/feedback-inbox/" in text
    assert "/candidates/" in text
    assert "/archive/" in text
    assert "/knowledge/" in text
    assert "/review-queue/" in text
    assert "/connectors/feishu/inbox/" in text
    assert "/connectors/ima/inbox/" in text
    assert ".env.*" in text
    assert "*.pem" in text
    assert "/.steward/" in text
    assert "/.baichuan-runtime/" in text


def test_git_tracked_files_exclude_feedback(repo, make_feedback):
    make_feedback(scenario="不应被 git 跟踪")
    out = subprocess.run(["git", "ls-files"], cwd=repo, capture_output=True, text=True).stdout
    tracked = out.splitlines()
    runtime_prefixes = ("archive/", "candidates/", "feedback-inbox/", "review-queue/",
                        "knowledge/", ".steward/", "connectors/feishu/inbox/",
                        "connectors/ima/inbox/", "connectors/ima/outbox/")
    assert not any(path.startswith(runtime_prefixes) for path in tracked)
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


def test_all_steward_runtime_state_is_ignored(repo):
    for path in (".steward/policy.yaml", ".steward/reports/run-x.json",
                 ".steward/ledger.jsonl", ".steward/sync-state.json"):
        result = subprocess.run(["git", "check-ignore", "-q", "--", path], cwd=repo)
        assert result.returncode == 0, f"运行态未被忽略: {path}"
