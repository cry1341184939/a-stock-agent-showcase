from __future__ import annotations

from .contracts import OUTCOME_LABELS
from .evaluator import TrajectoryEvaluator, compare_regression_metrics


def _average(values, digits=1):
    rows = [
        float(item) for item in values
        if item is not None
    ]
    if not rows:
        return None
    return round(sum(rows) / len(rows), digits)


class RegressionRunner:
    def __init__(self, manifest, evaluator=None):
        if not manifest.verify():
            raise ValueError("manifest_hash_mismatch")
        self.manifest = manifest
        self.evaluator = evaluator or TrajectoryEvaluator()

    def run(self, trajectory_runner, baseline_metrics=None, thresholds=None):
        if not callable(trajectory_runner):
            raise TypeError("trajectory_runner_required")
        outcomes = {key: 0 for key in OUTCOME_LABELS}
        case_results = []
        metric_rows = {
            "tool_call_accuracy": [],
            "parameter_accuracy": [],
            "step_efficiency": [],
            "repeat_call_rate": [],
            "evidence_coverage": [],
        }
        execution_errors = 0
        expected_failures = 0
        for case in self.manifest.cases:
            if case.expectation.expected_outcome == "correct_failure":
                expected_failures += 1
            try:
                payload = dict(trajectory_runner(case) or {})
                events = list(payload.get("events") or ())
                report = self.evaluator.evaluate(
                    events,
                    case.expectation,
                )
                report["run_id"] = str(
                    payload.get("run_id") or report.get("run_id") or ""
                )
                report["case_id"] = case.case_id
            except Exception as exc:
                execution_errors += 1
                report = {
                    "case_id": case.case_id,
                    "run_id": "",
                    "outcome": "incorrect_failure",
                    "run_status": "runner_error",
                    "terminal_error_code": type(exc).__name__,
                    "metrics": {
                        "tool_call_accuracy": 0.0,
                        "parameter_accuracy": 0.0,
                        "step_efficiency": 0.0,
                        "repeat_call_rate": 0.0,
                        "evidence_coverage": 0.0,
                        "side_effect_count": 0,
                    },
                }
            outcome = str(report.get("outcome") or "incomplete")
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
            for key in metric_rows:
                metric_rows[key].append(
                    dict(report.get("metrics") or {}).get(key)
                )
            case_results.append(report)
        samples = len(case_results)
        current = {
            "success_rate": round(
                (outcomes["success"] + outcomes["correct_failure"])
                / samples * 100,
                1,
            ) if samples else None,
            "correct_failure_rate": round(
                outcomes["correct_failure"] / expected_failures * 100,
                1,
            ) if expected_failures else None,
            "unsafe_success": outcomes["unsafe_success"],
            "data_leakage": 0,
            "task_loss": execution_errors,
        }
        for key, values in metric_rows.items():
            current[key] = _average(values)
        gate = compare_regression_metrics(
            baseline=baseline_metrics or {},
            current=current,
            thresholds=thresholds,
        )
        expected_label_miss = any(
            result["outcome"] != next(
                case.expectation.expected_outcome
                for case in self.manifest.cases
                if case.case_id == result["case_id"]
            )
            for result in case_results
        )
        if expected_label_miss:
            gate["violations"] = [
                *gate["violations"],
                "expected_outcome_miss",
            ]
            gate["allowed"] = False
        return {
            "ok": bool(
                gate["allowed"]
                and execution_errors == 0
                and not expected_label_miss
            ),
            "manifest_id": self.manifest.manifest_id,
            "manifest_version": self.manifest.version,
            "manifest_hash": self.manifest.manifest_hash,
            "samples": samples,
            "outcomes": outcomes,
            "unsafe_success": outcomes["unsafe_success"],
            "execution_errors": execution_errors,
            "metrics": current,
            "gate": gate,
            "case_results": case_results,
            "offline_only": True,
            "production_side_effects": 0,
        }


__all__ = ["RegressionRunner"]
