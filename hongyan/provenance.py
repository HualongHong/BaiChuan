"""条目前世今生（PROV-O  lite）：从既有事实组合溯源链，不新增存储格式。

设计取舍：git 历史 + ledger 事件 + feedback 记录已经是权威事实，本模块
只做**查询侧组合**（entity → wasDerivedFrom → activity/agent 的近似），
不把溯源副本写进 frontmatter（避免双写漂移）。

链的结构：
    entry（frontmatter：source/feedback_ref/supersedes/created/updated）
      → feedback 记录（若 feedback_ref 可解析）
      → ledger 事件（.steward/ledger.jsonl 中引用该条目/反馈的行）
      → git 历史（条目文件的提交轨迹，若在 git 工作区内）
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .entries import iter_entries, read_entry, rel
from . import feedback as fbmod
from .paths import Layout
from .security import redact_sensitive


def _find_entry(root: Path, entry_id: str):
    needle = entry_id.strip()
    for path in iter_entries(root, subdirs=("knowledge", "candidates")):
        try:
            fm, body = read_entry(path)
        except Exception:
            continue
        if str(fm.get("id", "")) == needle or path.name.startswith(needle):
            return path, fm, body
    return None, None, None


def _find_feedback(root: Path, feedback_id: str):
    needle = (feedback_id or "").strip()
    if not needle:
        return None
    for path, rec in fbmod.iter_feedback(root):
        if rec.get("feedback_id") == needle:
            return path, rec
    return None


def _ledger_events(lay: Layout, needles: set[str], limit: int = 50) -> list[dict]:
    if not lay.ledger.is_file():
        return []
    events: list[dict] = []
    try:
        lines = lay.ledger.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        blob = json.dumps(rec, ensure_ascii=False)
        if any(n and n in blob for n in needles):
            events.append(rec)
            if len(events) >= limit:
                break
    return list(reversed(events))


def _git_history(root: Path, path: Path, limit: int = 20) -> list[dict]:
    """条目文件的提交轨迹；非 git 环境/失败时返回空列表（不抛错）。"""
    try:
        rel_path = rel(root, path)
        out = subprocess.run(
            ["git", "log", f"-{limit}", "--format=%H|%h|%ad|%an|%s",
             "--date=short", "--", rel_path],
            cwd=root, capture_output=True, text=True, timeout=15)
        if out.returncode != 0:
            return []
        history = []
        for line in out.stdout.splitlines():
            parts = line.split("|", 4)
            if len(parts) != 5:
                continue
            full, short, date, author, subject = parts
            history.append({"commit": short, "date": date,
                            "author": redact_sensitive(author),
                            "subject": redact_sensitive(subject)})
        return history
    except Exception:
        return []


def lineage(root: str | Path, entry_id: str) -> dict:
    """组装条目溯源链；条目不存在时返回 {"error": ...}。"""
    root = Path(root)
    lay = Layout(root)
    path, fm, _body = _find_entry(root, entry_id)
    if fm is None:
        return {"error": f"条目不存在: {entry_id}"}

    entry = {
        "id": fm.get("id", ""),
        "title": redact_sensitive(str(fm.get("title", ""))),
        "domain": fm.get("domain", ""),
        "lifecycle": fm.get("lifecycle", ""),
        "source": fm.get("source", ""),
        "created": fm.get("created", ""),
        "updated": fm.get("updated", ""),
        "path": rel(root, path) if path else "",
        "feedback_ref": fm.get("feedback_ref", ""),
        "supersedes": fm.get("supersedes", ""),
    }

    feedback = None
    fb_path, fb_rec = _find_feedback(root, str(fm.get("feedback_ref", "")))
    if fb_rec is not None:
        feedback = {
            "feedback_id": fb_rec.get("feedback_id", ""),
            "issue_type": fb_rec.get("issue_type", ""),
            "source_agent": fb_rec.get("source_agent", ""),
            "submitted_at": fb_rec.get("submitted_at", ""),
            "sync_status": fb_rec.get("sync_status", ""),
            "scenario": redact_sensitive(str(fb_rec.get("scenario", ""))[:300]),
            "path": rel(root, fb_path) if fb_path else "",
        }

    needles = {str(fm.get("id", "")), str(fm.get("feedback_ref", ""))}
    return {
        "entry": entry,
        "feedback": feedback,
        "ledger": _ledger_events(lay, needles),
        "history": _git_history(root, path) if path else [],
    }
