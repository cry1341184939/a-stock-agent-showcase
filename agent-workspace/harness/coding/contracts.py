from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath


MISSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
CODING_PHASES = (
    "repo_scan",
    "test_discovery",
    "environment_prepare",
    "baseline_red",
    "patch",
    "targeted_tests",
    "full_tests",
    "independent_review",
    "gui_verify",
    "candidate_bundle",
    "replay",
    "waiting_user_approval",
)
GUI_ACTION_TYPES = frozenset({
    "click_element",
    "set_value",
    "click_coordinate",
    "type_text",
    "press_key",
    "scroll",
    "drag",
    "secondary_action",
})
GUI_FORBIDDEN_ACTIONS = frozenset({
    "run_terminal",
    "open_run_dialog",
    "press_windows_key",
    "automate_password_manager",
    "automate_authentication",
    "change_security_settings",
})


def validate_relative_paths(values):
    result = []
    for value in values or ():
        text = str(value or "").strip().replace("\\", "/")
        if not text:
            continue
        if text.startswith("/") or re.match(r"^[A-Za-z]:/", text):
            raise ValueError("path_absolute")
        pure = PurePosixPath(text)
        if any(part == ".." for part in pure.parts):
            raise ValueError("path_escape")
        normalized = str(pure)
        if normalized not in result:
            result.append(normalized)
    return tuple(result)


@dataclass(frozen=True)
class CodingMission:
    mission_id: str
    repo_path: str
    base_ref: str
    goal: str
    allowed_paths: tuple[str, ...] = field(default_factory=tuple)
    max_review_rounds: int = 2
    gui_required: bool = False
    created_at: str = ""

    def __post_init__(self):
        mission_id = str(self.mission_id or "").strip()
        if not MISSION_ID_RE.fullmatch(mission_id):
            raise ValueError("mission_id_invalid")
        repo_value = str(self.repo_path or "").strip()
        if not repo_value:
            raise ValueError("mission_repo_required")
        repo = Path(repo_value).expanduser().resolve()
        if not repo.is_dir():
            raise ValueError("mission_repo_required")
        base_ref = str(self.base_ref or "").strip()
        if not base_ref:
            raise ValueError("mission_base_ref_required")
        goal = str(self.goal or "").strip()
        if not goal:
            raise ValueError("mission_goal_required")
        allowed_paths = validate_relative_paths(self.allowed_paths)
        rounds = max(0, min(int(self.max_review_rounds or 0), 2))
        object.__setattr__(self, "mission_id", mission_id)
        object.__setattr__(self, "repo_path", str(repo))
        object.__setattr__(self, "base_ref", base_ref)
        object.__setattr__(self, "goal", goal)
        object.__setattr__(self, "allowed_paths", allowed_paths)
        object.__setattr__(self, "max_review_rounds", rounds)

    def to_dict(self):
        return {
            "mission_id": self.mission_id,
            "repo_path": self.repo_path,
            "base_ref": self.base_ref,
            "goal": self.goal,
            "allowed_paths": list(self.allowed_paths),
            "max_review_rounds": self.max_review_rounds,
            "gui_required": bool(self.gui_required),
            "created_at": self.created_at,
        }


__all__ = [
    "CODING_PHASES",
    "CodingMission",
    "GUI_ACTION_TYPES",
    "GUI_FORBIDDEN_ACTIONS",
    "MISSION_ID_RE",
    "validate_relative_paths",
]
