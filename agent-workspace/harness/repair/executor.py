from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from .bundle import validate_frozen_bundle
from harness.supervisor.approvals import ApprovalService
from harness.supervisor.security_models import (
    ApprovalRecord,
    CapabilityGrant,
    WriteJob,
)
from harness.supervisor.writer_queue import SingleWriterQueue


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _bundle_expired(bundle):
    try:
        expires_at = datetime.fromisoformat(
            str(bundle.get("expires_at") or "")
        )
    except (TypeError, ValueError):
        return True
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(
            tzinfo=datetime.now().astimezone().tzinfo
        )
    return expires_at <= datetime.now().astimezone()


def _approval_expired(approval, now):
    try:
        expires_at = datetime.fromisoformat(
            str(approval.get("expires_at") or "")
        )
    except (TypeError, ValueError):
        return True
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=now.tzinfo)
    return expires_at <= now


class RepairExecutor:
    def __init__(
        self,
        *,
        store,
        project_root,
        service_controller,
        post_verifier=None,
        bundle_root=None,
    ):
        self.store = store
        self.project_root = Path(project_root).resolve()
        self.bundle_root = Path(
            bundle_root or self.project_root
        ).resolve()
        self.service_controller = service_controller
        self.post_verifier = post_verifier or (
            lambda bundle, context: {
                "ok": False,
                "reason": "post_verifier_unavailable",
            }
        )
        self.approvals = ApprovalService(store)
        self.queue = SingleWriterQueue(store)

    def _approval(self, value):
        if isinstance(value, ApprovalRecord):
            return value
        if isinstance(value, dict):
            return ApprovalRecord.from_dict(value)
        return None

    def _find_pending_approval(self, plan_hash):
        now = datetime.now().astimezone()
        candidates = [
            item
            for item in self.store.list("approvals")
            if item.get("plan_hash") == plan_hash
            and item.get("status") == "pending"
            and _approval_expired(item, now) is False
        ]
        if not candidates:
            return None
        candidates.sort(
            key=lambda item: str(item.get("created_at") or ""),
            reverse=True,
        )
        return ApprovalRecord.from_dict(candidates[0])

    def prepare(self, bundle):
        validate_frozen_bundle(bundle)
        if _bundle_expired(bundle):
            raise ValueError("bundle_expired")
        self.store.save_bundle(bundle)
        existing = self._find_pending_approval(bundle["bundle_sha256"])
        if existing is not None:
            return existing.to_dict()
        now = datetime.now().astimezone()
        for item in self.store.list("approvals"):
            if (
                item.get("plan_hash") != bundle["bundle_sha256"]
                or item.get("status") != "pending"
                or not _approval_expired(item, now)
            ):
                continue
            self.store.mutate(
                "approvals",
                item["approval_id"],
                lambda current: replace(
                    ApprovalRecord.from_dict(current),
                    status="expired",
                ).to_dict(),
            )
        domain = str(
            (bundle.get("affected_resources") or [{}])[0].get(
                "domain"
            )
            or "service:unknown"
        )
        approval = self.approvals.create(
            plan_hash=bundle["bundle_sha256"],
            capability_grants=(
                CapabilityGrant(
                    "repair.execute",
                    domain,
                ),
            ),
            expires_at=(
                now + timedelta(minutes=15)
            ).isoformat(timespec="seconds"),
            release_id=str(bundle.get("release_id") or ""),
        )
        return approval.to_dict()

    def confirm_and_execute(
        self,
        action_id,
        confirmation,
        *,
        approval_id="",
    ):
        bundle = self.store.get_bundle_by_action(action_id)
        incident = self.store.get_incident(bundle["incident_id"])
        if incident["status"] != "waiting_confirmation":
            return {
                "ok": False,
                "error": "incident_not_waiting_confirmation",
            }
        if _bundle_expired(bundle):
            return {
                "ok": False,
                "error": "bundle_expired",
            }
        expected = "确认 #" + str(bundle["action_id"])
        if str(confirmation or "").strip() != expected:
            return {
                "ok": False,
                "error": "invalid_confirmation",
            }
        if approval_id:
            try:
                approval = self.approvals.get(approval_id)
            except KeyError:
                return {
                    "ok": False,
                    "error": "approval_not_found",
                }
        else:
            approval = self._find_pending_approval(
                bundle["bundle_sha256"]
            )
        if approval is None:
            return {
                "ok": False,
                "error": "approval_not_found",
            }
        if approval.status == "used" or approval.used_at:
            return {
                "ok": False,
                "error": "approval_already_used",
            }
        if approval.status != "pending":
            return {
                "ok": False,
                "error": "approval_not_pending",
            }
        try:
            approval = self.approvals.confirm(
                approval.approval_id,
                bundle["bundle_sha256"],
            )
        except ValueError as exc:
            return {
                "ok": False,
                "error": str(exc),
            }
        return self.execute(
            bundle,
            approval=approval,
            confirmation=confirmation,
        )

    def execute(self, bundle, *, approval=None, confirmation=""):
        validate_frozen_bundle(bundle)
        incident = self.store.get_incident(bundle["incident_id"])
        if incident["status"] != "waiting_confirmation":
            return {
                "ok": False,
                "error": "incident_not_waiting_confirmation",
            }
        if _bundle_expired(bundle):
            return {
                "ok": False,
                "error": "bundle_expired",
            }
        approval = self._approval(approval)
        if approval is None:
            return {
                "ok": False,
                "error": "user_confirmation_required",
            }
        expected = "确认 #" + str(bundle["action_id"])
        if confirmation and str(confirmation).strip() != expected:
            return {
                "ok": False,
                "error": "invalid_confirmation",
            }
        if approval.status != "confirmed":
            return {
                "ok": False,
                "error": "user_confirmation_required",
            }
        if approval.plan_hash != bundle["bundle_sha256"]:
            return {
                "ok": False,
                "error": "approval_plan_mismatch",
            }
        if approval.used_at:
            return {
                "ok": False,
                "error": "approval_already_used",
            }
        consumed = self.approvals.consume(approval.approval_id)
        domain = str(
            (bundle.get("affected_resources") or [{}])[0].get(
                "domain"
            )
            or "repair"
        )
        job = WriteJob(
            job_id="write_" + uuid.uuid4().hex,
            resource_domain=domain,
            idempotency_key=bundle["action_id"],
            plan_hash=bundle["bundle_sha256"],
            payload={
                "action_id": bundle["action_id"],
                "repair_bundle_id": bundle["repair_bundle_id"],
                "approval_id": consumed.approval_id,
            },
            created_at=_now(),
        )
        finished = self.queue.run(
            job,
            lambda running: self._run_bundle(
                bundle,
                approval=consumed,
                job=running,
            ),
        )
        payload = finished.to_dict()
        result = dict(payload.get("result") or {})
        payload.update(result)
        payload["write_job_status"] = finished.status
        return payload

    def _resolve_path(self, value) -> Path:
        path = Path(str(value))
        if not path.is_absolute():
            path = self.project_root / path
        path = path.resolve()
        if path != self.project_root and self.project_root not in path.parents:
            raise ValueError("path_outside_project")
        return path

    def _resolve_bundle_path(self, value) -> Path:
        path = Path(str(value or ""))
        if not path.is_absolute():
            path = self.bundle_root / path
        path = path.resolve()
        if path != self.bundle_root and self.bundle_root not in path.parents:
            raise ValueError("path_outside_bundle_root")
        return path

    def _validate_replacement(self, change):
        replacement = self._resolve_bundle_path(
            change.get("replacement_file")
        )
        if not replacement.is_file():
            raise ValueError("replacement_file_not_found")
        suffix = replacement.suffix.casefold()
        try:
            text = replacement.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("replacement_text_invalid") from exc
        if suffix == ".py":
            try:
                compile(text, str(replacement), "exec")
            except SyntaxError as exc:
                raise ValueError("source_syntax_invalid") from exc
        elif suffix == ".json":
            try:
                json.loads(text)
            except Exception as exc:
                raise ValueError("config_syntax_invalid") from exc
        elif suffix in {".yaml", ".yml"}:
            try:
                import yaml

                yaml.safe_load(text)
            except Exception as exc:
                raise ValueError("config_syntax_invalid") from exc
        return True

    def _backup_file(self, path: Path, backup_dir: Path):
        if not path.is_file():
            raise FileNotFoundError(str(path))
        relative = path.relative_to(self.project_root)
        backup = backup_dir / relative
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup)
        return backup

    def _restore_file(self, path: Path, backup: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
        shutil.copy2(backup, temp)
        os.replace(temp, path)

    def _record_step(self, job_id, step, status, output=None):
        payload = {
            "step_id": str(step.get("step_id") or ""),
            "action": str(step.get("action") or ""),
            "status": status,
            "output": dict(output or {}),
            "updated_at": _now(),
        }
        return self.store.record_execution_step(job_id, payload)

    def _rollback(self, bundle, backups, rollback_dir):
        results = []
        force_restart = str(bundle.get("bundle_kind") or "") == "release"
        for path, backup in backups.items():
            if backup is None:
                if path.exists():
                    path.unlink()
            else:
                self._restore_file(path, backup)
            results.append({
                "action": "file.restore",
                "path": str(path),
                "ok": True,
            })
        for step in bundle.get("rollback_plan") or []:
            action = str(step.get("action") or "")
            arguments = list(step.get("arguments") or [])
            if action in {"rollback.service", "service.restart"} and arguments:
                result = (
                    self.service_controller.restart(
                        str(arguments[0]),
                        force=True,
                    )
                    if force_restart
                    else self.service_controller.restart(str(arguments[0]))
                )
                results.append({
                    "action": action,
                    "arguments": arguments,
                    "ok": bool(result.get("ok")),
                })
        payload = {
            "run_id": "rollback_" + uuid.uuid4().hex,
            "bundle_sha256": bundle["bundle_sha256"],
            "results": results,
            "ok": all(item.get("ok") for item in results),
            "created_at": _now(),
        }
        self.store.save_rollback_run(payload)
        rollback_dir.mkdir(parents=True, exist_ok=True)
        return payload

    def _run_bundle(self, bundle, *, approval, job):
        incident_id = str(bundle["incident_id"])
        incident = self.store.get_incident(incident_id)
        changes = {
            str(item.get("path") or ""): item
            for item in (
                (bundle.get("change_set") or {}).get("file_changes")
                or []
            )
        }
        try:
            for change in changes.values():
                if str(change.get("change_type") or "replace").lower() in {
                    "create",
                    "replace",
                }:
                    self._validate_replacement(change)
        except Exception as exc:
            if incident["status"] == "waiting_confirmation":
                self.store.transition(incident_id, "executing")
                self.store.transition(incident_id, "failed")
            return {
                "ok": False,
                "status": "failed",
                "error": str(exc).splitlines()[0][:200]
                or type(exc).__name__,
            }
        if incident["status"] == "waiting_confirmation":
            incident = self.store.transition(incident_id, "executing")
        run_dir = (
            self.project_root
            / "repair_runs"
            / incident_id
            / str(bundle["repair_bundle_id"])
            / "execution"
        )
        backup_dir = run_dir / "backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        backups = {}
        rollback_started = False
        mutation_started = False
        force_restart = str(bundle.get("bundle_kind") or "") == "release"

        def reconcile_rollback_failure(exc):
            self.store.save_rollback_run({
                "run_id": "rollback_" + uuid.uuid4().hex,
                "bundle_sha256": bundle["bundle_sha256"],
                "results": [{
                    "action": "rollback",
                    "ok": False,
                    "error": type(exc).__name__,
                    "message": str(exc)[:300],
                }],
                "created_at": _now(),
            })
            current = self.store.get_incident(incident_id)
            if current["status"] == "post_verifying":
                self.store.transition(
                    incident_id,
                    "reconcile_required",
                )
            return {
                "ok": False,
                "status": "reconcile_required",
                "error": "rollback_failed",
                "message": str(exc)[:300],
            }

        try:
            for change_path, change in changes.items():
                path = self._resolve_path(change_path)
                expected = str(change.get("expected_sha256") or "")
                expected = expected or str(
                    change.get("before_sha256") or ""
                )
                change_type = str(
                    change.get("change_type") or "replace"
                ).strip().lower()
                if change_type == "create":
                    if path.exists():
                        raise ValueError("file_create_target_exists")
                    backups[path] = None
                    continue
                if expected and _sha(path) != expected:
                    raise ValueError("file_precondition_changed")
                backups[path] = self._backup_file(path, backup_dir)
            for step in bundle.get("execution_steps") or []:
                action = str(step.get("action") or "")
                arguments = list(step.get("arguments") or [])
                if action in {
                    "file.create",
                    "file.replace",
                }:
                    change_path = str(arguments[0])
                    change = changes.get(change_path)
                    if change is None:
                        raise ValueError("file_change_not_found")
                    target = self._resolve_path(change_path)
                    replacement = self._resolve_bundle_path(
                        change.get("replacement_file")
                    )
                    if not replacement.is_file():
                        raise FileNotFoundError(str(replacement))
                    data = replacement.read_bytes()
                    temp = target.with_name(
                        target.name + "." + uuid.uuid4().hex + ".tmp"
                    )
                    temp.parent.mkdir(parents=True, exist_ok=True)
                    temp.write_bytes(data)
                    mutation_started = True
                    os.replace(temp, target)
                    self._record_step(
                        job.job_id,
                        step,
                        "succeeded",
                        {"path": change_path},
                    )
                elif action == "file.delete":
                    change_path = str(arguments[0])
                    change = changes.get(change_path)
                    if change is None:
                        raise ValueError("file_change_not_found")
                    target = self._resolve_path(change_path)
                    if not target.is_file():
                        raise FileNotFoundError(str(target))
                    mutation_started = True
                    target.unlink()
                    self._record_step(
                        job.job_id,
                        step,
                        "succeeded",
                        {"path": change_path},
                    )
                elif action == "service.restart":
                    if not arguments:
                        raise ValueError("service_id_required")
                    mutation_started = True
                    result = (
                        self.service_controller.restart(
                            str(arguments[0]),
                            force=True,
                        )
                        if force_restart
                        else self.service_controller.restart(
                            str(arguments[0])
                        )
                    )
                    if not result.get("ok"):
                        raise RuntimeError(
                            result.get("error") or "service_restart_failed"
                        )
                    self._record_step(
                        job.job_id,
                        step,
                        "succeeded",
                        result,
                    )
                else:
                    raise ValueError("unsupported_execution_action")
            if incident["status"] == "executing":
                self.store.transition(incident_id, "post_verifying")
            post = self.post_verifier(
                bundle,
                {"incident": self.store.get_incident(incident_id)},
            )
            if not post.get("ok"):
                rollback_started = True
                try:
                    rollback = self._rollback(
                        bundle,
                        backups,
                        run_dir / "rollback",
                    )
                except Exception as exc:
                    return reconcile_rollback_failure(exc)
                if not rollback.get("ok"):
                    raise RuntimeError("rollback_failed")
                self.store.transition(incident_id, "rolled_back")
                return {
                    "ok": False,
                    "status": "rolled_back",
                    "error": "post_check_failed",
                    "rollback": rollback,
                }
            self.store.transition(incident_id, "resolved")
            return {
                "ok": True,
                "status": "committed",
                "incident_id": incident_id,
                "post_check": post,
            }
        except Exception as exc:
            current = self.store.get_incident(incident_id)
            if current["status"] == "post_verifying":
                if rollback_started:
                    return reconcile_rollback_failure(exc)
                rollback_started = True
                try:
                    self._rollback(
                        bundle,
                        backups,
                        run_dir / "rollback",
                    )
                except Exception as rollback_exc:
                    return reconcile_rollback_failure(
                        rollback_exc
                    )
                self.store.transition(incident_id, "rolled_back")
                status = "rolled_back"
            elif current["status"] == "executing":
                if not mutation_started:
                    self.store.transition(incident_id, "failed")
                    status = "failed"
                else:
                    self.store.transition(
                        incident_id,
                        "reconcile_required",
                    )
                    status = "reconcile_required"
            else:
                status = current["status"]
            return {
                "ok": False,
                "status": status,
                "error": (
                    str(exc).splitlines()[0][:200]
                    or type(exc).__name__
                ),
                "message": str(exc)[:300],
            }


__all__ = ["RepairExecutor"]
