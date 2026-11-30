from __future__ import annotations

import hashlib
import json
import shlex
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from modules import ai_reviewer
from modules.ai_model_config import (
    DEFAULT_CODING_REASONING_EFFORT,
    DEFAULT_REASONING_EFFORT,
    normalize_ai_model,
    normalize_reasoning_effort,
)

from .coding_tools import CodingToolBroker
from .hermes_release_agent import HermesCodingReleaseAgent
from .hermes_release_runtime import HermesCodingRuntime
from .release_bundle import build_release_bundle
from .release_contracts import (
    CodingMissionSpec,
    DEFAULT_CODING_MODEL,
    MISSION_STATES,
    normalize_agent_turns,
    validate_relative_release_path,
)


AUTO_TEST_EXCLUDED_PREFIXES = (
    "docs/",
    "README",
)
MAX_RELEASE_DIFF_CHARS = 120000
MAX_REVIEW_CONTEXT_CHARS = 80000
# max_agent_turns 限制单个 Hermes 执行内的工具步数；独立Review最多
# 允许三次“修改后重测再审查”循环，两者是不同预算。
MAX_REVIEW_ROUNDS = 3


def _clip_review_text(value, limit):
    text = str(value or "")
    if len(text) <= limit:
        return text, False
    return text[:limit] + "\n...[证据已按确定规则截断]", True


def _compact_test_reports(tests):
    output = []
    clipped = False
    for item in tests or []:
        item = dict(item or {})
        stdout, stdout_clipped = _clip_review_text(
            item.get("stdout"),
            3000,
        )
        stderr, stderr_clipped = _clip_review_text(
            item.get("stderr"),
            3000,
        )
        error, error_clipped = _clip_review_text(
            item.get("error"),
            1200,
        )
        clipped = clipped or any((
            stdout_clipped,
            stderr_clipped,
            error_clipped,
        ))
        output.append({
            "command_id": str(item.get("command_id") or ""),
            "argv": list(item.get("argv") or []),
            "cwd": str(item.get("cwd") or "."),
            "status": str(item.get("status") or ""),
            "returncode": item.get("returncode"),
            "stdout": stdout,
            "stderr": stderr,
            "error": error,
        })
    return output, clipped


def _build_review_context(
    *,
    mission,
    diff,
    changed_paths,
    tests,
    red_evidence,
    snapshot_hash,
):
    mission = dict(mission or {})
    goal, goal_clipped = _clip_review_text(
        mission.get("goal"),
        12000,
    )
    failure_evidence, failure_clipped = _clip_review_text(
        mission.get("failure_evidence"),
        6000,
    )
    verification_notes, notes_clipped = _clip_review_text(
        mission.get("verification_notes"),
        3000,
    )
    compact_tests, tests_clipped = _compact_test_reports(tests)
    compact_red = None
    red_clipped = False
    if isinstance(red_evidence, dict):
        red_tests, red_tests_clipped = _compact_test_reports(
            red_evidence.get("tests")
        )
        red_summary, red_summary_clipped = _clip_review_text(
            red_evidence.get("summary"),
            2000,
        )
        compact_red = {
            "captured_at": red_evidence.get("captured_at") or "",
            "round": red_evidence.get("round"),
            "phase": red_evidence.get("phase") or "pre_fix_test_failure",
            "snapshot_hash": red_evidence.get("snapshot_hash") or "",
            "diff_sha256": red_evidence.get("diff_sha256") or "",
            "changed_paths": list(
                red_evidence.get("changed_paths") or []
            ),
            "summary": red_summary,
            "tests": red_tests,
        }
        red_clipped = red_tests_clipped or red_summary_clipped
    mission_view = {
        "mission_id": mission.get("mission_id"),
        "goal": goal,
        "scope_profile": mission.get("scope_profile"),
        "allowed_paths": list(mission.get("allowed_paths") or []),
        "service_targets": list(
            mission.get("service_targets") or []
        ),
        "test_commands": list(
            mission.get("test_commands") or []
        ),
        "failure_evidence": failure_evidence,
        "target_hints": list(mission.get("target_hints") or []),
        "verification_notes": verification_notes,
        "coding_kernel": mission.get("coding_kernel") or "hermes",
        "coding_model": mission.get("coding_model") or "",
        "coding_reasoning_effort": (
            mission.get("coding_reasoning_effort") or ""
        ),
        "max_agent_turns": mission.get("max_agent_turns"),
    }
    context = {
        "mission": mission_view,
        "diff": str(diff or ""),
        "changed_paths": list(changed_paths or []),
        "tests": compact_tests,
        "red_evidence": compact_red,
        "snapshot_hash": str(snapshot_hash or ""),
        "review_model": str(mission.get("review_model") or ""),
        "review_reasoning_effort": str(
            mission.get("review_reasoning_effort") or ""
        ),
    }
    original_payload = {
        "mission": mission,
        "diff": str(diff or ""),
        "changed_paths": list(changed_paths or []),
        "tests": list(tests or []),
        "red_evidence": red_evidence,
    }
    final_text = json.dumps(
        context,
        ensure_ascii=False,
        sort_keys=True,
    )
    original_text = json.dumps(
        original_payload,
        ensure_ascii=False,
        sort_keys=True,
    )
    context["context_compression"] = {
        "original_chars": len(original_text),
        "final_chars": len(final_text),
        "budget_chars": MAX_REVIEW_CONTEXT_CHARS,
        "truncated": bool(
            goal_clipped
            or failure_clipped
            or notes_clipped
            or tests_clipped
            or red_clipped
        ),
    }
    final_text = json.dumps(
        context,
        ensure_ascii=False,
        sort_keys=True,
    )
    context["context_compression"]["final_chars"] = len(final_text)
    if len(final_text) > MAX_REVIEW_CONTEXT_CHARS:
        raise ValueError("review_context_too_large")
    return context


class CodingReleaseService:
    def __init__(
        self,
        *,
        store,
        sandbox,
        snapshot_builder,
        executor,
        project_root,
        data_dir,
        hermes_agent=None,
        hermes_runtime=None,
        hermes_provider=None,
        reviewer=None,
        enabled=False,
        enabled_source="disabled",
    ):
        self.store = store
        self.sandbox = sandbox
        self.snapshot_builder = snapshot_builder
        self.executor = executor
        self.project_root = Path(project_root).resolve()
        self.data_dir = Path(data_dir).resolve()
        self.bundle_root = (
            self.data_dir / "coding_release" / "bundles"
        ).resolve()
        self.bundle_root.mkdir(parents=True, exist_ok=True)
        self.tool_broker = CodingToolBroker()
        self.hermes_provider = (
            hermes_provider
            or ai_reviewer.runtime_coding_hermes_provider
        )
        runtime = hermes_runtime or HermesCodingRuntime()
        self.hermes_agent = hermes_agent or HermesCodingReleaseAgent(
            broker=self.tool_broker,
            runner=lambda mission, session: runtime.run_mission(
                mission,
                session,
                self.hermes_provider(),
            ),
        )
        self.reviewer = (
            reviewer
            or ai_reviewer.review_coding_release_change
        )
        self.enabled = bool(enabled)
        self.enabled_source = str(enabled_source or "disabled")
        self._threads = {}
        self._cancel_events = {}
        self._lock = threading.RLock()
        self._worker_slot = threading.BoundedSemaphore(1)
        self._confirming_missions = set()

    def status(self):
        sandbox = (
            self.sandbox.health()
            if self.enabled
            else {
                "ok": False,
                "status": "disabled",
            }
        )
        return {
            "ok": True,
            "enabled": bool(self.enabled),
            "enabledSource": self.enabled_source,
            "kernel": "hermes",
            "sandbox": dict(sandbox or {}),
            "recentMissions": [
                self._reconcile_mission_state(item)
                for item in self.store.list_missions(limit=10)
            ],
            "store": self.store.release_health(),
            "policy": {
                "productionWrite": "approval_required",
                "arbitraryProductionShell": "forbidden",
                "arbitrarySql": "forbidden",
                "credentialAccess": "forbidden",
            },
        }

    def health(self):
        payload = self.status()
        payload["service"] = "coding-release-control"
        payload["ok"] = bool(
            self.enabled
            and (payload.get("sandbox") or {}).get("ok")
            and (payload.get("store") or {}).get("ok")
        )
        return payload

    def create_mission(self, payload):
        payload = dict(payload or {})
        mission_id = str(
            payload.get("mission_id")
            or "mission_" + uuid.uuid4().hex
        ).strip()
        goal = str(payload.get("goal") or "").strip()
        if not goal:
            raise ValueError("release_mission_goal_required")
        scope_profile = str(
            payload.get("scope_profile") or "full"
        ).strip().lower()
        allowed_paths = [
            validate_relative_release_path(item)
            for item in payload.get("allowed_paths") or ()
        ]
        test_commands = []
        for item in payload.get("test_commands") or ():
            command = dict(item or {})
            command_id = str(command.get("command_id") or "").strip()
            argv = [
                str(value)
                for value in command.get("argv") or ()
            ]
            if not command_id or not argv:
                raise ValueError("release_test_command_invalid")
            test_commands.append({
                "command_id": command_id,
                "argv": argv,
                "cwd": str(command.get("cwd") or "."),
                "timeout_seconds": max(
                    1,
                    min(
                        int(command.get("timeout_seconds") or 900),
                        1800,
                    ),
                ),
                "expected_exit_codes": [
                    int(value)
                    for value in (
                        command.get("expected_exit_codes") or [0]
                    )
                ],
            })
        service_targets = [
            str(item)
            for item in payload.get("service_targets") or ()
            if str(item).strip()
        ]
        coding_model = normalize_ai_model(
            str(
                payload.get("coding_model")
                or ai_reviewer.runtime_coding_model()
                or DEFAULT_CODING_MODEL
            ).strip()
        )
        coding_reasoning_effort = normalize_reasoning_effort(
            str(
                payload.get("coding_reasoning_effort")
                or ai_reviewer.runtime_coding_reasoning_effort()
                or DEFAULT_CODING_REASONING_EFFORT
            ).strip(),
            fallback=DEFAULT_CODING_REASONING_EFFORT,
        )
        review_model = str(payload.get("review_model") or "").strip()
        if review_model:
            review_model = normalize_ai_model(review_model)
        review_reasoning_effort = str(
            payload.get("review_reasoning_effort") or ""
        ).strip()
        if review_reasoning_effort:
            review_reasoning_effort = normalize_reasoning_effort(
                review_reasoning_effort,
                fallback=DEFAULT_REASONING_EFFORT,
            )
        max_agent_turns = normalize_agent_turns(
            payload.get("max_agent_turns")
        )
        seed_patch = str(payload.get("seed_patch") or "")
        if not seed_patch.strip():
            seed_patch = ""
        if len(seed_patch) > MAX_RELEASE_DIFF_CHARS:
            raise ValueError("release_seed_patch_too_large")
        raw_target_hints = payload.get("target_hints") or ()
        if isinstance(raw_target_hints, str):
            raw_target_hints = [raw_target_hints]
        spec = CodingMissionSpec(
            mission_id=mission_id,
            goal=goal,
            scope_profile=scope_profile,
            allowed_paths=allowed_paths or ("config.yaml",),
            test_commands=test_commands,
            service_targets=service_targets,
            coding_model=coding_model,
            coding_reasoning_effort=coding_reasoning_effort,
            failure_evidence=str(
                payload.get("failure_evidence") or ""
            ),
            target_hints=tuple(raw_target_hints),
            verification_notes=str(
                payload.get("verification_notes") or ""
            ),
            max_agent_turns=max_agent_turns,
        )
        summary = spec.to_dict()
        summary["allowed_paths_source"] = (
            "explicit" if allowed_paths else "snapshot"
        )
        summary["coding_kernel"] = "hermes"
        if review_model:
            summary["review_model"] = review_model
        if review_reasoning_effort:
            summary["review_reasoning_effort"] = (
                review_reasoning_effort
            )
        if seed_patch:
            summary["seed_patch"] = seed_patch
            summary["seed_patch_sha256"] = hashlib.sha256(
                seed_patch.encode("utf-8")
            ).hexdigest()
        incident = self.store.upsert_incident(
            fingerprint="coding-release:" + mission_id,
            symptom="planned_code_release",
            scope="project:code",
            severity="warning",
        )
        record = self.store.create_mission({
            **summary,
            "state": "requested",
            "incident_id": incident["incident_id"],
            "created_at": incident["created_at"],
        })
        return record

    def get_mission(self, mission_id):
        mission = self.store.get_mission(mission_id)
        incident = None
        try:
            incident = self.store.get_incident(
                mission.get("incident_id")
            )
        except KeyError:
            pass
        return {
            **mission,
            "incident": incident,
        }

    def list_missions(self, limit=30):
        return [
            self._reconcile_mission_state(item)
            for item in self.store.list_missions(limit=limit)
        ]

    def _reconcile_mission_state(self, mission):
        mission = dict(mission or {})
        mission_id = str(mission.get("mission_id") or "")
        current_state = str(mission.get("state") or "")
        if current_state not in {
            "awaiting_user",
            "approved",
            "deploying",
            "verifying",
            "rolling_back",
        } or not mission_id:
            return mission
        with self._lock:
            if mission_id in self._confirming_missions:
                return mission
        incident_id = str(mission.get("incident_id") or "")
        if not incident_id:
            return mission
        try:
            incident = self.store.get_incident(incident_id)
            bundle = self.store.latest_bundle_for_incident(incident_id)
        except KeyError:
            return mission
        approvals = []
        if bundle:
            approvals = [
                item for item in self.store.list("approvals")
                if item.get("plan_hash") == bundle.get("bundle_sha256")
            ]
        incident_status = str(incident.get("status") or "")
        approval_states = {
            str(item.get("status") or "") for item in approvals
        }
        if incident_status == "waiting_confirmation":
            if current_state != "awaiting_user":
                target = "reconcile_required"
            elif approval_states & {"used", "confirmed"}:
                target = "reconcile_required"
            else:
                return mission
        else:
            target = {
                "executing": "deploying",
                "post_verifying": "verifying",
                "resolved": "completed",
                "rolled_back": "rolled_back",
                "reconcile_required": "reconcile_required",
                "failed": "failed",
                "cancelled": "cancelled",
                "expired": "expired",
                "rejected": "failed",
                "unstable": "failed",
            }.get(incident_status)
        if not target:
            return mission
        paths = {
            "deploying": ["approved", "deploying"],
            "verifying": ["approved", "deploying", "verifying"],
            "completed": [
                "approved",
                "deploying",
                "verifying",
                "completed",
            ],
            "rolled_back": [
                "approved",
                "deploying",
                "rolling_back",
                "rolled_back",
            ],
            "reconcile_required": [
                "approved",
                "deploying",
                "reconcile_required",
            ],
            "failed": ["approved", "deploying", "failed"],
            "cancelled": ["cancelled"],
            "expired": ["expired"],
        }
        path = paths.get(target, [])
        if current_state in path:
            path = path[path.index(current_state) + 1:]
        for state in path:
            current = self.store.get_mission(mission_id)
            if current["state"] == state:
                continue
            # max_review_rounds/max_rounds只兼容旧持久化任务；
            # 新建Mission不写这两个字段，统一使用MAX_REVIEW_ROUNDS。
            try:
                self.store.transition_mission(
                    mission_id,
                    state,
                    actor="system",
                    reason=(
                        "mission_state_reconciled_from_"
                        + incident_status
                    ),
                )
            except Exception:
                break
        return self.store.get_mission(mission_id)

    def get_release(self, action_id):
        bundle = self.store.get_bundle_by_action(action_id)
        mission = self._reconcile_mission_state(
            self.store.get_mission_by_incident(
                bundle.get("incident_id")
            )
        )
        approvals = [
            item for item in self.store.list("approvals")
            if item.get("plan_hash") == bundle.get("bundle_sha256")
        ]
        return {
            "ok": True,
            "bundle": bundle,
            "mission": mission,
            "approvals": approvals,
            "events": self.store.mission_events(
                mission["mission_id"]
            ),
        }

    def get_release_file(self, action_id, relative_path):
        bundle = self.store.get_bundle_by_action(action_id)
        relative_path = validate_relative_release_path(relative_path)
        for change in (
            (bundle.get("change_set") or {}).get("file_changes")
            or []
        ):
            if str(change.get("path") or "") != relative_path:
                continue
            replacement = Path(
                str(change.get("replacement_file") or "")
            ).resolve()
            if self.bundle_root not in replacement.parents:
                raise ValueError("release_file_path_escape")
            if not replacement.is_file():
                return {
                    "ok": True,
                    "path": relative_path,
                    "change_type": change.get("change_type"),
                    "content": "",
                    "deleted": True,
                }
            if replacement.stat().st_size > 2 * 1024 * 1024:
                raise ValueError("release_file_too_large")
            return {
                "ok": True,
                "path": relative_path,
                "change_type": change.get("change_type"),
                "content": replacement.read_text(encoding="utf-8"),
                "deleted": False,
                "after_sha256": change.get("after_sha256"),
            }
        raise KeyError("release_file_not_found")

    def get_mission_detail(self, mission_id):
        mission = self._reconcile_mission_state(
            self.get_mission(mission_id)
        )
        incident_id = str(mission.get("incident_id") or "")
        bundle = (
            self.store.latest_bundle_for_incident(incident_id)
            if incident_id else None
        )
        approvals = []
        if bundle:
            approvals = [
                item for item in self.store.list("approvals")
                if item.get("plan_hash") == bundle.get("bundle_sha256")
            ]
        return {
            "ok": True,
            "mission": mission,
            "events": self.store.mission_events(mission_id),
            "artifacts": self.store.list_artifacts(mission_id),
            "bundle": bundle,
            "approvals": approvals,
            "approval": approvals[-1] if approvals else None,
        }

    def start_mission(self, mission_id, wait=False):
        mission = self.store.get_mission(mission_id)
        if mission["state"] != "requested":
            return {
                "ok": False,
                "error": "mission_not_requested",
                "mission": mission,
            }
        if not self.enabled:
            mission = self.store.transition_mission(
                mission_id,
                "failed",
                actor="system",
                reason="coding_release_disabled",
            )
            return {
                "ok": False,
                "error": "coding_release_disabled",
                "mission": mission,
            }
        readiness = self.sandbox.health()
        if not readiness.get("ok"):
            self.store.transition_mission(
                mission_id,
                "failed",
                actor="system",
                reason="coding_sandbox_unavailable",
                payload={"sandbox": readiness},
            )
            return {
                "ok": False,
                "error": "coding_sandbox_unavailable",
                "sandbox": readiness,
                "mission": self.store.get_mission(mission_id),
            }
        self._cancel_events[mission_id] = threading.Event()
        mission = self.store.transition_mission(
            mission_id,
            "snapshotting",
            actor="system",
            reason="snapshot_started",
        )
        if wait:
            self._run_mission(mission_id)
            return {
                "ok": self.store.get_mission(mission_id)["state"]
                == "awaiting_user",
                "mission": self.store.get_mission(mission_id),
            }
        thread = threading.Thread(
            target=self._run_mission,
            args=(mission_id,),
            daemon=True,
            name="coding-release:" + mission_id,
        )
        self._threads[mission_id] = thread
        thread.start()
        return {
            "ok": True,
            "status": "started",
            "mission": mission,
        }

    def _cancel_requested(self, mission_id):
        event = self._cancel_events.get(mission_id)
        return bool(event and event.is_set())

    def _mark_failed(self, mission_id, error_code, detail=""):
        try:
            current = self.store.get_mission(mission_id)
        except KeyError:
            return
        if current["state"] in MISSION_STATES and current["state"] not in {
            "completed",
            "failed",
            "cancelled",
            "expired",
            "rolled_back",
            "reconcile_required",
        }:
            try:
                self.store.transition_mission(
                    mission_id,
                    "failed",
                    actor="system",
                    reason=error_code,
                    payload={"detail": str(detail)[:1000]},
                )
            except Exception:
                pass
        try:
            incident_id = current.get("incident_id")
            incident = self.store.get_incident(incident_id)
            if incident["status"] in {
                "pending",
                "acknowledged",
                "diagnosing",
            }:
                self.store.transition(incident_id, "failed")
        except Exception:
            pass

    def _preserve_candidate_patch(self, mission_id):
        """Agent失败时先保存候选Diff，避免清理Worktree后丢失证据。"""
        try:
            collected = self.sandbox.collect(mission_id)
        except Exception as exc:
            return {
                "ok": False,
                "error": type(exc).__name__,
                "detail": str(exc)[:180],
            }
        if not isinstance(collected, dict) or not collected.get("ok"):
            return {
                "ok": False,
                "error": "collect_patch_failed",
                "detail": str(collected)[:300],
            }
        changed_paths = list(
            collected.get("changed_paths") or []
        )
        diff_text = str(collected.get("diff") or "")
        if not changed_paths and not diff_text:
            return {"ok": True, "changed_paths": []}
        try:
            self.store.save_artifact(
                mission_id=mission_id,
                artifact_type="patch",
                sha256=(
                    collected.get("diff_hash")
                    or hashlib.sha256(
                        diff_text.encode("utf-8")
                    ).hexdigest()
                ),
                path="",
                payload={
                    "diff": diff_text,
                    "changed_paths": changed_paths,
                    "preserved_after_failure": True,
                },
            )
            return {
                "ok": True,
                "changed_paths": changed_paths,
                "diff_hash": collected.get("diff_hash") or "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": type(exc).__name__,
                "detail": str(exc)[:180],
            }

    def _ensure_incident_diagnosing(self, mission):
        incident_id = str(mission.get("incident_id") or "")
        current = self.store.get_incident(incident_id)
        if current["status"] == "pending":
            current = self.store.transition(
                incident_id,
                "acknowledged",
            )
        if current["status"] == "acknowledged":
            current = self.store.transition(
                incident_id,
                "diagnosing",
            )
        return current

    def _transition(self, mission_id, state, reason, payload=None):
        current = self.store.get_mission(mission_id)
        if current["state"] == state:
            return current
        return self.store.transition_mission(
            mission_id,
            state,
            actor="system",
            reason=reason,
            payload=payload,
        )

    def _default_test_commands(self, mission, changed_paths):
        commands = list(mission.get("test_commands") or [])
        if commands:
            return commands
        python_files = [
            path for path in changed_paths
            if path.endswith(".py")
        ]
        if python_files:
            commands.append({
                "command_id": "py_compile",
                "argv": [
                    "python",
                    "-m",
                    "py_compile",
                    *python_files,
                ],
                "cwd": ".",
                "timeout_seconds": 300,
                "expected_exit_codes": [0],
            })
        targeted_tests = [
            path
            for path in changed_paths
            if path.startswith("tests/")
            and path.endswith(".py")
        ]
        for index, path in enumerate(targeted_tests, start=1):
            module_name = path[:-3].replace("/", ".")
            commands.append({
                "command_id": "targeted_{}".format(index),
                "argv": [
                    "python",
                    "-m",
                    "unittest",
                    module_name,
                ],
                "cwd": ".",
                "timeout_seconds": 900,
                "expected_exit_codes": [0],
            })
        if any(
            path.startswith("agent-workspace/")
            for path in changed_paths
        ):
            commands.extend([
                {
                    "command_id": "frontend_build",
                    "argv": ["pnpm", "-C", "agent-workspace", "build"],
                    "cwd": ".",
                    "timeout_seconds": 1200,
                    "expected_exit_codes": [0],
                },
                {
                    "command_id": "frontend_lint",
                    "argv": ["pnpm", "-C", "agent-workspace", "lint"],
                    "cwd": ".",
                    "timeout_seconds": 600,
                    "expected_exit_codes": [0],
                },
            ])
        if not commands:
            commands.append({
                "command_id": "diff_check",
                "argv": ["git", "diff", "--check"],
                "cwd": ".",
                "timeout_seconds": 120,
                "expected_exit_codes": [0],
            })
        return commands

    def _run_tests(self, mission_id, mission, changed_paths):
        reports = []
        for command in self._default_test_commands(
            mission,
            changed_paths,
        ):
            shell = shlex.join(list(command["argv"]))
            if command.get("cwd") not in (None, "", "."):
                shell = "cd {} && {}".format(
                    shlex.quote(str(command["cwd"])),
                    shell,
                )
            result = self.sandbox.tool(
                mission_id,
                "terminal.run",
                {
                    "command": shell,
                    "timeout_seconds": command["timeout_seconds"],
                },
                timeout=command["timeout_seconds"],
            )
            returncode = result.get("returncode")
            expected_exit_codes = [
                int(value)
                for value in (
                    command.get("expected_exit_codes") or [0]
                )
            ]
            passed = (
                int(returncode) in expected_exit_codes
                if returncode is not None
                else False
            )
            reports.append({
                "command_id": command["command_id"],
                "argv": list(command["argv"]),
                "cwd": command.get("cwd") or ".",
                "status": "passed" if passed else "failed",
                "returncode": returncode,
                "stdout": str(result.get("stdout") or "")[-12000:],
                "stderr": str(result.get("stderr") or "")[-12000:],
                "error": str(
                    result.get("error")
                    or (
                        "coding_test_returncode_missing"
                        if returncode is None
                        else ""
                    )
                ),
            })
            if not passed:
                break
        return reports

    def _run_mission(self, mission_id):
        acquired = self._worker_slot.acquire(timeout=0.1)
        if not acquired:
            self._mark_failed(mission_id, "coding_worker_busy")
            return
        sandbox_started = False
        try:
            mission = self.store.get_mission(mission_id)
            self._ensure_incident_diagnosing(mission)
            snapshot = self.snapshot_builder.build(mission_id)
            if not snapshot.get("ok"):
                self._mark_failed(
                    mission_id,
                    "source_snapshot_failed",
                    snapshot,
                )
                return
            if self._cancel_requested(mission_id):
                self.store.transition_mission(
                    mission_id,
                    "cancelled",
                    actor="user",
                    reason="cancelled_during_snapshot",
                )
                return
            allowed_paths = list(mission.get("allowed_paths") or [])
            if not allowed_paths:
                allowed_paths = [
                    item["path"]
                    for item in snapshot.get("files") or []
                    if item.get("path")
                ]
            mission = self.store.update_mission_payload(mission_id, {
                "allowed_paths": allowed_paths,
                "snapshot_hash": snapshot["manifest_hash"],
                "snapshot_archive_sha256": snapshot["archive_sha256"],
            })
            self.store.save_artifact(
                mission_id=mission_id,
                artifact_type="source_snapshot",
                sha256=snapshot["manifest_hash"],
                path=snapshot["archive_path"],
                payload=snapshot,
            )
            archive = Path(snapshot["archive_path"])
            archive_bytes = (
                archive.read_bytes()
                if archive.is_file()
                else bytes(snapshot.get("archive_bytes") or b"")
            )
            sandbox_started = True
            bootstrap = self.sandbox.bootstrap(
                mission_id,
                archive_bytes,
                allowed_paths,
            )
            if not bootstrap.get("ok"):
                self._mark_failed(
                    mission_id,
                    "sandbox_bootstrap_failed",
                    bootstrap,
                )
                return
            self._transition(
                mission_id,
                "sandboxing",
                "sandbox_ready",
            )
            seed_patch = str(mission.get("seed_patch") or "")
            if seed_patch:
                seeded = self.sandbox.tool(
                    mission_id,
                    "repo.patch",
                    {"diff": seed_patch},
                    timeout=900,
                )
                if not seeded.get("ok"):
                    self._mark_failed(
                        mission_id,
                        "seed_patch_failed",
                        seeded,
                    )
                    return
                self.store.save_artifact(
                    mission_id=mission_id,
                    artifact_type="seed_patch",
                    sha256=hashlib.sha256(
                        seed_patch.encode("utf-8")
                    ).hexdigest(),
                    path="",
                    payload={
                        "diff": seed_patch,
                        "changed_paths": list(
                            seeded.get("changed_paths") or []
                        ),
                    },
                )
            # Hermes receives only scoped mission context and broker tools.
            prior_observations = []
            collected = {}
            review = {}
            tests = []
            red_evidence = None
            try:
                max_rounds = max(
                    1,
                    min(
                        int(
                            mission.get("max_review_rounds")
                            or mission.get("max_rounds")
                            or MAX_REVIEW_ROUNDS
                        ),
                        5,
                    ),
                )
            except (TypeError, ValueError):
                max_rounds = MAX_REVIEW_ROUNDS
            agent_test_commands = self._default_test_commands(
                mission,
                allowed_paths,
            )
            execution_metrics = {
                "rounds": 0,
                "edit_calls": 0,
                "tools_used": 0,
                "steps": 0,
                "context_chars": 0,
            }
            for round_number in range(1, max_rounds + 1):
                self._transition(
                    mission_id,
                    "coding",
                    "coding_round_{}".format(round_number),
                )
                agent_mission = {
                    **mission,
                    "allowed_paths": allowed_paths,
                    "test_commands": agent_test_commands,
                }
                agent_result = dict(self.hermes_agent.run(
                    agent_mission,
                    prior_observations=prior_observations,
                    sandbox=self.sandbox,
                ) or {})
                attempt_results = [agent_result]
                execution_metrics["rounds"] += 1
                for attempt in attempt_results:
                    round_meta = dict(attempt.get("meta") or {})
                    round_tools = list(
                        attempt.get("tools_used") or []
                    )
                    execution_metrics["edit_calls"] += sum(
                        1
                        for tool_name in round_tools
                        if tool_name == "coding_apply_edits"
                    )
                    execution_metrics["tools_used"] += len(
                        round_tools
                    )
                    execution_metrics["steps"] += int(
                        attempt.get("steps") or 0
                    )
                    execution_metrics["context_chars"] += int(
                        round_meta.get("context_chars") or 0
                    )
                mission = self.store.update_mission_payload(
                    mission_id,
                    {
                        "execution_metrics": dict(execution_metrics),
                    },
                )
                prior_observations = list(
                    agent_result.get("observations") or []
                )
                trace_payload = {
                    "round": round_number,
                    "ok": bool(agent_result.get("ok")),
                    "status": agent_result.get("status") or "",
                    "summary": agent_result.get("summary") or "",
                    "steps": agent_result.get("steps") or 0,
                    "tools_used": agent_result.get("tools_used") or [],
                    "coding_kernel": "hermes",
                    "coding_model": mission.get("coding_model"),
                    "coding_reasoning_effort": mission.get(
                        "coding_reasoning_effort"
                    ),
                    "attempts": [
                        {
                            "ok": bool(item.get("ok")),
                            "status": item.get("status") or "",
                            "error_code": item.get("error_code") or "",
                            "steps": item.get("steps") or 0,
                            "tools_used": item.get("tools_used") or [],
                            "meta": item.get("meta") or {},
                        }
                        for item in attempt_results
                    ],
                    "observations": prior_observations[-20:],
                    "meta": agent_result.get("meta") or {},
                }
                trace_text = json.dumps(
                    trace_payload,
                    ensure_ascii=False,
                    sort_keys=True,
                )
                self.store.save_artifact(
                    mission_id=mission_id,
                    artifact_type="coding_trace",
                    sha256=hashlib.sha256(
                        trace_text.encode("utf-8")
                    ).hexdigest(),
                    path="",
                    payload=trace_payload,
                )
                agent_error_code = str(
                    agent_result.get("error_code") or ""
                )
                can_validate_candidate = (
                    agent_error_code in {
                        "hermes_coding_tool_evidence_incomplete",
                        "hermes_coding_response_truncated",
                    }
                )
                if (
                    not agent_result.get("ok")
                    and not can_validate_candidate
                ):
                    preserved = self._preserve_candidate_patch(
                        mission_id
                    )
                    self._mark_failed(
                        mission_id,
                        agent_result.get("error_code")
                        or "coding_agent_failed",
                        json.dumps(
                            {
                                "summary": (
                                    agent_result.get("summary") or ""
                                ),
                                "candidate_patch": preserved,
                            },
                            ensure_ascii=False,
                        ),
                    )
                    return
                if can_validate_candidate:
                    prior_observations.append({
                        "step": round_number,
                        "tool_name": "evidence_gate",
                        "status": "failed",
                        "output": {
                            "error_code": agent_error_code,
                            "summary": (
                                agent_result.get("summary") or ""
                            ),
                        },
                    })
                collected = self.sandbox.collect(mission_id)
                if not collected.get("ok"):
                    self._mark_failed(
                        mission_id,
                        "collect_patch_failed",
                        collected,
                    )
                    return
                changed_paths = list(
                    collected.get("changed_paths") or []
                )
                if not changed_paths:
                    self._mark_failed(
                        mission_id,
                        "no_changes",
                    )
                    return
                diff_text = str(collected.get("diff") or "")
                if len(diff_text) > MAX_RELEASE_DIFF_CHARS:
                    self._mark_failed(
                        mission_id,
                        "release_diff_too_large",
                        {
                            "characters": len(diff_text),
                            "limit": MAX_RELEASE_DIFF_CHARS,
                        },
                    )
                    return
                self.store.save_artifact(
                    mission_id=mission_id,
                    artifact_type="patch",
                    sha256=collected.get("diff_hash") or "",
                    path="",
                    payload={
                        "diff": collected.get("diff") or "",
                        "changed_paths": changed_paths,
                    },
                )
                self._transition(mission_id, "testing", "tests_started")
                tests = self._run_tests(
                    mission_id,
                    mission,
                    changed_paths,
                )
                tests_text = json.dumps(
                    tests,
                    ensure_ascii=False,
                    sort_keys=True,
                )
                self.store.save_artifact(
                    mission_id=mission_id,
                    artifact_type="tests",
                    sha256=hashlib.sha256(
                        tests_text.encode("utf-8")
                    ).hexdigest(),
                    path="",
                    payload={"tests": tests},
                )
                tests_passed = bool(tests) and all(
                    item["status"] == "passed" for item in tests
                )
                if not tests_passed:
                    if red_evidence is None:
                        red_evidence = {
                            "captured_at": datetime.now().astimezone().isoformat(
                                timespec="seconds"
                            ),
                            "round": round_number,
                            "phase": "pre_fix_test_failure",
                            "snapshot_hash": snapshot["manifest_hash"],
                            "diff_sha256": collected.get("diff_hash") or "",
                            "changed_paths": changed_paths,
                            "summary": "首次确定性测试失败证据",
                            "tests": tests,
                        }
                        red_text = json.dumps(
                            red_evidence,
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                        red_artifact = self.store.save_artifact(
                            mission_id=mission_id,
                            artifact_type="red_evidence",
                            sha256=hashlib.sha256(
                                red_text.encode("utf-8")
                            ).hexdigest(),
                            path="",
                            payload=red_evidence,
                        )
                        self.store.update_mission_payload(
                            mission_id,
                            {
                                "red_evidence_artifact_id": (
                                    red_artifact["artifact_id"]
                                ),
                                "red_evidence_sha256": (
                                    red_artifact["sha256"]
                                ),
                            },
                        )
                    prior_observations.append({
                        "step": round_number,
                        "tool_name": "tests",
                        "status": "failed",
                        "output": tests,
                    })
                    if round_number < max_rounds:
                        self._transition(
                            mission_id,
                            "coding",
                            "tests_failed_retry",
                        )
                        continue
                    self._mark_failed(
                        mission_id,
                        "tests_failed",
                        tests,
                    )
                    return
                self._transition(
                    mission_id,
                    "reviewing",
                    "review_started",
                )
                review_context = _build_review_context(
                    mission=mission,
                    diff=collected.get("diff") or "",
                    changed_paths=changed_paths,
                    tests=tests,
                    red_evidence=red_evidence,
                    snapshot_hash=snapshot["manifest_hash"],
                )
                review = dict(self.reviewer(
                    review_context
                ) or {})
                if not review.get("ok"):
                    review_text = json.dumps(
                        review,
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    self.store.save_artifact(
                        mission_id=mission_id,
                        artifact_type="review",
                        sha256=hashlib.sha256(
                            review_text.encode("utf-8")
                        ).hexdigest(),
                        path="",
                        payload={
                            **review,
                            "available": False,
                        },
                    )
                    self._mark_failed(
                        mission_id,
                        "review_unavailable",
                        review,
                    )
                    return
                if review.get("verdict") == "pass":
                    break
                if review.get("verdict") not in {"revise", "reject"}:
                    self._mark_failed(
                        mission_id,
                        "review_invalid",
                        review,
                    )
                    return
                prior_observations.append({
                    "step": round_number,
                    "tool_name": "review",
                    "status": "failed",
                    "output": review,
                })
                if round_number < max_rounds:
                    self._transition(
                        mission_id,
                        "coding",
                        "review_requested_revision",
                    )
                    continue
                self._mark_failed(
                    mission_id,
                    "review_not_passed",
                    review,
                )
                return
            self.store.save_artifact(
                mission_id=mission_id,
                artifact_type="review",
                sha256=__import__("hashlib").sha256(
                    __import__("json").dumps(
                        review,
                        ensure_ascii=False,
                        sort_keys=True,
                    ).encode("utf-8")
                ).hexdigest(),
                path="",
                payload=review,
            )
            bundle = build_release_bundle(
                mission={
                    **mission,
                    "allowed_paths": allowed_paths,
                    "incident_id": mission.get("incident_id"),
                },
                collected=collected,
                tests=tests,
                review=review,
                project_root=self.project_root,
                staging_root=self.bundle_root,
            )
            self.store.save_bundle(bundle)
            incident_id = str(mission["incident_id"])
            incident = self.store.get_incident(incident_id)
            if incident["status"] == "diagnosing":
                incident = self.store.transition(
                    incident_id,
                    "planned",
                )
            if incident["status"] == "planned":
                incident = self.store.transition(
                    incident_id,
                    "verified",
                )
            if incident["status"] == "verified":
                self.store.transition(
                    incident_id,
                    "waiting_confirmation",
                )
            approval = self.executor.prepare(bundle)
            self._transition(
                mission_id,
                "bundle_frozen",
                "release_bundle_frozen",
                {"action_id": bundle["action_id"]},
            )
            mission = self._transition(
                mission_id,
                "awaiting_user",
                "awaiting_exact_confirmation",
                {
                    "action_id": bundle["action_id"],
                    "approval_id": (approval or {}).get(
                        "approval_id",
                        "",
                    ),
                },
            )
            self.store.update_mission_payload(mission_id, {
                "action_id": bundle["action_id"],
                "bundle_id": bundle["repair_bundle_id"],
                "approval_id": (approval or {}).get(
                    "approval_id",
                    "",
                ),
            })
        except Exception as exc:
            self._mark_failed(
                mission_id,
                type(exc).__name__,
                str(exc),
            )
        finally:
            if sandbox_started:
                try:
                    self.sandbox.cleanup(
                        mission_id,
                        discard=True,
                    )
                except Exception:
                    pass
            self._worker_slot.release()

    def cancel_mission(self, mission_id):
        with self._lock:
            if mission_id in self._confirming_missions:
                raise ValueError("release_confirmation_in_progress")
        mission = self._reconcile_mission_state(
            self.store.get_mission(mission_id)
        )
        event = self._cancel_events.get(mission_id)
        if event:
            event.set()
        if mission["state"] in {
            "requested",
            "snapshotting",
            "sandboxing",
            "planning",
            "coding",
            "testing",
            "reviewing",
            "bundle_frozen",
            "awaiting_user",
        }:
            try:
                mission = self.store.transition_mission(
                    mission_id,
                    "cancelled",
                    actor="user",
                    reason="user_cancelled",
                )
            except Exception:
                pass
        return mission

    def confirm_release(
        self,
        action_id,
        confirmation,
        approval_id="",
    ):
        bundle = self.store.get_bundle_by_action(action_id)
        mission = self.store.get_mission_by_incident(
            bundle.get("incident_id")
        )
        mission = self._reconcile_mission_state(mission)
        if mission["state"] != "awaiting_user":
            return {
                "ok": False,
                "error": "release_not_awaiting_user",
                "mission": mission,
            }
        expected = "确认 #" + str(action_id)
        if str(confirmation or "").strip() != expected:
            return {
                "ok": False,
                "error": "invalid_confirmation",
                "mission": mission,
            }
        mission_id = str(mission["mission_id"])
        with self._lock:
            if mission_id in self._confirming_missions:
                return {
                    "ok": False,
                    "error": "release_confirmation_in_progress",
                    "mission": mission,
                }
            self._confirming_missions.add(mission_id)
        try:
            return self._execute_release_confirmation(
                action_id,
                confirmation,
                approval_id,
                mission,
            )
        finally:
            with self._lock:
                self._confirming_missions.discard(mission_id)

    def _execute_release_confirmation(
        self,
        action_id,
        confirmation,
        approval_id,
        mission,
    ):
        result = self.executor.confirm_and_execute(
            action_id,
            confirmation,
            approval_id=approval_id,
        )
        result = dict(result or {})
        states = []
        if result.get("ok"):
            states = ["approved", "deploying", "verifying", "completed"]
        elif result.get("status") == "rolled_back":
            states = ["approved", "deploying", "rolling_back", "rolled_back"]
        elif result.get("status") == "reconcile_required":
            states = ["approved", "deploying", "reconcile_required"]
        elif result.get("status") == "failed":
            states = ["approved", "deploying", "failed"]
        for state in states:
            self.store.transition_mission(
                mission["mission_id"],
                state,
                actor=(
                    "user" if state == "approved" else "system"
                ),
                reason=(
                    "exact_confirmation_received"
                    if state == "approved"
                    else "release_" + state
                ),
            )
        return {
            **result,
            "mission": self.store.get_mission(mission["mission_id"]),
        }

    def cancel_release(self, action_id):
        bundle = self.store.get_bundle_by_action(action_id)
        incident_id = bundle["incident_id"]
        mission = self._reconcile_mission_state(
            self.store.get_mission_by_incident(incident_id)
        )
        with self._lock:
            if mission["mission_id"] in self._confirming_missions:
                raise ValueError("release_confirmation_in_progress")
        incident = self.store.get_incident(incident_id)
        if incident["status"] != "waiting_confirmation":
            return {
                "ok": False,
                "error": "release_not_awaiting_confirmation",
            }
        incident = self.store.transition(incident_id, "cancelled")
        mission = self.store.transition_mission(
            mission["mission_id"],
            "cancelled",
            actor="user",
            reason="user_cancelled_release",
        )
        return {
            "ok": True,
            "incident": incident,
            "mission": mission,
        }


__all__ = [
    "AUTO_TEST_EXCLUDED_PREFIXES",
    "CodingReleaseService",
    "MAX_RELEASE_DIFF_CHARS",
]
