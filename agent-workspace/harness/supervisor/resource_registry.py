from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field


RESOURCE_ID_RE = re.compile(
    r"^(agent|tool|artifact|incident|policy|replay):"
    r"[a-z0-9_.-]{2,100}$"
)
RESOURCE_KINDS = {
    "agent",
    "tool",
    "artifact",
    "incident",
    "policy",
    "replay",
}
RESOURCE_STATUSES = {
    "planned",
    "read_only",
    "sandbox",
    "candidate",
    "production",
    "retired",
}


@dataclass(frozen=True)
class ResourceRegistration:
    resource_id: str
    resource_kind: str
    schema_version: str
    permissions: tuple
    tool_versions: dict
    retention_policy: str
    status: str
    resource_domain: str
    metadata: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


class ResourceRegistry:
    def __init__(self):
        self._items = {}

    def register(self, item):
        if item.resource_kind not in RESOURCE_KINDS:
            raise ValueError("invalid_resource_kind")
        if not RESOURCE_ID_RE.fullmatch(item.resource_id):
            raise ValueError("invalid_resource_id")
        if not item.resource_id.startswith(
            item.resource_kind + ":"
        ):
            raise ValueError("resource_kind_prefix_mismatch")
        if not str(item.schema_version or "").strip():
            raise ValueError("schema_version_required")
        if not str(item.retention_policy or "").strip():
            raise ValueError("retention_policy_required")
        if item.status not in RESOURCE_STATUSES:
            raise ValueError("invalid_resource_status")
        if not str(item.resource_domain or "").strip():
            raise ValueError("resource_domain_required")
        if item.resource_id in self._items:
            raise ValueError("duplicate_resource")
        self._items[item.resource_id] = item
        return item

    def get(self, resource_id):
        if resource_id not in self._items:
            raise KeyError(resource_id)
        return self._items[resource_id]

    def list_public(self):
        return [
            self._items[resource_id].to_dict()
            for resource_id in sorted(self._items)
        ]


__all__ = [
    "RESOURCE_KINDS",
    "RESOURCE_STATUSES",
    "ResourceRegistration",
    "ResourceRegistry",
]
