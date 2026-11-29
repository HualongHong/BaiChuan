"""feedback 记录的本地暂存读写（feedback-inbox/ 为唯一入口的落点）。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from .paths import Layout
from .schema import new_id, validate_feedback


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def write_feedback(
    root: str | Path,
    record: dict,
    *,
    feedback_id: str | None = None,
) -> Path:
    """写入一条 feedback 记录；补齐 feedback_id/submitted_at/sync_status 后落盘。

    文件名 <ts>-<hash>.json；同内容重复提交会得到相同文件名（幂等）。
    """
    lay = Layout(root)
    lay.feedback_inbox.mkdir(parents=True, exist_ok=True)
    rec = dict(record)
    rec.setdefault("feedback_id", feedback_id or new_id("fb"))
    if not rec.get("submitted_at"):
        rec["submitted_at"] = now_iso()
    rec.setdefault("target_entry", "")
    rec.setdefault("suggested_fix", "")
    rec.setdefault("raw_context", "")
    rec.setdefault("sync_status", "local")  # local | pushed | pulled | failed
    # 把生成的 id/时间回写到调用方 dict，便于调用方直接引用
    record.setdefault("feedback_id", rec["feedback_id"])
    record.setdefault("submitted_at", rec["submitted_at"])
    errs = validate_feedback(rec)
    if errs:
        raise ValueError("feedback 记录不合规: " + "; ".join(errs))
    key = f"{rec['feedback_id']}|{rec['issue_type']}|{rec['scenario']}"
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
    ts = rec["submitted_at"].replace(":", "").replace("+", "p")[:17]
    path = lay.feedback_inbox / f"{ts}-{h}.json"
    path.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def iter_feedback(root: str | Path) -> list[tuple[Path, dict]]:
    lay = Layout(root)
    out: list[tuple[Path, dict]] = []
    if not lay.feedback_inbox.is_dir():
        return out
    for p in sorted(lay.feedback_inbox.glob("*.json")):
        try:
            out.append((p, json.loads(p.read_text(encoding="utf-8"))))
        except (json.JSONDecodeError, OSError):
            continue
    return out


def mark(path: str | Path, **fields) -> dict:
    p = Path(path)
    rec = json.loads(p.read_text(encoding="utf-8"))
    rec.update(fields)
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rec
