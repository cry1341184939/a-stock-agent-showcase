from __future__ import annotations

from dataclasses import dataclass, field


PROVIDER_KINDS = {
    "internal",
    "agent",
    "http",
    "cli",
    "model_context_protocol",
    "a2a",
}


@dataclass(frozen=True)
class ProviderManifest:
    provider_id: str
    kind: str
    version: str
    description: str
    read_only: bool = True
    target_agent_id: str = ""
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        if not str(self.provider_id or "").strip():
            raise ValueError("provider_id_required")
        if self.kind not in PROVIDER_KINDS:
            raise ValueError("invalid_provider_kind")
        if not str(self.version or "").strip():
            raise ValueError("provider_version_required")

    def to_dict(self):
        return {
            "provider_id": self.provider_id,
            "kind": self.kind,
            "version": self.version,
            "description": self.description,
            "read_only": bool(self.read_only),
            "target_agent_id": self.target_agent_id,
            "metadata": dict(self.metadata),
        }


class ProviderRegistry:
    def __init__(self, providers=()):
        self._providers = {}
        for provider in providers:
            self.register(provider)

    def register(self, provider):
        if not isinstance(provider, ProviderManifest):
            raise ValueError("invalid_provider_manifest")
        if provider.provider_id in self._providers:
            raise ValueError("duplicate_provider")
        self._providers[provider.provider_id] = provider
        return provider

    def get(self, provider_id):
        provider = self._providers.get(str(provider_id or ""))
        if provider is None:
            raise KeyError("provider_not_found")
        return provider

    def catalog(self):
        return [
            self._providers[key].to_dict()
            for key in sorted(self._providers)
        ]


class AgentCallGateway:
    """Plans agent-to-agent routes; execution remains in Supervisor DAG."""

    def __init__(self, agent_registry, provider_registry):
        self.agent_registry = agent_registry
        self.provider_registry = provider_registry

    def _provider_for(self, card):
        provider_id = "agent:" + str(card.agent_id)
        try:
            return self.provider_registry.get(provider_id)
        except KeyError:
            return self.provider_registry.register(
                ProviderManifest(
                    provider_id=provider_id,
                    kind="agent",
                    version=str(card.version),
                    description=str(card.description),
                    read_only=(
                        card.lifecycle_status in {"read_only", "sandbox"}
                    ),
                    target_agent_id=str(card.agent_id),
                    metadata={
                        "task_types": list(card.task_types),
                        "governance_scope": str(card.governance_scope),
                    },
                )
            )

    def plan(
        self,
        *,
        caller_agent_id,
        target_agent_id,
        task_type,
        objective,
        task_id,
        inputs=None,
    ):
        try:
            caller = self.agent_registry.get(str(caller_agent_id))
        except KeyError:
            return {
                "ok": False,
                "error_code": "caller_agent_not_found",
            }
        try:
            target = self.agent_registry.get(str(target_agent_id))
        except KeyError:
            return {
                "ok": False,
                "error_code": "target_agent_not_found",
            }
        if target.lifecycle_status not in {"read_only", "sandbox"}:
            return {
                "ok": False,
                "error_code": "target_agent_not_available",
            }
        if str(task_type) not in set(target.task_types):
            return {
                "ok": False,
                "error_code": "agent_task_not_allowed",
            }
        provider = self._provider_for(target)
        return {
            "ok": True,
            "caller_agent_id": str(caller.agent_id),
            "target_agent_id": str(target.agent_id),
            "task_id": str(task_id),
            "task_type": str(task_type),
            "objective": str(objective or ""),
            "inputs": dict(inputs or {}),
            "provider": provider.to_dict(),
            "read_only": bool(provider.read_only),
            "requires_supervisor_dispatch": True,
            "requires_policy": True,
            "contract": {
                "agent_id": str(target.agent_id),
                "task_type": str(task_type),
                "governance_scope": str(target.governance_scope),
                "risk_class": "read_only",
            },
        }


__all__ = [
    "AgentCallGateway",
    "PROVIDER_KINDS",
    "ProviderManifest",
    "ProviderRegistry",
]
