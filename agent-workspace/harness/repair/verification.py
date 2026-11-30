from __future__ import annotations

import uuid
from datetime import datetime

from .bundle import validate_frozen_bundle


REQUIRED_PHASES = (
    "reproduce",
    "apply",
    "tests",
    "rollback",
    "reapply",
    "stability",
)
ALLOWED_VERDICTS = {"pass", "revise", "reject", "unstable"}


class RepairBundleVerifier:
    def __init__(self, sandbox, reviewer=None):
        self.sandbox = sandbox
        self.reviewer = reviewer or (
            lambda context: {"ok": True, "verdict": "pass"}
        )

    def _run_phase(self, phase, bundle, context):
        try:
            result = dict(
                self.sandbox.run_phase(phase, bundle, context) or {}
            )
        except Exception as exc:
            return {
                "phase": phase,
                "ok": False,
                "status": "failed",
                "reason": type(exc).__name__,
                "error": str(exc)[:300],
            }
        return {"phase": phase, **result}

    def verify(self, bundle, context):
        validate_frozen_bundle(bundle)
        results = [
            self._run_phase(phase, bundle, context)
            for phase in REQUIRED_PHASES
        ]
        failures = [
            str(item.get("reason") or item.get("error") or item["phase"])
            for item in results
            if not item.get("ok")
        ]
        statuses = {str(item.get("status") or "") for item in results}
        if "unstable" in statuses:
            verdict = "unstable"
        elif "rejected" in statuses:
            verdict = "reject"
        elif failures:
            verdict = "revise"
        else:
            independent = self.reviewer({
                "bundle": bundle,
                "incident": context,
                "deterministic_checks": results,
            })
            independent = (
                independent if isinstance(independent, dict) else {}
            )
            verdict = str(independent.get("verdict") or "")
            if not independent.get("ok", False) or verdict not in ALLOWED_VERDICTS:
                verdict = "revise"
                failures.append(
                    str(independent.get("error_code") or "reviewer_invalid")
                )
            failures.extend(
                str(item)[:500]
                for item in independent.get("failures") or []
            )
        reviewer_result = {
            "failures": failures,
            "counterexamples": [],
        }
        if verdict == "pass":
            reviewer_result = {}
        return {
            "schema_version": 1,
            "verification_id": "verify_" + uuid.uuid4().hex,
            "bundle_sha256": bundle["bundle_sha256"],
            "verdict": verdict,
            "checks": list(REQUIRED_PHASES),
            "results": results,
            "failures": reviewer_result.get("failures", []),
            "counterexamples": reviewer_result.get(
                "counterexamples",
                [],
            ),
            "verified_at": datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
        }


__all__ = ["REQUIRED_PHASES", "RepairBundleVerifier"]
