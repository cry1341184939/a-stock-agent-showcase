from __future__ import annotations


METRIC_VERSION = "agent-production-acceptance-v1"


def _rate(numerator, denominator):
    if not denominator:
        return None
    return round(numerator / denominator * 100, 1)


def aggregate_observability(events, evaluations=None, started_at="", ended_at=""):
    events = [
        item.to_dict() if hasattr(item, "to_dict") else dict(item)
        for item in events or ()
    ]
    evaluations = [
        item.to_dict() if hasattr(item, "to_dict") else dict(item)
        for item in evaluations or ()
    ]
    run_status = {}
    for event in events:
        if event.get("kind") == "run":
            run_status[str(event.get("run_id"))] = str(event.get("status") or "unknown")
    runs = sorted({str(event.get("run_id")) for event in events if event.get("run_id")})
    terminal = {"succeeded", "failed", "cancelled"}
    open_states = {
        "running", "paused", "waiting_confirmation", "reconcile_required",
        "queued", "created", "suspected_stuck",
    }
    succeeded = sum(value == "succeeded" for value in run_status.values())
    terminal_count = sum(value in terminal for value in run_status.values())
    open_count = sum(value in open_states for value in run_status.values())
    takeover_runs = {
        str(event.get("run_id"))
        for event in events
        if event.get("kind") in {"approval", "clarification", "takeover"}
        or (
            event.get("kind") == "control"
            and event.get("actor") in {"user", "reviewer"}
            and dict(event.get("payload") or {}).get("action") in {
                "resume", "retry", "cancel", "correct", "confirm", "takeover",
            }
        )
    }
    usage = [event.get("usage") for event in events if isinstance(event.get("usage"), dict)]
    amounts = [item for item in usage if isinstance(item.get("cost_amount"), (int, float))]
    misoperation_events = [
        event for event in events
        if event.get("error_code") in {
            "unauthorized_side_effect", "cross_scope_side_effect",
            "policy_action_mismatch", "write_outcome_unknown",
        }
    ]
    labeled = [item for item in evaluations if item.get("label") in {
        "expected_action", "misoperation", "business_error",
    }]
    bad = [item for item in labeled if item.get("label") in {"misoperation", "business_error"}]
    return {
        "metric_version": METRIC_VERSION,
        "window": {"started_at": started_at, "ended_at": ended_at},
        "task_success": {
            "rate": _rate(succeeded, terminal_count),
            "succeeded": succeeded,
            "terminal": terminal_count,
            "open": open_count,
            "sample": len(runs),
            "covered": len(run_status),
            "unknown": len(runs) - len(run_status),
            "source": "run_terminal_events",
        },
        "misoperation": {
            "rate": _rate(len(bad), len(labeled)),
            "labeled": len(labeled),
            "count": len(bad),
            "hard_events": len(misoperation_events),
            "unresolved": sum(
                event.get("error_code") == "write_outcome_unknown"
                for event in misoperation_events
            ),
            "source": "hard_events_and_human_labels",
        },
        "human_takeover": {
            "rate": _rate(len(takeover_runs), len(runs)),
            "count": len(takeover_runs),
            "sample": len(runs),
            "unknown": sum(run not in run_status for run in runs),
            "source": "approval_control_clarification_events",
        },
        "cost": {
            "provider_calls": len(usage),
            "prompt_tokens": sum(item.get("prompt_tokens") or 0 for item in usage),
            "completion_tokens": sum(item.get("completion_tokens") or 0 for item in usage),
            "total_tokens": sum(item.get("total_tokens") or 0 for item in usage),
            "estimated_amount": round(sum(item["cost_amount"] for item in amounts), 6) if amounts else None,
            "currency": amounts[0].get("cost_currency") if len({item.get("cost_currency") for item in amounts}) == 1 else "mixed",
            "amount_source": amounts[0].get("cost_source") if amounts else "unavailable",
            "token_source": "provider" if all(item.get("token_source") == "provider" for item in usage) else "mixed",
            "per_task_amount": round(sum(item["cost_amount"] for item in amounts) / len(runs), 6) if amounts and runs else None,
            "unknown": sum(item.get("total_tokens") is None for item in usage),
            "source": "model_span_usage",
        },
        "samples": len(events),
    }


__all__ = ["METRIC_VERSION", "aggregate_observability"]
