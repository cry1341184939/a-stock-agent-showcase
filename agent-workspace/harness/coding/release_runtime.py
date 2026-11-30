from __future__ import annotations

import json
import os
import time
from pathlib import Path

from harness.repair.executor import RepairExecutor

from .release_service import CodingReleaseService
from .release_store import CodingReleaseStore
from .snapshot import SourceSnapshotBuilder
from .wsl_bridge import WslSandboxClient


APPROVED_RELEASE_ENABLE_ACTION_ID = (
    "chg_agent_coding_release_enable_v1_20261125"
)


def resolve_release_enable_state(data_dir):
    raw = os.environ.get("A_STOCK_CODING_RELEASE_ENABLED")
    if raw is not None and str(raw).strip():
        enabled = str(raw).strip().lower() in {"1", "true", "yes"}
        return enabled, "environment"
    state_path = (
        Path(data_dir).resolve()
        / "coding_release"
        / "release_enable.json"
    )
    if not state_path.is_file():
        return False, "default_disabled"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return False, "invalid_state"
    if str(state.get("action_id") or "") != (
        APPROVED_RELEASE_ENABLE_ACTION_ID
    ):
        return False, "invalid_state"
    if state.get("enabled") is True:
        return True, "approved_state"
    if state.get("enabled") is False:
        return False, "approved_state_disabled"
    return False, "invalid_state"


class ReleasePostVerifier:
    def __init__(
        self,
        *,
        project_root,
        service_controller,
        sleeper=None,
        samples=2,
        sample_timeout_seconds=30,
    ):
        self.project_root = Path(project_root).resolve()
        self.service_controller = service_controller
        self.sleeper = sleeper or time.sleep
        self.samples = max(2, int(samples or 2))
        self.sample_timeout_seconds = max(
            1,
            int(sample_timeout_seconds or 30),
        )

    def _service_health(self, service_id):
        healthy = 0
        last = {}
        for _ in range(self.samples):
            last = self.service_controller.health(service_id)
            if last.get("ok"):
                healthy += 1
            else:
                healthy = 0
            if healthy >= self.samples:
                break
            self.sleeper(0.5)
        return {
            "service_id": service_id,
            "ok": healthy >= self.samples,
            "consecutive_healthy_samples": healthy,
            "last": last,
        }

    def _file_result(self, change):
        relative = str(change.get("path") or "")
        target = (self.project_root / relative).resolve()
        if target != self.project_root and self.project_root not in target.parents:
            return {
                "path": relative,
                "ok": False,
                "error": "path_outside_project",
            }
        change_type = str(
            change.get("change_type") or "replace"
        ).lower()
        expected = str(change.get("after_sha256") or "")
        if change_type == "delete":
            return {
                "path": relative,
                "ok": not target.exists(),
                "exists": target.exists(),
            }
        if not target.is_file():
            return {
                "path": relative,
                "ok": False,
                "error": "file_missing",
            }
        actual = __import__("hashlib").sha256(
            target.read_bytes()
        ).hexdigest()
        return {
            "path": relative,
            "ok": not expected or actual == expected,
            "expected_sha256": expected,
            "actual_sha256": actual,
        }

    def __call__(self, bundle, context):
        service_ids = sorted({
            str((step.get("arguments") or [""])[0])
            for step in bundle.get("execution_steps") or []
            if step.get("action") == "service.restart"
            and (step.get("arguments") or [])
        })
        if not service_ids:
            service_ids = ["agent_backend"]
        services = [
            self._service_health(service_id)
            for service_id in service_ids
        ]
        files = [
            self._file_result(change)
            for change in (
                (bundle.get("change_set") or {}).get("file_changes")
                or []
            )
        ]
        ok = all(item["ok"] for item in services) and all(
            item["ok"] for item in files
        )
        return {
            "ok": ok,
            "reason": "" if ok else "release_post_verification_failed",
            "services": services,
            "files": files,
        }


class CodingReleaseRuntime:
    def __init__(
        self,
        project_root,
        data_dir,
        *,
        service_controller,
        sandbox=None,
        snapshot_builder=None,
        service=None,
        enabled=None,
    ):
        self.project_root = Path(project_root).resolve()
        self.data_dir = Path(data_dir).resolve()
        release_root = self.data_dir / "coding_release"
        release_root.mkdir(parents=True, exist_ok=True)
        self.store = CodingReleaseStore(
            self.data_dir / "coding_release.db"
        )
        self.sandbox = sandbox or WslSandboxClient()
        self.snapshot_builder = (
            snapshot_builder
            or SourceSnapshotBuilder(
                self.project_root,
                release_root / "missions",
            )
        )
        self.post_verifier = ReleasePostVerifier(
            project_root=self.project_root,
            service_controller=service_controller,
        )
        self.executor = RepairExecutor(
            store=self.store,
            project_root=self.project_root,
            bundle_root=release_root / "bundles",
            service_controller=service_controller,
            post_verifier=self.post_verifier,
        )
        if enabled is None:
            enabled, enabled_source = resolve_release_enable_state(
                self.data_dir
            )
        else:
            enabled_source = "explicit"
        self.enabled_source = enabled_source
        self.service = service or CodingReleaseService(
            store=self.store,
            sandbox=self.sandbox,
            snapshot_builder=self.snapshot_builder,
            executor=self.executor,
            project_root=self.project_root,
            data_dir=self.data_dir,
            enabled=bool(enabled),
            enabled_source=self.enabled_source,
        )

    def health(self):
        return self.service.health()

    def close(self):
        return None


__all__ = [
    "APPROVED_RELEASE_ENABLE_ACTION_ID",
    "CodingReleaseRuntime",
    "ReleasePostVerifier",
    "resolve_release_enable_state",
]
