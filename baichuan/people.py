"""人员授权表（谁能指挥 bot，SPEC_multibot.md §2，决策点 D3）。

people 段为空 = 白名单未启用（兼容旧行为，router 侧同语义）。
裁决与 access key 授权正交：key 决定「这个调用方能不能碰项目」，
白名单决定「这个自然人能不能驱动 bot 的写权限」。
"""
from __future__ import annotations

ROLES = ("admin", "member", "viewer")
_ROLE_RANK = {role: i for i, role in enumerate(ROLES)}


def load_people(cfg: dict) -> list[dict]:
    """校验并返回白名单：[{open_id, role, projects}]；projects 空 = 适用全部项目。"""
    raw = cfg.get("people") or []
    if not isinstance(raw, list):
        raise ValueError("kb-config people 必须是数组")
    out: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"people 第 {index + 1} 项必须是映射")
        open_id = str(item.get("open_id", "")).strip()
        if not open_id:
            raise ValueError(f"people 第 {index + 1} 项缺少 open_id")
        if open_id in seen:
            raise ValueError(f"people 的 open_id 重复: {open_id}")
        role = str(item.get("role", "")).strip()
        if role not in ROLES:
            raise ValueError(f"people[{open_id}] 的 role 必须是 {list(ROLES)} 之一")
        projects = item.get("projects") or []
        if not isinstance(projects, list) or not all(isinstance(p, str) for p in projects):
            raise ValueError(f"people[{open_id}] 的 projects 必须是字符串数组")
        seen.add(open_id)
        out.append({"open_id": open_id, "role": role,
                    "projects": sorted({p.strip() for p in projects if p.strip()})})
    return out


def whitelist_enabled(cfg: dict) -> bool:
    return bool(load_people(cfg))


def role_of(cfg: dict, open_id: str, project_id: str = "") -> str | None:
    """白名单命中则返回该人在该项目上的最高角色；未命中返回 None。"""
    best: str | None = None
    for person in load_people(cfg):
        if person["open_id"] != open_id:
            continue
        if person["projects"] and project_id and project_id not in person["projects"]:
            continue
        if person["projects"] and not project_id:
            continue
        if best is None or _ROLE_RANK[person["role"]] > _ROLE_RANK[best]:
            best = person["role"]
    return best


def can_drive(cfg: dict, open_id: str, project_id: str = "", *, write: bool = True) -> bool:
    """白名单未启用时恒 True；启用时按角色裁决（viewer 不能驱动写）。"""
    people = load_people(cfg)
    if not people:
        return True
    role = role_of(cfg, open_id, project_id)
    if role is None:
        return False
    return not (write and role == "viewer")
