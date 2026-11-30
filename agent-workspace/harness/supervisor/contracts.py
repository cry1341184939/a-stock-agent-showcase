from __future__ import annotations

import re

from .capabilities import HIGH_RISK_CAPABILITIES, grant_satisfied
from .governance_scopes import require_governance_scope
from .security_models import CapabilityGrant


SAFE_TOOL_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,80}$")


def _grants(values):
    result = []
    for value in values or ():
        if isinstance(value, CapabilityGrant):
            result.append(value)
        elif isinstance(value, str):
            result.append(CapabilityGrant(value, "*"))
        else:
            raise ValueError("invalid_capability_grant")
    return tuple(result)


def _subset(child, parent):
    return all(
        any(grant_satisfied(item, allowed) for allowed in parent)
        for item in child
    )


def validate_agent_card(card):
    from .models import AGENT_LIFECYCLES

    if not card.agent_id.strip() or not card.version.strip():
        raise ValueError("invalid_agent_card")
    if card.lifecycle_status not in AGENT_LIFECYCLES:
        raise ValueError("invalid_lifecycle_status")
    if card.governance_scope:
        require_governance_scope(card.governance_scope)
    if len(set(card.allowed_tools)) != len(card.allowed_tools):
        raise ValueError("duplicate_tool")
    for tool in card.allowed_tools:
        if not tool or not SAFE_TOOL_RE.fullmatch(tool):
            raise ValueError("invalid_tool_name:" + str(tool))
    _grants(card.capabilities)
    return card


def validate_contract(
    contract,
    parent_capabilities,
    parent_tools=None,
    card=None,
):
    from .models import AGENT_LIFECYCLES

    if not contract.objective.strip():
        raise ValueError("objective_required")
    if not contract.acceptance_criteria:
        raise ValueError("acceptance_criteria_required")
    if contract.governance_scope:
        require_governance_scope(contract.governance_scope)
    capabilities = _grants(contract.capabilities)
    parent = _grants(parent_capabilities)
    if not _subset(capabilities, parent):
        raise ValueError("permission_escalation")
    if card is not None:
        if card.lifecycle_status not in AGENT_LIFECYCLES:
            raise ValueError("invalid_lifecycle_status")
        if card.lifecycle_status in {
            "planned",
            "offline",
            "quarantined",
            "retired",
        }:
            raise ValueError("agent_not_available")
        if not _subset(capabilities, _grants(card.capabilities)):
            raise ValueError("capability_not_in_agent_card")
        if (
            card.governance_scope
            and contract.governance_scope
            and contract.governance_scope != card.governance_scope
        ):
            raise ValueError("governance_scope_mismatch")
        missing = set(contract.allowed_tools) - set(card.allowed_tools)
        if missing:
            raise ValueError("tool_not_in_agent_card")
    if parent_tools is not None:
        missing = set(contract.allowed_tools) - set(parent_tools)
        if missing:
            raise ValueError("tool_not_in_parent_task")
    if any(
        item.capability in HIGH_RISK_CAPABILITIES
        for item in capabilities
    ):
        if not contract.plan_hash:
            raise ValueError("plan_hash_required")
        if contract.approval_policy == "none":
            raise ValueError("approval_policy_required")
    return contract


def validate_task_graph(nodes):
    ids = {node.node_id for node in nodes}
    if len(ids) != len(nodes):
        raise ValueError("duplicate_node_id")
    for node in nodes:
        missing = set(node.depends_on) - ids
        if missing:
            raise ValueError("unknown_dependency:" + ",".join(sorted(missing)))
    return list(nodes)


__all__ = ["validate_agent_card", "validate_contract", "validate_task_graph"]
