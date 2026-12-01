"""条目 → 项目归属表（多项目治理的「软边界」数据层，SPEC_multibot.md §2）。

归属优先级（细 → 粗）：
  frontmatter `project` 字段  >  kb-config `ownership.entries` 条目级覆盖
  >  `domains.<domain>.project_id`  >  无归属。

无归属条目不静默丢弃：调用方按默认目标处理并单独计数（导出层实现）。
"""
from __future__ import annotations

from .config import domains

_ID_PREFIXES = ("kb_", "fb_")


def _validate_entries(entries: object) -> dict[str, str]:
    if entries is None:
        return {}
    if not isinstance(entries, dict):
        raise ValueError("kb-config ownership.entries 必须是映射：条目 id → 项目 id")
    out: dict[str, str] = {}
    for eid, project in entries.items():
        eid = str(eid).strip()
        project = str(project).strip()
        if not eid.startswith(_ID_PREFIXES):
            raise ValueError(f"ownership.entries 的键必须是 kb_/fb_ 条目 id: {eid!r}")
        if not project:
            raise ValueError(f"ownership.entries[{eid!r}] 的项目 id 不能为空")
        out[eid] = project
    return out


def load_ownership(cfg: dict) -> dict[str, str]:
    """校验并返回条目级归属覆盖表（entry_id → project_id）。"""
    raw = (cfg.get("ownership") or {}).get("entries")
    return _validate_entries(raw)


def ownership_projects(cfg: dict) -> set[str]:
    """配置里声明过的全部项目 id（domain 级 + 条目级），供跨配置一致性核对。"""
    projects = {
        str(decl.get("project_id", "")).strip()
        for decl in domains(cfg).values()
    }
    projects |= set(load_ownership(cfg).values())
    return {p for p in projects if p}


def entry_project(fm: dict | None, cfg: dict) -> str | None:
    """按优先级解析单条目的归属项目 id。"""
    fm = fm or {}
    project = str(fm.get("project") or "").strip()
    if project:
        return project
    eid = str(fm.get("id") or "").strip()
    if eid:
        hit = load_ownership(cfg).get(eid)
        if hit:
            return hit
    domain = str(fm.get("domain") or "").strip()
    if domain:
        decl = domains(cfg).get(domain) or {}
        project = str(decl.get("project_id") or "").strip()
        if project:
            return project
    return None


def filter_entries(entries: list[dict], project_id: str, cfg: dict) -> tuple[list[dict], list[dict]]:
    """按归属项目过滤条目列表，返回 (命中, 无归属)。

    无归属条目单独返回，由调用方决定去向（默认目标/计数告警），不允许静默。
    """
    hits, unowned = [], []
    for fm in entries:
        owner = entry_project(fm, cfg)
        (hits if owner == project_id else unowned if owner is None else []).append(fm)
    return hits, unowned
