"""不透明资源句柄（SPEC v2.1 增补 §4.1）。

数据层的真实标识（`base_app_token` / `table_id`）**永不**出现在工具返回体里。
对外只给 `ref` 句柄：`sha256(base_app_token | table_id | project_id)` 的前 12 位十六进制。

句柄是单向哈希且长度截断，无法反推真实标识；句柄只在该项目内有效。
"""

from __future__ import annotations

import hashlib

from .models import Project

REF_PREFIX = "h_"
REF_LENGTH = 12


def table_ref(app_token: str, table_id: str, project_id: str) -> str:
    """为「项目 + 表」生成不透明句柄。"""
    raw = "%s|%s|%s" % (app_token or "", table_id or "", project_id or "")
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return REF_PREFIX + digest[:REF_LENGTH]


def project_refs(project: Project) -> dict:
    """{role: ref}，只含注册表实际登记的角色。"""
    refs = {}
    for role in project.roles_present():
        table_id = project.table_id_for_role(role)
        refs[role] = table_ref(project.base_app_token, table_id, project.project_id)
    return refs


def resolve_role(project: Project, token: str) -> str:
    """把「角色名」或「句柄」解析成角色名。

    句柄必须命中本项目已登记的角色，否则返回空串。
    """
    token = (token or "").strip()
    if not token:
        return ""
    if token in project.roles_present():
        return token
    refs = project_refs(project)
    for role, ref in refs.items():
        if ref == token:
            return role
    return ""
