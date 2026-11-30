from __future__ import annotations


INCIDENT_STATUSES = {
    "pending",
    "acknowledged",
    "diagnosing",
    "candidate_ready",
    "awaiting_confirmation",
    "executing",
    "verifying",
    "resolved",
    "failed",
    "ignored",
}

TRANSITIONS = {
    "pending": {"acknowledged", "ignored"},
    "acknowledged": {"diagnosing", "ignored"},
    "diagnosing": {"candidate_ready", "failed"},
    "candidate_ready": {"awaiting_confirmation", "failed"},
    "awaiting_confirmation": {"executing", "ignored", "failed"},
    "executing": {"verifying", "failed"},
    "verifying": {"resolved", "failed"},
    "resolved": set(),
    "failed": {"diagnosing", "ignored"},
    "ignored": set(),
}


def transition_incident(current, target):
    current = str(current or "").strip()
    target = str(target or "").strip()
    if current not in INCIDENT_STATUSES or target not in INCIDENT_STATUSES:
        raise ValueError("invalid_incident_status")
    if target not in TRANSITIONS[current]:
        raise ValueError("invalid_incident_transition")
    return target


__all__ = ["INCIDENT_STATUSES", "TRANSITIONS", "transition_incident"]
