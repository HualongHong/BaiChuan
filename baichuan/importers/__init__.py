"""存量知识导入器：外部 *.md → missing 型 feedback 记录 → feedback-inbox/。

保证"所有新知识只能经 feedback-inbox 进入"：导入器不直接写候选区/活跃库。
幂等：feedback_id 由内容哈希确定性生成（fb_<sha1[:12]>），重复导入同一文件
得到同一 id，已存在即跳过。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from .. import feedback as fbmod
from ..paths import Layout


def content_feedback_id(content: str) -> str:
    return "fb_" + hashlib.sha1(content.encode("utf-8")).hexdigest()[:12]


def existing_ids(root: str | Path) -> set[str]:
    return {rec["feedback_id"] for _, rec in fbmod.iter_feedback(root)}


def md_to_record(text: str, source_agent: str, source_ref: str) -> dict:
    title = ""
    for line in text.splitlines():
        if line.startswith("#"):
            title = line.lstrip("# ").strip()
            break
    scenario = (title or Path(source_ref).stem)[:200]
    return {
        "issue_type": "missing",
        "source_agent": source_agent,
        "target_entry": "",
        "scenario": f"存量导入（{source_ref}）：{scenario}",
        "suggested_fix": text.strip()[:20000],
        "raw_context": f"source_path: {source_ref}",
    }


def import_files(root: str | Path, files: list[tuple[str, str]],
                 source_agent: str, dry_run: bool = True) -> dict:
    """files: [(source_ref, text)]；写入 feedback-inbox/（dry_run 只统计）。"""
    lay = Layout(root)
    have = existing_ids(root)
    todo: list[tuple[str, str]] = []
    skipped: list[str] = []
    for ref, text in files:
        fid = content_feedback_id(text)
        if fid in have:
            skipped.append(ref)
        else:
            todo.append((ref, text))
    summary = {"would_import": [r for r, _ in todo], "skipped_duplicates": skipped,
               "imported": [], "dry_run": dry_run}
    if dry_run:
        return summary
    lay.feedback_inbox.mkdir(parents=True, exist_ok=True)
    for ref, text in todo:
        rec = md_to_record(text, source_agent, ref)
        path = fbmod.write_feedback(root, rec, feedback_id=content_feedback_id(text))
        summary["imported"].append(str(path.relative_to(lay.runtime)))
    return summary
