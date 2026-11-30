from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from harness.repair.contracts import freeze_bundle

from .release_contracts import (
    ensure_project_relative,
    normalize_agent_turns,
    validate_relative_release_path,
)


def _now():
    return datetime.now().astimezone()


def _sha_bytes(value):
    return hashlib.sha256(value).hexdigest()


def _sha_file(path):
    return _sha_bytes(path.read_bytes()) if path.is_file() else ""


def _filesystem_path(path):
    text = os.path.abspath(os.fspath(path))
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text.lstrip("\\")
    return "\\\\?\\" + text


def _write_atomic(path, data):
    path = Path(path)
    os.makedirs(
        _filesystem_path(path.parent),
        exist_ok=True,
    )
    temp = path.with_name(
        path.name + "." + uuid.uuid4().hex[:8] + ".tmp"
    )
    temp_path = _filesystem_path(temp)
    with open(temp_path, "wb") as handle:
        handle.write(data)
    os.replace(temp_path, _filesystem_path(path))


def build_release_bundle(
    *,
    mission,
    collected,
    tests,
    review,
    project_root,
    staging_root,
    expires_minutes=30,
):
    mission = dict(mission or {})
    collected = dict(collected or {})
    review = dict(review or {})
    if review.get("verdict") != "pass":
        raise ValueError("release_review_not_passed")
    if list(review.get("failures") or []):
        raise ValueError("release_review_contains_failures")
    if not list(review.get("checks") or []):
        raise ValueError("release_review_checks_required")
    if not str(review.get("summary") or "").strip():
        raise ValueError("release_review_summary_required")
    changed_files = list(collected.get("changed_files") or [])
    if not changed_files:
        raise ValueError("release_changed_files_required")
    mission_id = str(mission.get("mission_id") or "").strip()
    if not mission_id:
        raise ValueError("release_mission_id_required")
    allowed_paths = list(mission.get("allowed_paths") or [])
    project_root = Path(project_root).resolve()
    staging_root = Path(staging_root).resolve()
    bundle_dir = staging_root / mission_id
    file_changes = []
    execution_steps = []
    for index, raw in enumerate(changed_files, start=1):
        item = dict(raw or {})
        relative = validate_relative_release_path(item.get("path"))
        if not any(
            relative == allowed
            or relative.startswith(str(allowed).rstrip("/") + "/")
            for allowed in allowed_paths
        ):
            raise ValueError("release_changed_path_not_allowed:" + relative)
        change_type = str(
            item.get("change_type") or "replace"
        ).strip().lower()
        if change_type not in {"create", "replace", "delete"}:
            raise ValueError("release_change_type_invalid")
        target = ensure_project_relative(relative, project_root)
        before_sha = _sha_file(target)
        if change_type == "create" and target.exists():
            change_type = "replace"
        content_text = item.get("content_text")
        replacement_file = ""
        after_sha = ""
        if change_type in {"create", "replace"}:
            if not isinstance(content_text, str):
                raise ValueError("release_text_content_required")
            data = content_text.encode("utf-8")
            after_sha = _sha_bytes(data)
            replacement = bundle_dir / "files" / relative
            _write_atomic(replacement, data)
            replacement_file = str(replacement)
        change = {
            "path": relative,
            "change_type": change_type,
            "before_sha256": before_sha,
            "after_sha256": after_sha,
            "replacement_file": replacement_file,
            "bytes": (
                len(content_text.encode("utf-8"))
                if isinstance(content_text, str)
                else 0
            ),
        }
        file_changes.append(change)
        execution_steps.append({
            "step_id": "file_{}".format(index),
            "action": "file." + change_type,
            "arguments": [relative],
            "declared_writes": [relative],
        })
    service_targets = [
        str(item)
        for item in mission.get("service_targets") or ()
        if str(item).strip()
    ]
    for index, service_id in enumerate(service_targets, start=1):
        execution_steps.append({
            "step_id": "service_{}".format(index),
            "action": "service.restart",
            "arguments": [service_id],
            "declared_writes": [],
        })
    created = _now()
    bundle = {
        "schema_version": 1,
        "bundle_kind": "release",
        "repair_bundle_id": "bundle_" + uuid.uuid4().hex,
        "incident_id": str(
            mission.get("incident_id") or mission_id
        ),
        "risk_class": "yellow",
        "affected_resources": [{
            "domain": "project:code",
            "paths": [item["path"] for item in file_changes],
            "services": service_targets,
        }],
        "root_cause": "planned_change",
        "reproduction": {
            "goal": str(mission.get("goal") or ""),
            "base_commit": str(collected.get("base_commit") or ""),
            "diff_hash": str(collected.get("diff_hash") or ""),
            "coding_kernel": "hermes",
            "coding_model": str(
                mission.get("coding_model") or ""
            ),
            "coding_reasoning_effort": str(
                mission.get("coding_reasoning_effort") or ""
            ),
            "max_agent_turns": normalize_agent_turns(
                mission.get("max_agent_turns")
            ),
            "execution_metrics": dict(
                mission.get("execution_metrics") or {}
            ),
            "verification_notes": str(
                mission.get("verification_notes") or ""
            ),
        },
        "change_set": {
            "file_changes": file_changes,
        },
        "execution_steps": execution_steps,
        "verification_plan": {
            "tests": list(tests or []),
            "checks": [
                "file_sha256",
                "service_health_x2",
            ],
        },
        "rollback_plan": [
            {
                "action": "service.restart",
                "arguments": [service_id],
            }
            for service_id in reversed(service_targets)
        ],
        "preconditions": {
            "base_commit": str(collected.get("base_commit") or ""),
            "diff_hash": str(collected.get("diff_hash") or ""),
            "coding_kernel": "hermes",
            "coding_model": str(
                mission.get("coding_model") or ""
            ),
            "coding_reasoning_effort": str(
                mission.get("coding_reasoning_effort") or ""
            ),
            "max_agent_turns": normalize_agent_turns(
                mission.get("max_agent_turns")
            ),
            "execution_metrics": dict(
                mission.get("execution_metrics") or {}
            ),
            "verification_notes": str(
                mission.get("verification_notes") or ""
            ),
            "changed_files": [
                {
                    "path": item["path"],
                    "before_sha256": item["before_sha256"],
                }
                for item in file_changes
            ],
        },
        "abort_conditions": [
            "production_file_changed",
            "test_failed",
            "review_not_passed",
            "health_check_failed",
            "repair_control_health_failed",
            "settings_migration_failed",
            "hermes_coding_smoke_failed",
            "rollback_failed",
        ],
        "approval_requirements": {
            "exact_action_id": True,
            "user_confirmation": True,
        },
        "review": review,
        "tests": list(tests or []),
        "created_at": created.isoformat(timespec="seconds"),
        "expires_at": (
            created + timedelta(minutes=max(1, int(expires_minutes)))
        ).isoformat(timespec="seconds"),
    }
    frozen = freeze_bundle(bundle, action_prefix="release")
    _write_atomic(
        bundle_dir / "bundle.json",
        json.dumps(
            frozen,
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8"),
    )
    return frozen


__all__ = ["build_release_bundle"]
