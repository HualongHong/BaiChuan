"""运行工作区与技能代码目录分离。"""
from __future__ import annotations

from baichuan.paths import Layout


def test_runtime_dir_defaults_to_root_and_supports_relative_path(repo, monkeypatch):
    monkeypatch.delenv("BAICHUAN_RUNTIME_DIR", raising=False)
    assert Layout(repo).runtime == repo.resolve()

    monkeypatch.setenv("BAICHUAN_RUNTIME_DIR", ".baichuan-runtime")
    lay = Layout(repo)
    assert lay.root == repo.resolve()
    assert lay.config == repo / "kb-config.yaml"
    assert lay.runtime == (repo / ".baichuan-runtime").resolve()
    assert lay.feedback_inbox == lay.runtime / "feedback-inbox"
