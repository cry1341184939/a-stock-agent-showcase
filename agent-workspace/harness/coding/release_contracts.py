from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

from harness.repair.services import REGISTERED_SERVICE_IDS
from modules.ai_model_config import (
    DEFAULT_CODING_AI_MODEL,
    DEFAULT_CODING_REASONING_EFFORT,
    DEFAULT_REASONING_EFFORT,
    normalize_ai_model,
    normalize_reasoning_effort,
)


MISSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
COMMAND_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
SCOPE_PROFILES = frozenset({"agent_app", "strategy", "config", "full"})
DEFAULT_CODING_MODEL = DEFAULT_CODING_AI_MODEL
ALLOWED_SERVICE_TARGETS = REGISTERED_SERVICE_IDS
PROTECTED_NAMES = frozenset({
    ".env",
    "credentials.json",
    "data_store.db",
    "governance.db",
    "message_agent.db",
    "repair_agent.db",
    "secrets.json",
    "temporary-governance.db",
    "trade_ledger.db",
    "wechat_channel.db",
})
PROTECTED_PREFIXES = (
    ".codex/",
    "agent-workspace/.protocol-runtime/",
    "agent-workspace/node_modules/",
    "backups/",
    "cache/",
    "logs/",
    "repair_runs/",
    "research/cache/",
    "research/inbox/",
    "research/media/",
)
PROTECTED_SUFFIXES = (
    ".db",
    ".db-shm",
    ".db-wal",
    ".key",
    ".pem",
    ".pfx",
    ".p12",
)

MISSION_STATES = frozenset({
    "requested",
    "snapshotting",
    "sandboxing",
    "planning",
    "coding",
    "testing",
    "reviewing",
    "bundle_frozen",
    "awaiting_user",
    "approved",
    "deploying",
    "verifying",
    "completed",
    "cancelled",
    "expired",
    "failed",
    "rolling_back",
    "rolled_back",
    "reconcile_required",
})
MISSION_TRANSITIONS = {
    "requested": {"snapshotting", "failed", "cancelled"},
    "snapshotting": {"sandboxing", "failed", "cancelled"},
    "sandboxing": {"coding", "failed", "cancelled"},
    "planning": {"coding", "failed", "cancelled"},
    "coding": {"testing", "failed", "cancelled"},
    "testing": {"coding", "reviewing", "failed", "cancelled"},
    "reviewing": {"coding", "bundle_frozen", "failed", "cancelled"},
    "bundle_frozen": {"awaiting_user", "failed", "cancelled"},
    "awaiting_user": {"approved", "expired", "cancelled"},
    "approved": {"deploying", "failed", "cancelled"},
    "deploying": {
        "verifying",
        "rolling_back",
        "reconcile_required",
        "failed",
    },
    "verifying": {
        "completed",
        "rolling_back",
        "reconcile_required",
    },
    "rolling_back": {"rolled_back", "reconcile_required"},
    "rolled_back": {"completed", "reconcile_required"},
    "reconcile_required": {"completed", "rolled_back", "failed"},
    "completed": set(),
    "cancelled": set(),
    "expired": set(),
    "failed": set(),
}


def normalize_agent_turns(value):
    # 唯一归一化入口，幂等；Spec、Service、Bundle和Runtime共同调用。
    try:
        raw = 24 if value in (None, "") else int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "coding_max_agent_turns_invalid"
        ) from exc
    if raw < 2:
        raise ValueError("coding_max_agent_turns_invalid")
    return min(raw, 48)


class MissionTransitionError(ValueError):
    pass


def _normalized_path(value):
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        raise ValueError("release_path_required")
    if text.startswith("/") or re.match(r"^[A-Za-z]:/", text):
        raise ValueError("release_path_absolute")
    pure = PurePosixPath(text)
    if any(part in {"", ".", ".."} for part in pure.parts):
        raise ValueError("release_path_escape")
    return str(pure)


def validate_relative_release_path(value):
    text = _normalized_path(value)
    lowered = text.casefold()
    name = PurePosixPath(lowered).name
    if name in PROTECTED_NAMES:
        raise ValueError("release_path_protected")
    if any(lowered.startswith(prefix) for prefix in PROTECTED_PREFIXES):
        raise ValueError("release_path_protected")
    if any(lowered.endswith(suffix) for suffix in PROTECTED_SUFFIXES):
        raise ValueError("release_path_protected")
    if "research/" in lowered and lowered.endswith("knowledge.db"):
        raise ValueError("release_path_protected")
    return text


def _normalized_argv(value):
    argv = tuple(str(item) for item in (value or ()))
    if not argv:
        raise ValueError("release_test_argv_required")
    if any("\x00" in item for item in argv):
        raise ValueError("release_test_argv_invalid")
    return argv


@dataclass(frozen=True)
class CodingMissionSpec:
    mission_id: str
    goal: str
    scope_profile: str
    allowed_paths: tuple
    test_commands: tuple = field(default_factory=tuple)
    service_targets: tuple = field(default_factory=tuple)
    coding_model: str = DEFAULT_CODING_MODEL
    coding_reasoning_effort: str = DEFAULT_CODING_REASONING_EFFORT
    max_agent_turns: int = 24
    failure_evidence: str = ""
    target_hints: tuple = ()
    verification_notes: str = ""
    created_at: str = ""

    def __post_init__(self):
        mission_id = str(self.mission_id or "").strip()
        if not MISSION_ID_RE.fullmatch(mission_id):
            raise ValueError("release_mission_id_invalid")
        goal = str(self.goal or "").strip()
        if not goal:
            raise ValueError("release_mission_goal_required")
        scope = str(self.scope_profile or "").strip().lower()
        if scope not in SCOPE_PROFILES:
            raise ValueError("release_scope_invalid")
        allowed_paths = tuple(
            validate_relative_release_path(item)
            for item in self.allowed_paths or ()
        )
        if not allowed_paths:
            raise ValueError("release_allowed_paths_required")
        commands = []
        for item in self.test_commands or ():
            command = dict(item or {})
            command_id = str(command.get("command_id") or "").strip()
            if not COMMAND_ID_RE.fullmatch(command_id):
                raise ValueError("release_test_command_id_invalid")
            cwd = str(command.get("cwd") or ".").strip()
            if cwd != ".":
                cwd = validate_relative_release_path(cwd)
            commands.append({
                "command_id": command_id,
                "argv": list(_normalized_argv(command.get("argv"))),
                "cwd": cwd,
                "timeout_seconds": max(
                    1,
                    min(int(command.get("timeout_seconds") or 900), 1800),
                ),
                "expected_exit_codes": [
                    int(code)
                    for code in (
                        command.get("expected_exit_codes")
                        or [0]
                    )
                ],
            })
        targets = tuple(
            str(item).strip()
            for item in self.service_targets or ()
            if str(item).strip()
        )
        invalid_targets = set(targets) - ALLOWED_SERVICE_TARGETS
        if invalid_targets:
            raise ValueError(
                "release_service_target_invalid:"
                + ",".join(sorted(invalid_targets))
            )
        coding_model = normalize_ai_model(
            self.coding_model or DEFAULT_CODING_MODEL
        )
        coding_reasoning_effort = normalize_reasoning_effort(
            self.coding_reasoning_effort,
            fallback=DEFAULT_CODING_REASONING_EFFORT,
        )
        failure_evidence = str(
            self.failure_evidence or ""
        ).strip()[:12000]
        raw_target_hints = self.target_hints or ()
        if isinstance(raw_target_hints, str):
            raw_target_hints = [raw_target_hints]
        target_hints = tuple(
            str(item).strip()[:200]
            for item in raw_target_hints
            if str(item or "").strip()
        )[:12]
        object.__setattr__(self, "mission_id", mission_id)
        object.__setattr__(self, "goal", goal)
        object.__setattr__(self, "scope_profile", scope)
        object.__setattr__(self, "allowed_paths", allowed_paths)
        object.__setattr__(self, "test_commands", tuple(commands))
        object.__setattr__(self, "service_targets", targets)
        object.__setattr__(self, "coding_model", coding_model)
        object.__setattr__(
            self,
            "coding_reasoning_effort",
            coding_reasoning_effort,
        )
        object.__setattr__(
            self,
            "max_agent_turns",
            normalize_agent_turns(self.max_agent_turns),
        )
        object.__setattr__(self, "failure_evidence", failure_evidence)
        object.__setattr__(self, "target_hints", target_hints)
        object.__setattr__(
            self,
            "verification_notes",
            str(self.verification_notes or "").strip()[:6000],
        )
        object.__setattr__(
            self,
            "created_at",
            str(self.created_at or datetime.now().astimezone().isoformat(
                timespec="seconds"
            )),
        )

    def to_dict(self):
        return {
            "mission_id": self.mission_id,
            "goal": self.goal,
            "scope_profile": self.scope_profile,
            "allowed_paths": list(self.allowed_paths),
            "test_commands": [dict(item) for item in self.test_commands],
            "service_targets": list(self.service_targets),
            "coding_model": self.coding_model,
            "coding_reasoning_effort": (
                self.coding_reasoning_effort
            ),
            "max_agent_turns": self.max_agent_turns,
            "failure_evidence": self.failure_evidence,
            "target_hints": list(self.target_hints),
            "verification_notes": self.verification_notes,
            "created_at": self.created_at,
        }


def transition_mission(current, target):
    current = str(current or "")
    target = str(target or "")
    if current not in MISSION_STATES:
        raise MissionTransitionError("invalid_current_state")
    if target not in MISSION_STATES:
        raise MissionTransitionError("invalid_target_state")
    if target not in MISSION_TRANSITIONS.get(current, set()):
        raise MissionTransitionError(
            "invalid_transition:{}->{}".format(current, target)
        )
    return target


def ensure_project_relative(path, project_root):
    normalized = validate_relative_release_path(path)
    root = Path(project_root).resolve()
    target = (root / normalized).resolve()
    if target != root and root not in target.parents:
        raise ValueError("release_path_escape")
    return target


__all__ = [
    "ALLOWED_SERVICE_TARGETS",
    "CodingMissionSpec",
    "COMMAND_ID_RE",
    "DEFAULT_CODING_MODEL",
    "MISSION_ID_RE",
    "MISSION_STATES",
    "MISSION_TRANSITIONS",
    "normalize_agent_turns",
    "MissionTransitionError",
    "SCOPE_PROFILES",
    "ensure_project_relative",
    "transition_mission",
    "validate_relative_release_path",
]
