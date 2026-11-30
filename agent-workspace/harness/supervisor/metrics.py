from __future__ import annotations

import math
from datetime import datetime


def _rate(value, total):
    if not total:
        return None
    return round(value / total * 100, 1)


def _p95(values):
    rows = sorted(
        float(value)
        for value in values or ()
        if value is not None
    )
    if not rows:
        return None
    index = max(0, math.ceil(len(rows) * 0.95) - 1)
    return round(rows[index], 3)


def _age_seconds(value, now):
    try:
        parsed = datetime.fromisoformat(str(value or ""))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=now.tzinfo)
        return max(0.0, (now - parsed).total_seconds())
    except Exception:
        return None


def build_metrics(
    tool_calls=None,
    runs=None,
    write_jobs=None,
    context_runs=None,
    protocol_events=None,
):
    tools = [
        dict(item)
        for item in (tool_calls or ())
        if isinstance(item, dict)
    ]
    run_rows = [
        dict(item)
        for item in (runs or ())
        if isinstance(item, dict)
    ]
    jobs = [
        dict(item)
        for item in (write_jobs or ())
        if isinstance(item, dict)
    ]
    context_rows = [
        dict(item)
        for item in (context_runs or ())
        if isinstance(item, dict)
    ]
    protocol_rows = [
        dict(item)
        for item in (protocol_events or ())
        if isinstance(item, dict)
    ]
    counts = {
        "succeeded": 0,
        "failed": 0,
        "timed_out": 0,
        "unknown": 0,
        "denied": 0,
    }
    for item in tools:
        status = str(item.get("status") or "")
        if status in counts:
            counts[status] += 1
    total = len(tools)
    executed = total - counts["denied"]
    failures = (
        counts["failed"]
        + counts["timed_out"]
        + counts["unknown"]
    )
    attempts = sum(
        max(1, int(item.get("attempt") or 1))
        for item in tools
    )
    recovery_runs = [
        item for item in run_rows
        if bool(item.get("recovered_from_checkpoint"))
    ]
    recovery_resolved = sum(
        1
        for item in recovery_runs
        if str(item.get("status") or "") == "succeeded"
    )
    write_counts = {}
    for item in jobs:
        status = str(item.get("status") or "unknown")
        write_counts[status] = write_counts.get(status, 0) + 1
    now = datetime.now().astimezone()
    running_runs = [
        item for item in run_rows
        if (
            str(item.get("status") or "") == "running"
            or str(item.get("execution_status") or "") == "running"
        )
    ]
    running_ages = [
        age for age in (
            _age_seconds(item.get("updated_at"), now)
            for item in running_runs
        )
        if age is not None
    ]
    context_before = sum(
        max(0, int(item.get("chars_before") or 0))
        for item in context_rows
    )
    context_after = sum(
        max(0, int(item.get("chars_after") or 0))
        for item in context_rows
    )
    context_token_sources = {
        str(item.get("token_source") or "estimate")
        for item in context_rows
    }
    discoveries = [
        item for item in protocol_rows
        if item.get("kind") == "discovery"
    ]
    discovery_success = sum(
        1
        for item in discoveries
        if item.get("status") in {
            "succeeded",
            "ok",
            "new",
            "unchanged",
        }
    )
    handshake_durations = [
        float(item.get("duration_ms"))
        for item in protocol_rows
        if item.get("duration_ms") is not None
        and item.get("kind") in {"discovery", "worker_status"}
    ]
    protocol_failures = [
        item for item in protocol_rows
        if item.get("origin") == "protocol"
    ]
    transport_failures = [
        item for item in protocol_rows
        if item.get("origin") == "transport"
    ]
    schema_failures = [
        item for item in protocol_rows
        if item.get("origin") == "schema"
        or str(item.get("error_code") or "").startswith(
            ("schema_", "input_schema_", "output_schema_")
        )
    ]
    schema_drift = [
        item for item in protocol_rows
        if item.get("error_code")
        in {"schema_drift_blocked", "agent_card_drift_blocked"}
    ]
    protocol_recovery_candidates = [
        item for item in protocol_rows
        if bool(item.get("autonomous_recovery_eligible"))
    ]
    protocol_recovered = [
        item for item in protocol_recovery_candidates
        if item.get("status") in {"succeeded", "ok", "completed"}
    ]
    a2a_tasks = [
        item for item in protocol_rows
        if item.get("kind") == "a2a_task"
    ]
    a2a_terminal_states = {
        "succeeded",
        "failed",
        "cancelled",
        "denied",
    }
    a2a_terminal = [
        item for item in a2a_tasks
        if item.get("status") in a2a_terminal_states
    ]
    a2a_completed = [
        item for item in a2a_terminal
        if item.get("status") == "succeeded"
    ]
    artifact_failures = [
        item for item in protocol_rows
        if "artifact" in str(item.get("error_code") or "")
    ]
    repair_events = [
        item for item in protocol_rows
        if item.get("kind") in {"repair", "protocol_repair"}
    ]
    repair_success = [
        item for item in repair_events
        if item.get("status") in {"succeeded", "ok"}
    ]
    fallback_events = [
        item for item in protocol_rows
        if item.get("recovery_action") == "fallback_tool"
        or item.get("kind") == "fallback"
    ]
    fallback_success = [
        item for item in fallback_events
        if item.get("status") in {"succeeded", "ok"}
    ]
    retry_events = [
        item for item in protocol_rows
        if bool(item.get("transient_retry"))
    ]
    retry_success = [
        item for item in retry_events
        if item.get("status") in {"succeeded", "ok"}
    ]
    terminal_events = [
        item for item in protocol_rows
        if bool(item.get("terminal_failure"))
    ]
    terminal_failures = [
        item for item in terminal_events
        if item.get("status") == "failed"
    ]
    human_events = [
        item for item in protocol_rows
        if bool(item.get("human_takeover"))
    ]
    a2a_resume_events = [
        item for item in protocol_rows
        if bool(item.get("a2a_resume"))
    ]
    a2a_resume_success = [
        item for item in a2a_resume_events
        if item.get("status") in {"running", "succeeded", "paused"}
    ]
    return {
        "tools": {
            "total": total,
            "executed": executed,
            "succeeded": counts["succeeded"],
            "failed": counts["failed"],
            "timedOut": counts["timed_out"],
            "unknown": counts["unknown"],
            "denied": counts["denied"],
            "successRate": _rate(counts["succeeded"], executed),
            "failureRate": _rate(failures, executed),
            "timeoutRate": _rate(
                counts["timed_out"],
                executed,
            ),
            "unknownRate": _rate(
                counts["unknown"],
                executed,
            ),
            "attempts": attempts,
            "retries": max(0, attempts - total),
            "durationMsP95": _p95(
                item.get("duration_ms")
                for item in tools
            ),
        },
        "recovery": {
            "attempts": len(recovery_runs),
            "resolved": recovery_resolved,
            "unresolved": (
                len(recovery_runs) - recovery_resolved
            ),
            "successRate": _rate(
                recovery_resolved,
                len(recovery_runs),
            ),
        },
        "writes": {
            "total": len(jobs),
            "committed": int(write_counts.get("committed") or 0),
            "unknown": int(write_counts.get("unknown") or 0),
            "failed": int(write_counts.get("failed") or 0),
            "running": int(write_counts.get("running") or 0),
        },
        "runs": {
            "total": len(run_rows),
            "running": len(running_runs),
            "oldestRunningSeconds": (
                round(max(running_ages), 3)
                if running_ages else None
            ),
            "runningAgeP95Seconds": _p95(running_ages),
        },
        "context": {
            "runs": len(context_rows),
            "charsBefore": context_before,
            "charsAfter": context_after,
            "compressionRatio": _rate(
                max(0, context_before - context_after),
                context_before,
            ),
            "estimatedTokensBefore": sum(
                max(0, int(item.get("estimated_tokens_before") or 0))
                for item in context_rows
            ),
            "estimatedTokensAfter": sum(
                max(0, int(item.get("estimated_tokens_after") or 0))
                for item in context_rows
            ),
            "tokenSource": (
                "provider"
                if context_token_sources == {"provider"}
                else "estimate"
            ),
            "duplicateCallsBlocked": sum(
                max(
                    0,
                    int(item.get("duplicate_calls_blocked") or 0),
                )
                for item in context_rows
            ),
            "invalidToolCalls": sum(
                max(0, int(item.get("invalid_tool_calls") or 0))
                for item in context_rows
            ),
            "reusedObservations": sum(
                max(0, int(item.get("reused_observations") or 0))
                for item in context_rows
            ),
            "toolCallsTotal": sum(
                max(0, int(item.get("tool_calls_total") or 0))
                for item in context_rows
            ),
            "taskSuccessRate": _rate(
                sum(
                    1
                    for item in context_rows
                    if bool(item.get("task_success"))
                ),
                len(context_rows),
            ),
        },
        "protocol": {
            "discoverySuccessRate": _rate(
                discovery_success,
                len(discoveries),
            ),
            "handshakeLatencyP95": _p95(handshake_durations),
            "protocolErrorRate": _rate(
                len(protocol_failures),
                len(protocol_rows),
            ),
            "transportFailureRate": _rate(
                len(transport_failures),
                len(protocol_rows),
            ),
            "schemaValidationFailureRate": _rate(
                len(schema_failures),
                len(protocol_rows),
            ),
            "schemaDriftBlocked": len(schema_drift),
            "autonomousRecoveryRate": _rate(
                len(protocol_recovered),
                len(protocol_recovery_candidates),
            ),
            "repairSuccessRate": _rate(
                len(repair_success),
                len(repair_events),
            ),
            "fallbackSuccessRate": _rate(
                len(fallback_success),
                len(fallback_events),
            ),
            "transientRetrySuccessRate": _rate(
                len(retry_success),
                len(retry_events),
            ),
            "terminalFailureRate": _rate(
                len(terminal_failures),
                len(terminal_events),
            ),
            "humanTakeoverRate": _rate(
                len(human_events),
                len(protocol_rows),
            ),
            "a2aTaskCompletionRate": _rate(
                len(a2a_completed),
                len(a2a_terminal),
            ),
            "a2aResumeRate": _rate(
                len(a2a_resume_success),
                len(a2a_resume_events),
            ),
            "artifactMappingFailureRate": _rate(
                len(artifact_failures),
                len(a2a_tasks),
            ),
            "samples": len(protocol_rows),
        },
        "misoperation": {
            "labeled": 0,
            "count": 0,
            "rate": None,
            "reason": "labels_required",
        },
    }


__all__ = ["build_metrics"]
