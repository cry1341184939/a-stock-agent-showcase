from __future__ import annotations

import hashlib
import json
import re
import uuid
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1
PROJECT_ROOT = Path(__file__).resolve().parents[3]
RISK_CLASSES = {"green", "yellow"}
REPAIR_STATES = (
    "pending",
    "acknowledged",
    "diagnosing",
    "planned",
    "verified",
    "waiting_confirmation",
    "executing",
    "post_verifying",
    "resolved",
    "rejected",
    "unstable",
    "expired",
    "cancelled",
    "failed",
    "rolled_back",
    "reconcile_required",
)

ALLOWED_TRANSITIONS = {
    "pending": {"acknowledged", "cancelled"},
    "acknowledged": {"diagnosing", "resolved", "cancelled"},
    "diagnosing": {"planned", "resolved", "failed", "cancelled"},
    "planned": {"verified", "rejected", "unstable"},
    "verified": {"waiting_confirmation", "expired", "cancelled"},
    "waiting_confirmation": {"executing", "expired", "cancelled"},
    "executing": {"post_verifying", "failed", "reconcile_required"},
    "post_verifying": {
        "resolved",
        "rolled_back",
        "reconcile_required",
    },
    "rolled_back": {"diagnosing"},
    "reconcile_required": {"resolved", "failed", "rolled_back"},
    "rejected": set(),
    "unstable": set(),
    "expired": set(),
    "cancelled": set(),
    "failed": set(),
    "resolved": set(),
}

PROTECTED_PATHS = {
    "data_store.db",
    "research/knowledge.db",
    "governance.db",
    "message_agent.db",
    "wechat_channel.db",
    "repair_agent.db",
    "config/secrets.json",
    ".env",
}
PROTECTED_PREFIXES = (
    "c:/windows",
    "c:/program files",
    "c:/programdata",
    "appdata/",
    ".codex/automations",
    "backups/",
)
RED_ACTIONS = {
    "automation.update",
    "credential.read",
    "governance.write",
    "ledger.write",
    "filesystem.bulk_delete",
    "shell.exec",
}


def _now_text() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _canonical(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _normalized_path(value: str) -> str:
    text = _clean(value).replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def _is_protected_path(value: str) -> bool:
    text = _normalized_path(value)
    lowered = text.casefold()
    name = Path(text).name.casefold()
    protected_names = {
        Path(item).name.casefold()
        for item in PROTECTED_PATHS
    }
    if name in protected_names:
        return True
    if lowered in PROTECTED_PATHS:
        return True
    if any(lowered.startswith(prefix) for prefix in PROTECTED_PREFIXES):
        return True
    if re.match(r"^[a-z]:/$", lowered):
        return True
    path = Path(text)
    if path.is_absolute():
        try:
            path.resolve().relative_to(PROJECT_ROOT)
        except (OSError, ValueError):
            return True
    return False


@dataclass(frozen=True)
class RepairObservation:
    observation_id: str
    check_id: str
    check_version: str
    scope: str
    status: str
    fact: str
    severity: str
    event_at: str
    observed_at: str
    valid_until: str
    command_or_query: str
    evidence: dict = field(default_factory=dict)
    evidence_sha256: str = ""
    incident_fingerprint: str = ""

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["schema_version"] = SCHEMA_VERSION
        return payload


@dataclass(frozen=True)
class RepairVerification:
    bundle_sha256: str
    verdict: str
    checks: tuple
    failures: tuple = ()
    counterexamples: tuple = ()
    verified_at: str = ""

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["checks"] = list(self.checks)
        payload["failures"] = list(self.failures)
        payload["counterexamples"] = list(self.counterexamples)
        payload["schema_version"] = SCHEMA_VERSION
        return payload


@dataclass(frozen=True)
class RepairExecutionJob:
    job_id: str
    action_id: str
    repair_bundle_id: str
    resource_domain: str
    status: str = "queued"
    result: dict = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["schema_version"] = SCHEMA_VERSION
        return payload


def new_incident(
    *,
    symptom: str,
    scope: str = "service:agent_backend",
    fingerprint: str = "",
    severity: str = "warning",
    now: str = "",
) -> dict:
    stamp = now or _now_text()
    normalized_fingerprint = (
        fingerprint
        or hashlib.sha256(
            _canonical({
                "symptom": symptom,
                "scope": scope,
            }).encode("utf-8")
        ).hexdigest()
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "incident_id": "incident_" + uuid.uuid4().hex,
        "fingerprint": normalized_fingerprint,
        "symptom": _clean(symptom),
        "scope": _clean(scope),
        "severity": _clean(severity) or "warning",
        "status": "pending",
        "evidence": [],
        "current_owner": "repair_agent",
        "next_action": "diagnose",
        "external_action_state": "none",
        "rollbackability": "supported",
        "created_at": stamp,
        "updated_at": stamp,
        "resolved_at": "",
    }


def transition_incident(
    incident: dict,
    target: str,
    *,
    now: str = "",
) -> dict:
    current = _clean(incident.get("status"))
    if target not in ALLOWED_TRANSITIONS.get(current, set()):
        raise ValueError("invalid_repair_transition")
    stamp = now or _now_text()
    return {
        **incident,
        "status": target,
        "updated_at": stamp,
        "resolved_at": stamp if target == "resolved" else incident.get(
            "resolved_at",
            "",
        ),
    }


def validate_bundle(bundle: dict) -> bool:
    if not isinstance(bundle, dict):
        raise ValueError("bundle_must_be_object")
    required = {
        "schema_version",
        "repair_bundle_id",
        "incident_id",
        "risk_class",
        "affected_resources",
        "root_cause",
        "reproduction",
        "change_set",
        "execution_steps",
        "verification_plan",
        "rollback_plan",
        "preconditions",
        "abort_conditions",
        "approval_requirements",
        "created_at",
        "expires_at",
    }
    missing = sorted(required - set(bundle))
    if missing:
        raise ValueError("bundle_missing_field:" + ",".join(missing))
    if bundle["risk_class"] not in RISK_CLASSES:
        raise ValueError("invalid_risk_class")
    approval = bundle.get("approval_requirements")
    if not isinstance(approval, dict) or approval.get(
        "exact_action_id"
    ) is not True:
        raise ValueError("exact_action_confirmation_required")
    change_set = bundle.get("change_set")
    if not isinstance(change_set, dict):
        raise ValueError("invalid_change_set")
    resources = bundle.get("affected_resources")
    if not isinstance(resources, list) or not resources:
        raise ValueError("affected_resources_required")
    for change in change_set.get("file_changes") or []:
        if not isinstance(change, dict):
            raise ValueError("invalid_file_change")
        if _is_protected_path(change.get("path")):
            raise ValueError("red_resource_forbidden")
    for step in bundle.get("execution_steps") or []:
        if not isinstance(step, dict):
            raise ValueError("invalid_execution_step")
        action = _clean(step.get("action"))
        if action in RED_ACTIONS:
            raise ValueError("red_action_forbidden")
        if "command" in step:
            raise ValueError("command_arguments_required")
        if not isinstance(step.get("arguments", []), list):
            raise ValueError("command_arguments_required")
        for path in step.get("declared_writes") or []:
            if _is_protected_path(path):
                raise ValueError("red_resource_forbidden")
    for step in bundle.get("rollback_plan") or []:
        if isinstance(step, dict) and _clean(step.get("action")) in RED_ACTIONS:
            raise ValueError("red_action_forbidden")
    return True


def freeze_bundle(bundle: dict, action_prefix: str = "repair") -> dict:
    validate_bundle(bundle)
    prefix = str(action_prefix or "repair").strip()
    if prefix not in {"repair", "release"}:
        raise ValueError("action_prefix_invalid")
    payload = deepcopy(bundle)
    payload.pop("bundle_sha256", None)
    payload.pop("action_id", None)
    digest = hashlib.sha256(
        _canonical(payload).encode("utf-8")
    ).hexdigest()
    payload["bundle_sha256"] = digest
    payload["action_id"] = prefix + "_" + digest[:32]
    return payload


def validate_frozen_bundle(bundle: dict) -> bool:
    validate_bundle(bundle)
    expected_hash = _clean(bundle.get("bundle_sha256"))
    expected_action = _clean(bundle.get("action_id"))
    payload = deepcopy(bundle)
    payload.pop("bundle_sha256", None)
    payload.pop("action_id", None)
    actual_hash = hashlib.sha256(
        _canonical(payload).encode("utf-8")
    ).hexdigest()
    if expected_hash != actual_hash:
        raise ValueError("bundle_hash_mismatch")
    valid_actions = {
        "repair_" + actual_hash[:32],
        "release_" + actual_hash[:32],
    }
    if expected_action not in valid_actions:
        raise ValueError("bundle_action_id_mismatch")
    if (
        str(bundle.get("bundle_kind") or "") == "release"
        and not expected_action.startswith("release_")
    ):
        raise ValueError("bundle_action_kind_mismatch")
    if (
        str(bundle.get("bundle_kind") or "") != "release"
        and expected_action.startswith("release_")
    ):
        raise ValueError("bundle_action_kind_mismatch")
    return True


__all__ = [
    "SCHEMA_VERSION",
    "PROJECT_ROOT",
    "RISK_CLASSES",
    "REPAIR_STATES",
    "ALLOWED_TRANSITIONS",
    "RepairObservation",
    "RepairVerification",
    "RepairExecutionJob",
    "new_incident",
    "transition_incident",
    "validate_bundle",
    "freeze_bundle",
    "validate_frozen_bundle",
]
