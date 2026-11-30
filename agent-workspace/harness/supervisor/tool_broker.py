from __future__ import annotations

import queue
import random
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from harness.contracts import stable_hash
from .providers import ProviderManifest, ProviderRegistry
from .security_models import PolicyRequest, ToolResult
from .observability.contracts import ObservationEvent
from .observability.schema import validate_tool_value
from .capabilities import ALL_CAPABILITIES


@dataclass(frozen=True)
class ToolManifest:
    tool_name: str
    version: str
    required_capabilities: tuple
    resource_domain: str
    read_only: bool = False
    dry_run_supported: bool = True
    idempotent: bool = True
    checkpoints_writes: bool = False
    evidence_ids: tuple = ()
    description: str = ""
    input_schema: dict = field(default_factory=dict)
    output_schema: dict = field(default_factory=dict)
    provider_id: str = "internal"
    provider_kind: str = "internal"
    timeout_seconds: float = 30
    max_attempts: int = 1
    retry_backoff_seconds: float = 0.1
    retry_max_backoff_seconds: float = 1.0
    retry_jitter_seconds: float = 0.0

    def to_dict(self):
        return {
            "tool_name": self.tool_name,
            "version": self.version,
            "required_capabilities": list(self.required_capabilities),
            "resource_domain": self.resource_domain,
            "read_only": bool(self.read_only),
            "dry_run_supported": bool(self.dry_run_supported),
            "idempotent": bool(self.idempotent),
            "checkpoints_writes": bool(self.checkpoints_writes),
            "evidence_ids": list(self.evidence_ids),
            "description": self.description,
            "input_schema": dict(self.input_schema),
            "output_schema": dict(self.output_schema),
            "provider_id": self.provider_id,
            "provider_kind": self.provider_kind,
            "timeout_seconds": float(self.timeout_seconds),
            "max_attempts": int(self.max_attempts),
            "retry_backoff_seconds": float(
                self.retry_backoff_seconds
            ),
            "retry_max_backoff_seconds": float(
                self.retry_max_backoff_seconds
            ),
            "retry_jitter_seconds": float(
                self.retry_jitter_seconds
            ),
        }


class ToolBroker:
    def __init__(
        self,
        policy,
        provider_registry=None,
        sleeper=None,
        random_source=None,
        telemetry=None,
        observability=None,
    ):
        self.policy = policy
        self.providers = provider_registry or ProviderRegistry()
        self.sleeper = sleeper or time.sleep
        self.random_source = random_source or random.random
        self.telemetry = telemetry
        self.observability = observability
        try:
            self.providers.get("internal")
        except KeyError:
            self.providers.register(
                ProviderManifest(
                    provider_id="internal",
                    kind="internal",
                    version="1.0.0",
                    description="本机内部工具Provider",
                )
            )
        self._tools = {}

    def register(self, manifest, executor):
        if manifest.tool_name in self._tools:
            raise ValueError("duplicate_tool")
        try:
            self.providers.get(manifest.provider_id)
        except KeyError:
            self.providers.register(
                ProviderManifest(
                    provider_id=manifest.provider_id,
                    kind=manifest.provider_kind,
                    version=manifest.version,
                    description=manifest.description,
                    read_only=manifest.read_only,
                )
            )
        self._tools[manifest.tool_name] = (manifest, executor)
        return manifest

    def get_manifest(self, tool_name):
        item = self._tools.get(str(tool_name))
        return item[0] if item else None

    def catalog(self, allowed_tools):
        allowed = set(allowed_tools or ())
        return [
            manifest.to_dict()
            for name, (manifest, _) in sorted(self._tools.items())
            if name in allowed
        ]

    def manifests(self):
        return [
            manifest.to_dict()
            for _, (manifest, _) in sorted(self._tools.items())
        ]

    def invoke(
        self,
        intent,
        allowed_tools,
        mode="shadow",
        approval=None,
        risk_class="read_only",
        plan_hash="",
        release_id="",
        governance_scope="",
        dry_run_only=False,
    ):
        invocation_id = "span_" + uuid.uuid4().hex
        item = self._tools.get(intent.tool_name)
        if item is None:
            result = ToolResult(
                False,
                "denied",
                "工具未登记",
                error_code="tool_not_registered",
            )
            self._observe_invocation(invocation_id, intent, result, None)
            return result
        if intent.tool_name not in set(allowed_tools or ()):
            result = ToolResult(
                False,
                "denied",
                "工具不在任务合同中",
                error_code="tool_not_in_contract",
            )
            self._observe_invocation(invocation_id, intent, result, None)
            return result
        manifest, executor = item
        try:
            validate_tool_value(manifest.input_schema, dict(intent.inputs or {}))
        except ValueError as exc:
            result = ToolResult(
                False, "denied", "工具输入不符合合同",
                error_code="input_schema_invalid",
                output={"reason": str(exc)[:120]},
            )
            self._observe_invocation(invocation_id, intent, result, manifest)
            return result
        if any(
            name not in ALL_CAPABILITIES
            for name in manifest.required_capabilities
        ):
            result = ToolResult(
                False, "denied", "工具声明了未知能力",
                error_code="tool_manifest_capability_invalid",
            )
            self._observe_invocation(invocation_id, intent, result, manifest)
            return result
        requested_names = {
            grant.capability for grant in intent.requested_capabilities
        }
        if set(manifest.required_capabilities) - requested_names:
            result = ToolResult(
                False,
                "denied",
                "工具所需能力未在意图中声明",
                error_code="tool_capability_missing",
            )
            self._observe_invocation(invocation_id, intent, result, manifest)
            return result
        if not manifest.read_only and not manifest.checkpoints_writes:
            result = ToolResult(
                False,
                "denied",
                "写入工具未声明检查点，拒绝直接执行",
                error_code="write_checkpoint_required",
            )
            self._observe_invocation(invocation_id, intent, result, manifest)
            return result
        request = PolicyRequest(
            run_id=intent.run_id,
            node_id=intent.node_id,
            agent_id=intent.agent_id,
            tool_name=intent.tool_name,
            requested_capabilities=tuple(intent.requested_capabilities),
            risk_class=risk_class,
            mode=mode,
            governance_scope=governance_scope,
            dry_run=bool(intent.dry_run or dry_run_only),
            plan_hash=plan_hash,
            approval_id=getattr(approval, "approval_id", ""),
            release_id=release_id,
        )
        decision = self.policy.evaluate(request, approval=approval)
        if decision.decision == "dry_run_only":
            result = ToolResult(
                True,
                "dry_run",
                decision.reason_text,
                output={"decision": decision.to_dict()},
            )
            self._observe_invocation(invocation_id, intent, result, manifest)
            return result
        if decision.decision in {"deny", "deny_unknown"}:
            result = ToolResult(
                False,
                "denied",
                decision.reason_text,
                output={"decision": decision.to_dict()},
                error_code=decision.reason_code,
            )
            self._observe_invocation(invocation_id, intent, result, manifest)
            return result
        if decision.decision == "require_user_confirmation":
            result = ToolResult(
                False,
                "awaiting_confirmation",
                decision.reason_text,
                output={"decision": decision.to_dict()},
                error_code=decision.reason_code,
            )
            self._observe_invocation(invocation_id, intent, result, manifest)
            return result
        idempotency_key = str(
            intent.idempotency_key
            or stable_hash({
                "run_id": intent.run_id,
                "node_id": intent.node_id,
                "agent_id": intent.agent_id,
                "tool_name": intent.tool_name,
                "inputs": dict(intent.inputs or {}),
            })
        )
        intent = type(intent)(
            tool_name=intent.tool_name,
            run_id=intent.run_id,
            node_id=intent.node_id,
            agent_id=intent.agent_id,
            requested_capabilities=intent.requested_capabilities,
            inputs=dict(intent.inputs or {}),
            dry_run=intent.dry_run,
            idempotency_key=idempotency_key,
            step_id=intent.step_id,
            step_kind=intent.step_kind,
            route_id=intent.route_id,
            selected_model=intent.selected_model,
            route_reason=intent.route_reason,
            retrieval_id=intent.retrieval_id,
            query_hash=intent.query_hash,
            source_scope=intent.source_scope,
            tool_card_version=intent.tool_card_version,
            input_schema_hash=intent.input_schema_hash,
            output_schema_hash=intent.output_schema_hash,
            approval_id=intent.approval_id,
            checkpoint_id=intent.checkpoint_id,
            side_effect_id=intent.side_effect_id,
            lease_id=intent.lease_id,
        )
        max_attempts = max(1, int(manifest.max_attempts))
        for attempt in range(1, max_attempts + 1):
            started = time.monotonic()
            result = self._invoke_once(
                manifest,
                executor,
                intent,
                attempt,
                started,
                invocation_id,
            )
            if result.status in {"succeeded", "unknown", "timed_out"}:
                return result
            if attempt >= max_attempts:
                return result
            if not (
                manifest.read_only
                or not manifest.checkpoints_writes
            ):
                return result
            delay = min(
                float(manifest.retry_max_backoff_seconds),
                float(manifest.retry_backoff_seconds)
                * (2 ** (attempt - 1)),
            )
            if manifest.retry_jitter_seconds:
                delay += (
                    float(manifest.retry_jitter_seconds)
                    * float(self.random_source())
                )
            delay = max(0.0, delay)
            if delay:
                self.sleeper(delay)
        return ToolResult(
            False,
            "failed",
            "工具执行失败",
            error_code="tool_execution_failed",
        )

    def _invoke_once(
        self,
        manifest,
        executor,
        intent,
        attempt,
        started,
        invocation_id,
    ):
        result_queue = queue.Queue(maxsize=1)

        def worker():
            try:
                result_queue.put(
                    (True, dict(executor(intent) or {})),
                    block=False,
                )
            except Exception as exc:
                result_queue.put(
                    (False, exc),
                    block=False,
                )

        thread = threading.Thread(
            target=worker,
            daemon=True,
            name="tool:" + manifest.tool_name,
        )
        thread.start()
        thread.join(timeout=max(0.001, float(
            manifest.timeout_seconds
        )))
        if thread.is_alive():
            status = (
                "unknown"
                if manifest.checkpoints_writes
                else "timed_out"
            )
            result = ToolResult(
                False,
                status,
                "工具执行结果未知"
                if status == "unknown"
                else "工具执行超时",
                output={
                    "errorType": "TimeoutError",
                    "timeoutSeconds": float(
                        manifest.timeout_seconds
                    ),
                    "mayHaveWritten": status == "unknown",
                },
                error_code=(
                    "write_outcome_unknown"
                    if status == "unknown"
                    else "tool_execution_timeout"
                ),
                may_have_written=status == "unknown",
            )
            self._record_call(
                manifest,
                intent,
                attempt,
                result,
                started,
                invocation_id,
            )
            return result
        try:
            ok, value = result_queue.get_nowait()
        except queue.Empty:
            ok, value = False, RuntimeError(
                "tool_executor_returned_no_result"
            )
        if ok:
            explicit_failure = (
                isinstance(value, dict)
                and value.get("ok") is False
            )
            schema_error_code = ""
            if not explicit_failure:
                try:
                    validate_tool_value(
                        manifest.output_schema,
                        value,
                        label="output",
                    )
                except ValueError as exc:
                    value = {
                        "errorType": "SchemaValidationError",
                        "error": str(exc)[:120],
                    }
                    explicit_failure = True
                    schema_error_code = str(exc)
            if explicit_failure:
                may_have_written = (
                    not manifest.read_only
                    and bool(value.get("may_have_written"))
                )
                status = (
                    "unknown"
                    if may_have_written
                    else "failed"
                )
                result = ToolResult(
                    False,
                    status,
                    "工具执行结果未知"
                    if status == "unknown"
                    else "工具执行失败",
                    output={
                        **dict(value),
                        "mayHaveWritten": may_have_written,
                    },
                    error_code=(
                        "write_outcome_unknown"
                        if status == "unknown"
                        else (schema_error_code or "tool_execution_failed")
                    ),
                    may_have_written=may_have_written,
                )
            else:
                result = ToolResult(
                    True,
                    "succeeded",
                    "工具执行完成",
                    output=value,
                )
        else:
            status = (
                "unknown"
                if not manifest.read_only
                else "failed"
            )
            result = ToolResult(
                False,
                status,
                "工具执行结果未知"
                if status == "unknown"
                else "工具执行失败",
                output={
                    "errorType": type(value).__name__,
                    "error": str(value)[:160],
                    "mayHaveWritten": status == "unknown",
                },
                error_code=(
                    "write_outcome_unknown"
                    if status == "unknown"
                    else "tool_execution_failed"
                ),
                may_have_written=status == "unknown",
            )
        self._record_call(
            manifest,
            intent,
            attempt,
            result,
            started,
            invocation_id,
        )
        return result

    def _record_call(
        self,
        manifest,
        intent,
        attempt,
        result,
        started,
        invocation_id,
    ):
        if self.telemetry is None:
            return
        finished = time.monotonic()
        call_id = stable_hash({
            "idempotency_key": intent.idempotency_key,
            "attempt": int(attempt),
        })
        payload = {
            "tool_call_id": call_id,
            "idempotency_key": intent.idempotency_key,
            "tool_name": intent.tool_name,
            "tool_version": manifest.version,
            "resource_domain": manifest.resource_domain,
            "run_id": intent.run_id,
            "node_id": intent.node_id,
            "agent_id": intent.agent_id,
            "step_id": intent.step_id,
            "step_kind": intent.step_kind,
            "route_id": intent.route_id,
            "selected_model": intent.selected_model,
            "route_reason": intent.route_reason,
            "retrieval_id": intent.retrieval_id,
            "query_hash": intent.query_hash,
            "source_scope": intent.source_scope,
            "tool_card_version": intent.tool_card_version,
            "input_schema_hash": intent.input_schema_hash,
            "output_schema_hash": intent.output_schema_hash,
            "approval_id": intent.approval_id,
            "checkpoint_id": intent.checkpoint_id,
            "side_effect_id": intent.side_effect_id,
            "lease_id": intent.lease_id,
            "attempt": int(attempt),
            "status": result.status,
            "error_code": result.error_code,
            "may_have_written": bool(result.may_have_written),
            "duration_ms": round(
                (finished - started) * 1000,
                3,
            ),
            "started_at": datetime.now().astimezone().isoformat(
                timespec="milliseconds"
            ),
            "finished_at": datetime.now().astimezone().isoformat(
                timespec="milliseconds"
            ),
            "read_only": bool(manifest.read_only),
        }
        if self.observability is not None:
            self._observe_invocation(
                invocation_id, intent, result, manifest,
                duration_ms=(finished - started) * 1000,
                attempt=attempt,
            )
        try:
            self.telemetry.save("tool_calls", call_id, payload)
        except Exception:
            return

    def _observe_invocation(
        self,
        invocation_id,
        intent,
        result,
        manifest,
        duration_ms=0.0,
        attempt=1,
    ):
        if self.observability is None:
            return
        try:
            self.observability.append(ObservationEvent(
                event_id="tool_" + uuid.uuid4().hex,
                run_id=intent.run_id,
                trace_id=intent.run_id,
                span_id=invocation_id,
                parent_span_id=intent.node_id,
                node_id=intent.node_id,
                agent_id=intent.agent_id,
                kind="tool",
                status=result.status,
                error_code=result.error_code,
                duration_ms=round(float(duration_ms or 0.0), 3),
                payload={
                    "tool_name": intent.tool_name,
                    "attempt": int(attempt),
                    "read_only": bool(manifest.read_only) if manifest else False,
                    "may_have_written": bool(result.may_have_written),
                    "input_keys": sorted(dict(intent.inputs or {}).keys()),
                },
                input_hash=stable_hash(dict(intent.inputs or {})),
                output_hash=stable_hash(result.output),
                trust_level="untrusted" if manifest and manifest.provider_kind != "internal" else "system_derived",
                step_id=intent.step_id,
                step_kind=intent.step_kind,
                route_id=intent.route_id,
                selected_model=intent.selected_model,
                route_reason=intent.route_reason,
                retrieval_id=intent.retrieval_id,
                query_hash=intent.query_hash,
                source_scope=intent.source_scope,
                tool_card_version=intent.tool_card_version,
                input_schema_hash=intent.input_schema_hash,
                output_schema_hash=intent.output_schema_hash,
                approval_id=intent.approval_id,
                checkpoint_id=intent.checkpoint_id,
                side_effect_id=intent.side_effect_id,
                lease_id=intent.lease_id,
                attempt=int(attempt),
            ))
        except Exception:
            return


ToolGateway = ToolBroker
AgentToolGateway = ToolBroker


__all__ = [
    "AgentToolGateway",
    "ToolManifest",
    "ToolBroker",
    "ToolGateway",
]
