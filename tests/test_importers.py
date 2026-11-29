"""存量知识导入器：git / feishu inbox / ima inbox → feedback 记录。"""
from __future__ import annotations

from baichuan import feedback as fbmod
from baichuan.importers import content_feedback_id
from baichuan.importers.feishu_import import import_feishu
from baichuan.importers.git import import_git
from baichuan.importers.ima_import import import_ima


def test_import_git_dry_run_and_apply(repo, tmp_path):
    src = tmp_path / "old-kb"
    (src / "sub").mkdir(parents=True)
    (src / "a.md").write_text("# 旧经验一\n\n内容 A", encoding="utf-8")
    (src / "sub" / "b.md").write_text("# 旧经验二\n\n内容 B", encoding="utf-8")

    dry = import_git(repo, str(src), dry_run=True)
    assert len(dry["would_import"]) == 2
    assert fbmod.iter_feedback(repo) == []

    s = import_git(repo, str(src), dry_run=False)
    assert len(s["imported"]) == 2
    recs = [r for _, r in fbmod.iter_feedback(repo)]
    assert {r["source_agent"] for r in recs} == {"importer-git"}
    assert {r["issue_type"] for r in recs} == {"missing"}
    assert all("git:" in r["scenario"] for r in recs)

    again = import_git(repo, str(src), dry_run=False)
    assert again["imported"] == [] and len(again["skipped_duplicates"]) == 2


def test_import_deterministic_id():
    t1, t2 = "# 标题\n内容", "# 标题\n内容"
    assert content_feedback_id(t1) == content_feedback_id(t2)


def test_import_ima_and_feishu_inbox(repo):
    lay_ima = repo / "connectors/ima/inbox"
    lay_ima.mkdir(parents=True, exist_ok=True)
    (lay_ima / "note.md").write_text("# ima 笔记\n\n内容", encoding="utf-8")
    s = import_ima(repo, dry_run=False)
    assert len(s["imported"]) == 1

    lay_fs = repo / "connectors/feishu/inbox"
    lay_fs.mkdir(parents=True, exist_ok=True)
    (lay_fs / "doc.md").write_text("# 飞书文档\n\n内容", encoding="utf-8")
    s = import_feishu(repo, dry_run=False)
    assert len(s["imported"]) == 1

    agents = {r["source_agent"] for _, r in fbmod.iter_feedback(repo)}
    assert agents == {"importer-ima", "importer-feishu"}
