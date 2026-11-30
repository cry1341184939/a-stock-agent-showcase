from __future__ import annotations

import re
from dataclasses import dataclass, field

from harness.contracts import stable_hash

from .capabilities import HIGH_RISK_CAPABILITIES
from .observability.schema import validate_tool_value


TOOL_LIFECYCLES = frozenset({
    "active",
    "deprecated",
    "retired",
})
TOOL_RISKS = frozenset({
    "read_only",
    "sandbox",
    "high",
})


def _version_key(value):
    parts = re.findall(r"\d+", str(value or ""))
    return tuple(int(item) for item in parts) or (0,)


def _tokens(value):
    return {
        item.lower()
        for item in re.split(
            r"[^0-9A-Za-z\u4e00-\u9fff]+",
            str(value or ""),
        )
        if item
    }


@dataclass(frozen=True)
class ToolCard:
    tool_id: str
    version: str
    description: str
    tags: tuple = ()
    task_types: tuple = ()
    input_schema: dict = field(default_factory=dict)
    output_schema: dict = field(default_factory=dict)
    risk_class: str = "read_only"
    resource_domains: tuple = ()
    capabilities: tuple = ()
    lifecycle: str = "active"
    replacement_tool: str = ""
    provider_id: str = "internal"
    normalizer_version: str = "1"

    def __post_init__(self):
        for key in ("tool_id", "version", "description", "provider_id"):
            if not str(getattr(self, key) or "").strip():
                raise ValueError("tool_card_field_required:" + key)
        if self.lifecycle not in TOOL_LIFECYCLES:
            raise ValueError("tool_lifecycle_invalid")
        if self.risk_class not in TOOL_RISKS:
            raise ValueError("tool_risk_invalid")
        object.__setattr__(
            self,
            "tags",
            tuple(str(item) for item in self.tags if item),
        )
        object.__setattr__(
            self,
            "task_types",
            tuple(str(item) for item in self.task_types if item),
        )
        object.__setattr__(
            self,
            "resource_domains",
            tuple(str(item) for item in self.resource_domains if item),
        )
        object.__setattr__(
            self,
            "capabilities",
            tuple(str(item) for item in self.capabilities if item),
        )

    def schema_hash(self):
        return stable_hash({
            "input_schema": dict(self.input_schema),
            "output_schema": dict(self.output_schema),
            "normalizer_version": str(self.normalizer_version),
        })

    def to_dict(self):
        return {
            "tool_id": self.tool_id,
            "version": self.version,
            "description": self.description,
            "tags": list(self.tags),
            "task_types": list(self.task_types),
            "input_schema": dict(self.input_schema),
            "output_schema": dict(self.output_schema),
            "input_schema_hash": stable_hash(dict(self.input_schema)),
            "output_schema_hash": stable_hash(dict(self.output_schema)),
            "schema_hash": self.schema_hash(),
            "risk_class": self.risk_class,
            "resource_domains": list(self.resource_domains),
            "capabilities": list(self.capabilities),
            "lifecycle": self.lifecycle,
            "replacement_tool": self.replacement_tool,
            "provider_id": self.provider_id,
            "normalizer_version": self.normalizer_version,
        }

    @classmethod
    def from_dict(cls, value):
        payload = dict(value or {})
        for key in (
            "input_schema_hash",
            "output_schema_hash",
            "schema_hash",
        ):
            payload.pop(key, None)
        return cls(**payload)


class ToolGovernanceCatalog:
    def __init__(self):
        self._cards = {}

    def register(self, value):
        card = value if isinstance(value, ToolCard) else ToolCard.from_dict(value)
        key = (card.tool_id, card.version)
        if key in self._cards:
            raise ValueError("tool_card_duplicate")
        self._cards[key] = card
        return card

    @classmethod
    def from_tool_manifests(cls, manifests):
        catalog = cls()
        for item in manifests or ():
            payload = dict(item or {})
            capabilities = tuple(
                str(value)
                for value in payload.get("required_capabilities") or ()
            )
            if set(capabilities) & HIGH_RISK_CAPABILITIES:
                risk_class = "high"
            elif payload.get("read_only"):
                risk_class = "read_only"
            else:
                risk_class = "sandbox"
            tool_id = str(payload.get("tool_name") or "")
            catalog.register(ToolCard(
                tool_id=tool_id,
                version=str(payload.get("version") or "0.0.0"),
                description=str(payload.get("description") or tool_id),
                tags=tuple(
                    part for part in tool_id.split(".") if part
                ),
                input_schema=dict(payload.get("input_schema") or {}),
                output_schema=dict(payload.get("output_schema") or {}),
                risk_class=risk_class,
                resource_domains=(
                    str(payload.get("resource_domain") or ""),
                ),
                capabilities=capabilities,
                provider_id=str(payload.get("provider_id") or "internal"),
            ))
        return catalog

    def _tool_ids(self):
        return {tool_id for tool_id, _ in self._cards}

    def _latest(self, tool_id, include_versions=False):
        rows = [
            card for (candidate, _), card in self._cards.items()
            if candidate == str(tool_id)
        ]
        if not rows:
            return None
        rows.sort(key=lambda item: _version_key(item.version), reverse=True)
        return rows if include_versions else rows[0]

    def snapshot(self):
        items = [
            card.to_dict()
            for card in sorted(
                self._cards.values(),
                key=lambda item: (item.tool_id, _version_key(item.version)),
            )
        ]
        return {
            "items": items,
            "count": len(items),
            "catalog_hash": stable_hash(items),
            "schema_version": 1,
        }

    def select(
        self,
        task_type,
        task_description,
        allowed_tools,
        task_tags=(),
        top_k=5,
        include_deprecated=False,
    ):
        allowed = {str(item) for item in allowed_tools or () if item}
        required_tags = {
            str(item).lower() for item in task_tags or () if item
        }
        description_tokens = _tokens(task_description)
        ranked = []
        for tool_id in sorted(allowed):
            card = self._latest(tool_id)
            if card is None:
                continue
            if card.lifecycle == "retired":
                continue
            if card.lifecycle == "deprecated" and not include_deprecated:
                continue
            score = 0.0
            reasons = []
            if str(task_type) in card.task_types:
                score += 10.0
                reasons.append("task_type_match")
            card_tags = {item.lower() for item in card.tags}
            tag_hits = required_tags.intersection(card_tags)
            if tag_hits:
                score += 3.0 * len(tag_hits)
                reasons.append("tag_match")
            text_tokens = _tokens(
                " ".join((
                    card.tool_id,
                    card.description,
                    " ".join(card.tags),
                ))
            )
            overlap = description_tokens.intersection(text_tokens)
            if overlap:
                score += min(2.0, 0.25 * len(overlap))
                reasons.append("description_overlap")
            if card.risk_class == "read_only":
                score += 0.1
                reasons.append("read_only_preferred")
            if score <= 0:
                score = 0.01
                reasons.append("allowed_fallback")
            ranked.append({
                **card.to_dict(),
                "score": round(score, 3),
                "selection_reasons": reasons,
            })
        ranked.sort(
            key=lambda item: (
                -float(item["score"]),
                item["tool_id"],
                _version_key(item["version"]),
            )
        )
        limit = max(1, min(int(top_k or 5), 50))
        return {
            "items": ranked[:limit],
            "recalled": len(ranked),
            "top_k": limit,
            "allowed_scope_count": len(allowed),
            "permission_narrowed_only": True,
            "permissions_granted": [],
        }

    def validate_invocation(
        self,
        tool_id,
        version,
        arguments,
        expected_schema_hash="",
    ):
        tool_id = str(tool_id or "")
        if tool_id not in self._tool_ids():
            return self._validation_error("tool_unknown")
        card = self._cards.get((tool_id, str(version or "")))
        if card is None:
            return self._validation_error("tool_version_unknown")
        if card.lifecycle == "retired":
            return self._validation_error("tool_retired")
        if (
            expected_schema_hash
            and str(expected_schema_hash) != card.schema_hash()
        ):
            return self._validation_error("schema_hash_drift")
        try:
            validate_tool_value(
                card.input_schema,
                dict(arguments or {}),
            )
        except ValueError:
            return self._validation_error("input_schema_invalid")
        return {
            "ok": True,
            "error_code": "",
            "tool_id": tool_id,
            "version": card.version,
            "schema_hash": card.schema_hash(),
            "lifecycle": card.lifecycle,
            "warning": (
                "deprecated_tool"
                if card.lifecycle == "deprecated"
                else ""
            ),
        }

    def normalize_result(
        self,
        tool_id,
        version,
        value,
        expected_schema_hash="",
    ):
        tool_id = str(tool_id or "")
        if tool_id not in self._tool_ids():
            return self._validation_error("tool_unknown")
        card = self._cards.get((tool_id, str(version or "")))
        if card is None:
            return self._validation_error("tool_version_unknown")
        if card.lifecycle == "retired":
            return self._validation_error("tool_retired")
        if (
            expected_schema_hash
            and str(expected_schema_hash) != card.schema_hash()
        ):
            return self._validation_error("schema_hash_drift")
        try:
            validate_tool_value(
                card.output_schema,
                value,
                label="output",
            )
        except ValueError:
            return self._validation_error("output_schema_invalid")
        return {
            "ok": True,
            "error_code": "",
            "tool_id": tool_id,
            "version": card.version,
            "schema_hash": card.schema_hash(),
            "normalizer_version": card.normalizer_version,
            "value": value,
        }

    @staticmethod
    def _validation_error(code):
        return {
            "ok": False,
            "error_code": str(code),
            "tool_id": "",
            "version": "",
            "schema_hash": "",
            "lifecycle": "",
            "warning": "",
        }

    def compare_observed(self, observed):
        current = {
            (card.tool_id, card.version): card
            for card in self._latest_all_versions()
        }
        incoming = {}
        for item in observed or ():
            card = item if isinstance(item, ToolCard) else ToolCard.from_dict(item)
            incoming[(card.tool_id, card.version)] = card
        new_rows = []
        missing_rows = []
        schema_changed = []
        lifecycle_changed = []
        for key, card in incoming.items():
            existing = current.get(key)
            if existing is None:
                new_rows.append(card.to_dict())
                continue
            if existing.schema_hash() != card.schema_hash():
                schema_changed.append({
                    "tool_id": key[0],
                    "version": key[1],
                    "expected_schema_hash": existing.schema_hash(),
                    "observed_schema_hash": card.schema_hash(),
                })
            if existing.lifecycle != card.lifecycle:
                lifecycle_changed.append({
                    "tool_id": key[0],
                    "version": key[1],
                    "expected": existing.lifecycle,
                    "observed": card.lifecycle,
                })
        for key, card in current.items():
            if key not in incoming:
                missing_rows.append(card.to_dict())
        return {
            "clean": not (
                new_rows
                or missing_rows
                or schema_changed
                or lifecycle_changed
            ),
            "new_tools": new_rows,
            "missing_tools": missing_rows,
            "schema_changed": schema_changed,
            "lifecycle_changed": lifecycle_changed,
        }

    def _latest_all_versions(self):
        rows = {}
        for card in self._cards.values():
            key = card.tool_id
            current = rows.get(key)
            if current is None or _version_key(card.version) > _version_key(
                current.version
            ):
                rows[key] = card
        return list(rows.values())


__all__ = [
    "TOOL_LIFECYCLES",
    "TOOL_RISKS",
    "ToolCard",
    "ToolGovernanceCatalog",
]
