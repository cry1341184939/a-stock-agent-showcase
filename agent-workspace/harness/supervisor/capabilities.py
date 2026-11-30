from __future__ import annotations


READ_ONLY_CAPABILITIES = frozenset({
    "workspace.read",
    "market.read",
    "portfolio.read",
    "research.read",
    "knowledge.read",
    "memory.read",
    "coding.repo.read",
    "coding.test.read",
    "gui.observe",
    "wechat.queue.read",
    "service.read",
    "repair.read",
    "repair.incident.read",
    "document.read",
})

SANDBOX_CAPABILITIES = frozenset({
    "research.inbox.write",
    "research.sandbox.write",
    "research.report.write",
    "knowledge.candidate.write",
    "strategy.candidate.write",
    "document.sandbox.write",
    "memory.candidate.write",
    "coding.worktree.manage",
    "coding.patch.write",
    "coding.test.execute",
    "coding.artifact.write",
    "gui.action",
    "repair.incident.write",
    "repair.sandbox.write",
    "repair.plan.write",
    "repair.verification.write",
})

HIGH_RISK_CAPABILITIES = frozenset({
    "research.production.write",
    "ledger.write",
    "wechat.queue.write",
    "notification.send",
    "strategy.production.write",
    "code.write",
    "service.restart",
    "repair.execute",
})

FORBIDDEN_CAPABILITIES = frozenset({
    "secret.use",
    "credential.export",
})

ALL_CAPABILITIES = (
    READ_ONLY_CAPABILITIES
    | SANDBOX_CAPABILITIES
    | HIGH_RISK_CAPABILITIES
    | FORBIDDEN_CAPABILITIES
)


def require_capability(value):
    capability = str(value or "").strip()
    if capability in FORBIDDEN_CAPABILITIES:
        raise ValueError("forbidden_capability:" + capability)
    if capability not in ALL_CAPABILITIES:
        raise ValueError("unknown_capability:" + capability)
    return capability


def normalize_scope(value):
    scope = str(value or "*").strip().replace("\\", "/").rstrip("/")
    return scope or "*"


def scope_within(child, parent):
    child = normalize_scope(child)
    parent = normalize_scope(parent)
    if parent == "*" or child == parent:
        return True
    if parent.endswith("/*"):
        prefix = parent[:-1]
        return child.startswith(prefix) and len(child) > len(prefix)
    return False


def grant_satisfied(requested, allowed):
    return (
        requested.capability == allowed.capability
        and scope_within(requested.resource_scope, allowed.resource_scope)
    )


__all__ = [
    "READ_ONLY_CAPABILITIES",
    "SANDBOX_CAPABILITIES",
    "HIGH_RISK_CAPABILITIES",
    "FORBIDDEN_CAPABILITIES",
    "ALL_CAPABILITIES",
    "require_capability",
    "normalize_scope",
    "scope_within",
    "grant_satisfied",
]
