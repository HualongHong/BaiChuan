"""领域模型（字段名与 SPEC §4.2 / §5 一致）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

STATUS_ACTIVE = "active"
STATUS_ARCHIVED = "archived"

#: 语义角色（SPEC §4.1）：项目多维表格里被 Router 暴露的三张表。
#: 受控读写工具只接受这些角色，不接受外部传入的 table_id。
ROLE_ARTIFACT_REGISTRY = "artifact_registry"
ROLE_METRIC_LONG = "metric_long"
ROLE_REVIEW_TABLE = "review_table"

TABLE_ROLES = (
    ROLE_ARTIFACT_REGISTRY,
    ROLE_METRIC_LONG,
    ROLE_REVIEW_TABLE,
)

#: v2.2 虚拟角色：wiki/docx 工具的 ACL 授权单元（SPEC v2.2 §2）。
#: 不进 TABLE_ROLES、不参与 bitable 的 _resolve_role，只用于 ACL 判定。
WIKI_ROLE = "wiki"

#: 角色 -> Project 上的表标识字段名
ROLE_TABLE_FIELDS = {
    ROLE_ARTIFACT_REGISTRY: "registry_table_id",
    ROLE_METRIC_LONG: "metric_table_id",
    ROLE_REVIEW_TABLE: "review_table_id",
}


@dataclass
class Project:
    project_id: str
    display_name: str = ""
    space_id: str = ""
    base_app_token: str = ""
    registry_table_id: str = ""
    metric_table_id: str = ""
    review_table_id: str = ""
    project_chat_id: str = ""
    status: str = STATUS_ACTIVE
    synced_at: str = ""
    tenant_id: str = "default"  # SPEC v2.3：注册表行归属的飞书应用

    @property
    def archived(self) -> bool:
        return (self.status or "").lower() != STATUS_ACTIVE

    def table_id_for_role(self, role: str) -> str:
        """角色 -> 真实 table_id（仅 Router 内部使用，不外泄）。"""
        field = ROLE_TABLE_FIELDS.get(role, "")
        return (getattr(self, field, "") or "") if field else ""

    def roles_present(self) -> List[str]:
        """注册表里实际登记了的语义角色。"""
        return [role for role in TABLE_ROLES if self.table_id_for_role(role)]

    def summary(self) -> Dict[str, Any]:
        """ProjectSummary：只含标识与状态，**不含任何资源标识**（SPEC §7.5）。"""
        return {
            "project_id": self.project_id,
            "display_name": self.display_name,
            "status": self.status,
            "synced_at": self.synced_at,
        }

    @classmethod
    def from_row(cls, row) -> "Project":
        return cls(
            project_id=row["project_id"],
            display_name=row["display_name"] or "",
            space_id=row["space_id"] or "",
            base_app_token=row["base_app_token"] or "",
            registry_table_id=row["registry_table_id"] or "",
            metric_table_id=row["metric_table_id"] or "",
            review_table_id=row["review_table_id"] or "",
            project_chat_id=row["project_chat_id"] or "",
            status=row["status"] or STATUS_ACTIVE,
            synced_at=row["synced_at"] or "",
            tenant_id=row["tenant_id"] if "tenant_id" in row.keys() else "default",
        )


@dataclass
class PendingMessage:
    id: int
    message_id: str
    chat_id: str
    project_id: Optional[str]
    sender_id: Optional[str]
    content: str
    status: str
    retry_count: int
    created_at: str
    locked_at: Optional[str] = None
    tenant_id: str = "default"

    @classmethod
    def from_row(cls, row) -> "PendingMessage":
        return cls(
            id=row["id"],
            message_id=row["message_id"],
            chat_id=row["chat_id"],
            project_id=row["project_id"],
            sender_id=row["sender_id"],
            content=row["content"] or "",
            status=row["status"] or "pending",
            retry_count=row["retry_count"] or 0,
            created_at=row["created_at"] or "",
            locked_at=row["locked_at"],
            tenant_id=row["tenant_id"] if "tenant_id" in row.keys() else "default",
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "message_id": self.message_id,
            "chat_id": self.chat_id,
            "sender_id": self.sender_id,
            "content": self.content,
            "project_id": self.project_id,
            "tenant_id": self.tenant_id,
        }
