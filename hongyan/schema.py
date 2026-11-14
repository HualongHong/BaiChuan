"""kb-v1 条目 frontmatter 与 feedback 记录的校验。

必填字段表必须与 kb-steward/SKILL.md、kb-feedback/SKILL.md 中描述的完全一致。
允许额外字段（如 supersedes、feedback_ref），校验器只对必填项严格。
"""
from __future__ import annotations

import re
import secrets
from datetime import date
from pathlib import Path

import yaml

CONVENTION = "kb-v1"
TYPES = {"pitfall", "discipline", "domain-knowledge", "de-ai"}
LIFECYCLES = {"candidate", "active", "stale", "archived"}
SOURCES = {"manual", "feedback", "import"}
ISSUE_TYPES = {"missing", "incorrect", "outdated", "conflict", "ambiguity"}
USAGE_EVENTS = {"recalled", "retained", "overridden"}

REQUIRED_FIELDS = [
    "id", "convention", "title", "type", "domain", "tags",
    "created", "updated", "lifecycle", "quality", "source",
]

_ID_RE = re.compile(r"^(kb|fb)_[0-9a-f]{12}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def new_id(prefix: str = "kb") -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def parse_frontmatter(text: str) -> tuple[dict | None, str, str | None]:
    """拆出 (frontmatter dict, 正文, 错误)。frontmatter 缺失/非法时 fm=None。"""
    if not text.startswith("---"):
        return None, text, "缺少 frontmatter（文件须以 --- 开头）"
    end = text.find("\n---", 3)
    if end == -1:
        return None, text, "frontmatter 未闭合（缺少结束的 ---）"
    raw = text[3:end].strip("\n")
    body = text[end + 4:].lstrip("\n")
    try:
        fm = yaml.safe_load(raw)
    except yaml.YAMLError as e:
        return None, body, f"frontmatter 不是合法 YAML: {e}"
    if not isinstance(fm, dict):
        return None, body, "frontmatter 必须是 YAML 映射"
    return fm, body, None


def dump_entry(fm: dict, body: str) -> str:
    head = yaml.safe_dump(fm, allow_unicode=True, sort_keys=False, width=1000).strip()
    return f"---\n{head}\n---\n{body.rstrip()}\n"


def validate_frontmatter(fm: dict, known_domains: set[str] | None = None) -> list[str]:
    errs: list[str] = []
    for field in REQUIRED_FIELDS:
        if field not in fm:
            errs.append(f"缺少必填字段: {field}")
    if errs:
        return errs  # 缺字段时其余检查无意义

    if not _ID_RE.match(str(fm["id"])):
        errs.append(f"id 必须是 kb_<12hex> 形式，当前: {fm['id']!r}")
    if fm["convention"] != CONVENTION:
        errs.append(f"convention 必须精确为 {CONVENTION!r}，当前: {fm['convention']!r}")
    if not str(fm["title"]).strip():
        errs.append("title 不能为空")
    if fm["type"] not in TYPES:
        errs.append(f"type 必须是 {sorted(TYPES)} 之一，当前: {fm['type']!r}")
    if known_domains is not None and fm["domain"] not in known_domains:
        errs.append(f"domain {fm['domain']!r} 未在 kb-config.yaml 中声明")
    tags = fm["tags"]
    if not isinstance(tags, list) or len(tags) < 1:
        errs.append("tags 必须是至少 1 个元素的列表")
    for dkey in ("created", "updated"):
        if not _DATE_RE.match(str(fm[dkey])):
            errs.append(f"{dkey} 必须是 YYYY-MM-DD，当前: {fm[dkey]!r}")
    if fm["lifecycle"] not in LIFECYCLES:
        errs.append(f"lifecycle 必须是 {sorted(LIFECYCLES)} 之一，当前: {fm['lifecycle']!r}")
    q = fm["quality"]
    if not isinstance(q, int) or isinstance(q, bool) or not (0 <= q <= 10):
        errs.append(f"quality 必须是 0-10 的整数，当前: {q!r}")
    if fm["source"] not in SOURCES:
        errs.append(f"source 必须是 {sorted(SOURCES)} 之一，当前: {fm['source']!r}")
    return errs


def validate_entry_text(text: str, known_domains: set[str] | None = None) -> list[str]:
    fm, _body, err = parse_frontmatter(text)
    if err:
        return [err]
    return validate_frontmatter(fm, known_domains)


def validate_entry_file(path: str | Path, known_domains: set[str] | None = None) -> list[str]:
    return validate_entry_text(Path(path).read_text(encoding="utf-8"), known_domains)


FEEDBACK_REQUIRED = ["feedback_id", "submitted_at", "source_agent", "issue_type", "scenario"]


def validate_feedback(record: dict) -> list[str]:
    errs: list[str] = []
    for field in FEEDBACK_REQUIRED:
        if field not in record or record[field] in (None, ""):
            errs.append(f"缺少必填字段: {field}")
    if errs:
        return errs
    if not _ID_RE.match(str(record["feedback_id"])):
        errs.append(f"feedback_id 必须是 fb_<12hex>，当前: {record['feedback_id']!r}")
    if record["issue_type"] not in ISSUE_TYPES:
        errs.append(f"issue_type 必须是 {sorted(ISSUE_TYPES)} 之一，当前: {record['issue_type']!r}")
    return errs


def today() -> str:
    return date.today().isoformat()
