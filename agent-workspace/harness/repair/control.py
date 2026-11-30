from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime

from .bootstrap import ServiceRestartBootstrap
from .contracts import freeze_bundle, transition_incident
from .verification import RepairBundleVerifier


class SupervisorUnavailable(RuntimeError):
    pass


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


class SupervisorRepairClient:
    def __init__(
        self,
        base_url="http://127.0.0.1:8765",
        timeout=10,
        max_wait_seconds=900,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = max(1, int(timeout))
        self.max_wait_seconds = max(30, int(max_wait_seconds))

    def _request(self, path, method="GET", payload=None):
        body = None
        headers = {"Origin": self.base_url}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base_url + path,
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(
                request,
                timeout=self.timeout,
            ) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SupervisorUnavailable(str(exc)) from exc

    def run_repair(self, incident):
        import uuid

        key = "repair-control-" + uuid.uuid4().hex
        created = self._request(
            "/api/supervisor/runs",
            method="POST",
            payload={
                "scenarioId": "repair_loop_v1",
                "idempotencyKey": key,
                "inputs": {
                    "incident_id": incident["incident_id"],
                },
            },
        )
        if not created.get("ok"):
            return created
        run_id = str(created.get("runId") or "")
        deadline = (
            datetime.now().timestamp() + self.max_wait_seconds
        )
        while datetime.now().timestamp() < deadline:
            snapshot = self._request(
                "/api/supervisor/runs/" + run_id,
            )
            status = str(snapshot.get("status") or "")
            if status in {"succeeded", "failed", "paused", "cancelled"}:
                nodes = {
                    str(item.get("node_id") or ""): item
                    for item in snapshot.get("nodes") or []
                }
                diagnosis = (
                    nodes.get("diagnosis", {}).get("result", {})
                    .get("artifact_content", {})
                )
                verification = (
                    nodes.get("verification", {}).get("result", {})
                    .get("artifact_content", {})
                )
                if status != "succeeded" or not diagnosis:
                    return {
                        "ok": False,
                        "error": "repair_agent_unavailable",
                        "run_id": run_id,
                    }
                return {
                    "ok": True,
                    "run_id": run_id,
                    "bundle": diagnosis.get("bundle"),
                    "verification": verification,
                }
            import time

            time.sleep(0.5)
        raise SupervisorUnavailable("repair supervisor timeout")


class RepairControlService:
    def __init__(
        self,
        *,
        store,
        supervisor_client=None,
        bootstrap_planner=None,
        verifier=None,
        executor=None,
        inspection=None,
    ):
        self.store = store
        self.supervisor_client = supervisor_client or SupervisorRepairClient()
        self.bootstrap_planner = bootstrap_planner or ServiceRestartBootstrap()
        self.verifier = verifier or RepairBundleVerifier(
            sandbox=_UnavailableSandbox()
        )
        self.executor = executor
        self.inspection = inspection

    def health(self):
        doctor = self.store.doctor()
        payload = {
            "ok": bool(doctor.get("ok")),
            "service": "repair-control-plane",
            "time": _now(),
            "doctor": doctor,
        }
        if self.inspection is not None:
            payload["inspection"] = self.inspection.snapshot()
        return payload

    def ingest(self, payload):
        payload = dict(payload or {})
        incident = payload.get("incident")
        if isinstance(incident, dict):
            payload = {**incident, **payload}
        return self.store.upsert_incident(
            fingerprint=payload.get("fingerprint") or payload.get("incident_id"),
            symptom=payload.get("symptom") or "unknown repair incident",
            scope=payload.get("scope") or "service:unknown",
            severity=payload.get("severity") or "warning",
            evidence=payload.get("evidence"),
        )

    def list_incidents(self, status=""):
        return self.store.list_incidents(status)

    def get_incident(self, incident_id):
        return self.store.get_incident(incident_id)

    def get_incident_detail(self, incident_id):
        incident = self.store.get_incident(incident_id)
        bundle = self.store.latest_bundle_for_incident(incident_id)
        verification = (
            self.store.latest_verification(bundle["bundle_sha256"])
            if bundle
            else None
        )
        jobs = [
            item
            for item in self.store.list("write_jobs")
            if str(
                (item.get("payload") or {}).get(
                    "repair_bundle_id"
                )
                or ""
            )
            == str((bundle or {}).get("repair_bundle_id") or "")
        ]
        execution_steps = []
        for job in jobs:
            execution_steps.extend(
                self.store.list_execution_steps(
                    str(job.get("job_id") or "")
                )
            )
        return {
            "ok": True,
            "incident": incident,
            "bundle": bundle,
            "verification": verification,
            "events": self.store.events(incident_id),
            "tool_calls": self.store.list_tool_calls(incident_id),
            "write_jobs": jobs,
            "execution_steps": execution_steps,
        }

    def get_job(self, job_id):
        try:
            job = self.store.load("write_jobs", job_id)
        except KeyError:
            return {
                "ok": False,
                "error": "write_job_not_found",
            }
        return {
            "ok": True,
            "job": job,
            "execution_steps": self.store.list_execution_steps(job_id),
        }

    def _set_diagnosing(self, incident):
        if incident["status"] == "pending":
            incident = self.store.transition(
                incident["incident_id"],
                "acknowledged",
            )
        if incident["status"] == "acknowledged":
            incident = self.store.transition(
                incident["incident_id"],
                "diagnosing",
            )
        return incident

    def diagnose(self, incident_id):
        incident = self.store.get_incident(incident_id)
        if incident["status"] in {"pending", "acknowledged"}:
            incident = self._set_diagnosing(incident)
        try:
            result = self.supervisor_client.run_repair(incident)
        except Exception:
            result = {"ok": False}
        bundle = (result or {}).get("bundle")
        if not result.get("ok") or not isinstance(bundle, dict):
            bundle = self.bootstrap_planner.build(incident)
            if not bundle:
                return {
                    "ok": False,
                    "error": "repair_agent_unavailable",
                }
        bundle = bundle if bundle.get("bundle_sha256") else freeze_bundle(bundle)
        self.store.save_bundle(bundle)
        current = self.store.get_incident(incident_id)
        if current["status"] == "diagnosing":
            self.store.transition(incident_id, "planned")
        current = self.store.get_incident(incident_id)
        verification = (result or {}).get("verification") or {}
        if (
            current["status"] == "planned"
            and verification.get("verdict") == "pass"
        ):
            self.store.transition(incident_id, "verified")
            self.store.transition(incident_id, "waiting_confirmation")
        current = self.store.get_incident(incident_id)
        if current["status"] == "verified":
            self.store.transition(incident_id, "waiting_confirmation")
            current = self.store.get_incident(incident_id)
        approval = None
        if (
            current["status"] == "waiting_confirmation"
            and self.executor is not None
        ):
            approval = self.executor.prepare(bundle)
        return {
            "ok": True,
            "incident": current,
            "bundle": bundle,
            "approval": approval,
            "source": (
                "supervisor"
                if result.get("ok")
                else "deterministic_bootstrap"
            ),
        }

    def get_bundle(self, bundle_id):
        return self.store.get_bundle(bundle_id)

    def get_bundle_by_action(self, action_id):
        return self.store.get_bundle_by_action(action_id)

    def verify(self, bundle_id):
        bundle = self.store.get_bundle(bundle_id)
        incident = self.store.get_incident(bundle["incident_id"])
        report = self.verifier.verify(
            bundle,
            {"incident": incident},
        )
        self.store.save_verification(report)
        incident = self.store.get_incident(bundle["incident_id"])
        approval = None
        if report.get("verdict") == "pass":
            if incident["status"] == "planned":
                incident = self.store.transition(
                    bundle["incident_id"],
                    "verified",
                )
            if incident["status"] == "verified":
                self.store.transition(
                    bundle["incident_id"],
                    "waiting_confirmation",
                )
            incident = self.store.get_incident(bundle["incident_id"])
            if (
                self.executor is not None
                and incident["status"] == "waiting_confirmation"
            ):
                approval = self.executor.prepare(bundle)
        elif report.get("verdict") == "unstable":
            self.store.transition(bundle["incident_id"], "unstable")
        elif report.get("verdict") == "reject":
            self.store.transition(bundle["incident_id"], "rejected")
        return {
            "ok": report.get("verdict") == "pass",
            "verification": report,
            "bundle": bundle,
            "approval": approval,
        }

    def confirm(self, action_id, confirmation):
        if self.executor is None:
            return {
                "ok": False,
                "error": "repair_executor_unavailable",
            }
        return self.executor.confirm_and_execute(
            action_id,
            confirmation,
        )

    def cancel(self, action_id):
        bundle = self.store.get_bundle_by_action(action_id)
        return self.store.transition(
            bundle["incident_id"],
            "cancelled",
        )


class _UnavailableSandbox:
    def run_phase(self, phase, bundle, context):
        return {
            "ok": False,
            "status": "failed",
            "reason": "repair_sandbox_unavailable",
        }


__all__ = [
    "RepairControlService",
    "SupervisorRepairClient",
    "SupervisorUnavailable",
]
