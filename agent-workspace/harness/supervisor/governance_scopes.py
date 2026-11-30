from __future__ import annotations


GOVERNANCE_SCOPES = (
    "main",
    "wechat",
    "research",
    "etf",
    "stock",
    "panel",
    "general",
    "operations",
)
ACTIVE_GOVERNANCE_SCOPES = frozenset({
    "main",
    "research",
    "etf",
    "stock",
    "panel",
})
AGENT_GOVERNANCE_SCOPES = {
    "main_agent": "main",
    "wechat_channel_agent": "wechat",
    "general_agent": "general",
    "knowledge_agent": "research",
    "research_agent": "research",
    "leader_strategy_agent": "research",
    "leader_verification_agent": "research",
    "ladder_synthesis_agent": "research",
    "ladder_verification_agent": "research",
    "ladder_publisher_agent": "research",
    "etf_strategy_agent": "etf",
    "etf_verification_agent": "etf",
    "stock_strategy_agent": "stock",
    "stock_verification_agent": "stock",
    "panel_agent": "panel",
    "operations_agent": "operations",
    "repair_agent": "operations",
    "repair_verification_agent": "operations",
}


def require_governance_scope(value):
    scope = str(value or "").strip()
    if scope not in GOVERNANCE_SCOPES:
        raise ValueError("unknown_governance_scope:" + scope)
    return scope


def scope_for_agent(agent_id):
    value = str(agent_id or "").strip()
    if value not in AGENT_GOVERNANCE_SCOPES:
        raise ValueError("agent_governance_scope_missing:" + value)
    return AGENT_GOVERNANCE_SCOPES[value]


def agents_for_scope(scope):
    scope = require_governance_scope(scope)
    return tuple(sorted(
        agent_id
        for agent_id, value in AGENT_GOVERNANCE_SCOPES.items()
        if value == scope
    ))


__all__ = [
    "GOVERNANCE_SCOPES",
    "ACTIVE_GOVERNANCE_SCOPES",
    "AGENT_GOVERNANCE_SCOPES",
    "require_governance_scope",
    "scope_for_agent",
    "agents_for_scope",
]
