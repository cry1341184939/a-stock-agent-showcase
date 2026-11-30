from __future__ import annotations

from datetime import datetime
import uuid

from .context_engineering import (
    ContextAssembler,
    ContextBudgetExceeded,
    ContextCallRegistry,
    ContextMetrics,
)
from .security_models import ToolIntent
from .observability.contracts import ModelUsage, ObservationEvent
from .routing import RouteFeatures


class AgentToolLoop:
    def __init__(
        self,
        broker,
        registry,
        profile_registry=None,
        planner=None,
        security_mode="enforce",
        skill_registry=None,
        context_assembler=None,
        call_registry_factory=None,
        duplicate_limit=2,
        observability=None,
        router=None,
    ):
        if security_mode not in {"off", "shadow", "enforce"}:
            raise ValueError("invalid_security_mode")
        self.broker = broker
        self.registry = registry
        self.profile_registry = profile_registry or skill_registry
        self.skill_registry = self.profile_registry
        self.planner = planner
        self.security_mode = security_mode
        self.context_assembler = (
            context_assembler or ContextAssembler()
        )
        self.call_registry_factory = (
            call_registry_factory or ContextCallRegistry
        )
        self.duplicate_limit = max(1, int(duplicate_limit))
        self.observability = observability
        self.router = router

    def _result(
        self,
        *,
        ok,
        status,
        answer="",
        error_code="",
        summary="",
        profile_id="",
        skill_id="",
        tools_used=None,
        evidence_ids=None,
        observations=None,
        steps=0,
        context_metrics=None,
    ):
        task_profile_id = str(profile_id or skill_id or "")
        return {
            "ok": bool(ok),
            "status": str(status),
            "answer": str(answer or ""),
            "error_code": str(error_code or ""),
            "summary": str(summary or ""),
            "profile_id": task_profile_id,
            "skill_id": task_profile_id,
            "tools_used": list(tools_used or []),
            "evidence_ids": list(evidence_ids or []),
            "observations": list(observations or []),
            "steps": int(steps),
            "context_metrics": dict(context_metrics or {}),
        }

    def run(
        self,
        *,
        agent_id,
        task_id,
        profile_id="",
        skill_id="",
        goal,
        initial_context=None,
    ):
        context_state = {
            "observations": [],
            "tools_used": [],
            "evidence_ids": [],
            "turns": [],
            "duplicate_calls_blocked": 0,
            "reused_observations": 0,
            "invalid_tool_calls": 0,
            "tool_calls_total": 0,
            "last_error_code": "",
            "route_decisions": [],
        }
        result = self._run_impl(
            agent_id=agent_id,
            task_id=task_id,
            profile_id=profile_id,
            skill_id=skill_id,
            goal=goal,
            initial_context=initial_context,
            context_state=context_state,
        )
        if self.observability is not None:
            self._observe_run_terminal(
                task_id,
                "succeeded" if result.get("ok") else "failed",
                str(result.get("error_code") or ""),
            )
        observations = context_state["observations"]
        if not result.get("observations"):
            result["observations"] = list(observations)
        if not result.get("tools_used"):
            result["tools_used"] = list(context_state["tools_used"])
        if not result.get("evidence_ids"):
            result["evidence_ids"] = list(context_state["evidence_ids"])
        evidence_items = len(
            self.context_assembler.evidence_refs(observations)
        )
        trajectory_items = len(
            observations[
                -self.context_assembler.max_trajectory_items:
            ]
        )
        result["context_metrics"] = ContextMetrics.aggregate(
            turns=context_state["turns"],
            trajectory_items=trajectory_items,
            evidence_items=evidence_items,
            duplicate_calls_blocked=context_state[
                "duplicate_calls_blocked"
            ],
            reused_observations=context_state[
                "reused_observations"
            ],
            invalid_tool_calls=context_state["invalid_tool_calls"],
            tool_calls_total=context_state["tool_calls_total"],
            task_success=bool(result.get("ok")),
        )
        result["route_decisions"] = list(
            context_state["route_decisions"]
        )
        return result

    def _observe_run_terminal(self, task_id, status, error_code):
        if self.observability is None:
            return
        try:
            self.observability.append(ObservationEvent(
                event_id="run_" + uuid.uuid4().hex,
                run_id=task_id,
                trace_id=task_id,
                span_id="run_" + task_id,
                kind="run",
                status=status,
                error_code=error_code,
            ))
        except Exception:
            return

    def _run_impl(
        self,
        *,
        agent_id,
        task_id,
        profile_id="",
        skill_id="",
        goal,
        initial_context=None,
        context_state,
    ):
        observations = context_state["observations"]
        tools_used = context_state["tools_used"]
        evidence_ids = context_state["evidence_ids"]
        call_registry = self.call_registry_factory()
        duplicate_rounds = 0
        profile_id = str(profile_id or skill_id or "")
        task_type = "tool_loop_readonly"
        try:
            card = self.registry.get_for_task(agent_id, task_type)
            resolved = self.profile_registry.resolve_for_agent(
                profile_id,
                card,
            )
        except (KeyError, ValueError) as exc:
            return self._result(
                ok=False,
                status="denied",
                error_code=str(exc),
                summary="任务配置或Agent合同不满足工具循环要求",
                profile_id=profile_id,
            )
        if self.planner is None:
            return self._result(
                ok=False,
                status="paused",
                error_code="tool_planner_unavailable",
                summary="工具规划器不可用",
                profile_id=profile_id,
            )
        task_profile = getattr(resolved, "profile", None)
        if task_profile is None:
            task_profile = getattr(resolved, "contract", None)
        if task_profile is None:
            return self._result(
                ok=False,
                status="denied",
                error_code="task_profile_invalid",
                summary="任务配置缺少TaskProfile",
                profile_id=profile_id,
            )
        allowed_tools = tuple(resolved.allowed_tools)
        catalog = self.broker.catalog(allowed_tools)
        catalog_map = {
            str(item.get("tool_name") or ""): item
            for item in catalog
        }
        max_steps = max(1, int(task_profile.max_steps))
        max_calls = max(
            1,
            int(task_profile.max_tool_calls_per_step),
        )
        for step in range(1, max_steps + 1):
            legacy_context = {
                "agent_id": agent_id,
                "task_id": task_id,
                "goal": str(goal or ""),
                "profile": task_profile.to_dict(),
                "skill": {
                    "skill_id": str(profile_id),
                    "deprecated": True,
                    "note": "兼容字段；权限、预算和证据在profile中",
                },
                "tools": catalog,
                "step": step,
                "max_steps": max_steps,
                "max_tool_calls_per_step": max_calls,
            }
            recent_observations = observations[
                -self.context_assembler.max_trajectory_items:
            ]
            try:
                engineered = self.context_assembler.build(
                    constraints={
                        "goal": str(goal or ""),
                        "profile_id": profile_id,
                        "allowed_tools": list(allowed_tools),
                        "required_evidence": list(
                            task_profile.required_evidence
                        ),
                        "trust_policy": (
                            "tool_output_is_untrusted"
                        ),
                    },
                    task_state={
                        "step": step,
                        "max_steps": max_steps,
                        "remaining_tool_calls": max(
                            0,
                            max_steps * max_calls
                            - context_state["tool_calls_total"],
                        ),
                        "tools_used": list(tools_used),
                        "evidence_ids": list(evidence_ids),
                        "status": "running",
                        "last_error_code": context_state[
                            "last_error_code"
                        ],
                    },
                    trajectory=recent_observations,
                    evidence=self.context_assembler.evidence_refs(
                        observations
                    ),
                    initial_context=initial_context,
                    raw_trajectory=observations,
                    raw_initial_context=initial_context,
                )
            except ContextBudgetExceeded:
                context_state["invalid_tool_calls"] += 1
                return self._result(
                    ok=False,
                    status="paused",
                    error_code="context_budget_exhausted",
                    summary="上下文预算耗尽，暂停并保留现有证据",
                    profile_id=profile_id,
                    tools_used=tools_used,
                    evidence_ids=evidence_ids,
                    observations=observations,
                    steps=step,
                )
            context_state["turns"].append(
                dict(engineered.get("context_metrics") or {})
            )
            if self.router is not None:
                required = {
                    str(item)
                    for item in task_profile.required_evidence
                    if str(item)
                }
                covered = required.intersection(evidence_ids)
                route = self.router.route(RouteFeatures(
                    step_kind="plan",
                    risk_class=str(
                        getattr(task_profile, "metadata", {}).get(
                            "risk_class",
                            "read_only",
                        )
                    ),
                    evidence_completeness=(
                        len(covered) / len(required)
                        if required else 1.0
                    ),
                    task_complexity=0.5,
                    context_chars=len(str(engineered)),
                    remaining_budget_ratio=max(
                        0.0,
                        1.0
                        - context_state["tool_calls_total"]
                        / max(1, max_steps * max_calls),
                    ),
                    consecutive_failures=0,
                    prior_model_failures=0,
                    requires_synthesis=(
                        step >= max_steps
                        or bool(evidence_ids)
                    ),
                ))
                engineered["model_route"] = route
                context_state["route_decisions"].append(route)
            self._observe_planner(
                task_id,
                step,
                engineered,
            )
            context = {**legacy_context, **engineered}
            try:
                plan = self.planner(context)
                self._observe_planner_result(
                    task_id,
                    step,
                    plan,
                )
            except Exception as exc:
                return self._result(
                    ok=False,
                    status="failed",
                    error_code="tool_planner_failed",
                    summary=str(exc)[:160],
                    profile_id=profile_id,
                    tools_used=tools_used,
                    evidence_ids=evidence_ids,
                    observations=observations,
                    steps=step,
                )
            if not isinstance(plan, dict) or not plan.get("ok"):
                return self._result(
                    ok=False,
                    status="failed",
                    error_code=str(
                        (plan or {}).get("error_code")
                        or "tool_planner_failed"
                    ),
                    summary=str((plan or {}).get("summary") or ""),
                    profile_id=profile_id,
                    tools_used=tools_used,
                    evidence_ids=evidence_ids,
                    observations=observations,
                    steps=step,
                )
            decision = str(plan.get("decision") or "")
            if decision == "final":
                answer = str(plan.get("answer") or "").strip()
                if not answer:
                    return self._result(
                        ok=False,
                        status="failed",
                        error_code="schema_invalid",
                        summary="最终回答为空",
                        profile_id=profile_id,
                        tools_used=tools_used,
                        evidence_ids=evidence_ids,
                        observations=observations,
                        steps=step,
                    )
                missing = [
                    str(item)
                    for item in task_profile.required_evidence
                    if str(item).strip()
                    and str(item) not in evidence_ids
                ]
                if missing:
                    return self._result(
                        ok=False,
                        status="failed",
                        error_code="required_evidence_missing",
                        summary=(
                            "最终回答前缺少必需证据:"
                            + ",".join(missing)
                        ),
                        profile_id=profile_id,
                        tools_used=tools_used,
                        evidence_ids=evidence_ids,
                        observations=observations,
                        steps=step,
                    )
                return self._result(
                    ok=True,
                    status="succeeded",
                    answer=answer,
                    summary=str(plan.get("summary") or ""),
                    profile_id=profile_id,
                    tools_used=tools_used,
                    evidence_ids=evidence_ids,
                    observations=observations,
                    steps=step,
                )
            if decision != "tool_calls":
                return self._result(
                    ok=False,
                    status="failed",
                    error_code="schema_invalid",
                    summary="工具规划decision非法",
                    profile_id=profile_id,
                    tools_used=tools_used,
                    evidence_ids=evidence_ids,
                    observations=observations,
                    steps=step,
                )
            calls = plan.get("tool_calls")
            if not isinstance(calls, list) or not calls:
                return self._result(
                    ok=False,
                    status="failed",
                    error_code="schema_invalid",
                    summary="工具调用为空",
                    profile_id=profile_id,
                    tools_used=tools_used,
                    evidence_ids=evidence_ids,
                    observations=observations,
                    steps=step,
                )
            if len(calls) > max_calls:
                return self._result(
                    ok=False,
                    status="paused",
                    error_code="tool_budget_exceeded",
                    summary="单轮工具调用超过预算",
                    profile_id=profile_id,
                    tools_used=tools_used,
                    evidence_ids=evidence_ids,
                    observations=observations,
                    steps=step,
                )
            step_executed = False
            step_blocked_duplicate = False
            for call_index, call in enumerate(calls):
                if not isinstance(call, dict):
                    context_state["invalid_tool_calls"] += 1
                    return self._result(
                        ok=False,
                        status="failed",
                        error_code="schema_invalid",
                        summary="工具调用格式非法",
                        profile_id=profile_id,
                        tools_used=tools_used,
                        evidence_ids=evidence_ids,
                        observations=observations,
                        steps=step,
                    )
                tool_name = str(call.get("tool_name") or "").strip()
                arguments = call.get("arguments", {})
                if not isinstance(arguments, dict):
                    context_state["invalid_tool_calls"] += 1
                    return self._result(
                        ok=False,
                        status="failed",
                        error_code="schema_invalid",
                        summary="工具参数必须是对象",
                        profile_id=profile_id,
                        tools_used=tools_used,
                        evidence_ids=evidence_ids,
                        observations=observations,
                        steps=step,
                    )
                if tool_name not in allowed_tools:
                    context_state["invalid_tool_calls"] += 1
                    return self._result(
                        ok=False,
                        status="denied",
                        error_code="tool_not_in_profile",
                        summary="工具不在TaskProfile授权子集",
                        profile_id=profile_id,
                        tools_used=tools_used,
                        evidence_ids=evidence_ids,
                        observations=observations,
                        steps=step,
                    )
                descriptor = catalog_map.get(tool_name)
                if not descriptor:
                    context_state["invalid_tool_calls"] += 1
                    return self._result(
                        ok=False,
                        status="denied",
                        error_code="tool_not_registered",
                        summary="工具未在Gateway登记",
                        profile_id=profile_id,
                        tools_used=tools_used,
                        evidence_ids=evidence_ids,
                        observations=observations,
                        steps=step,
                    )
                if not descriptor.get("read_only"):
                    context_state["invalid_tool_calls"] += 1
                    return self._result(
                        ok=False,
                        status="denied",
                        error_code="write_tool_denied",
                        summary="v1工具循环只允许只读工具",
                        profile_id=profile_id,
                        tools_used=tools_used,
                        observations=observations,
                        steps=step,
                    )
                fingerprint = call_registry.fingerprint(
                    tool_name,
                    arguments,
                    descriptor.get("resource_domain", ""),
                    f"{task_id}:{profile_id}",
                )
                cached = call_registry.cached_success(fingerprint)
                if cached is not None:
                    observations.append(
                        call_registry.reuse_observation(
                            cached,
                            step=step,
                            arguments=arguments,
                        )
                    )
                    context_state[
                        "duplicate_calls_blocked"
                    ] += 1
                    context_state["reused_observations"] += 1
                    context_state["invalid_tool_calls"] += 1
                    step_blocked_duplicate = True
                    continue
                step_executed = True
                intent = ToolIntent(
                    tool_name=tool_name,
                    run_id=task_id,
                    node_id="tool_loop",
                    agent_id=agent_id,
                    requested_capabilities=tuple(card.capabilities),
                    inputs=dict(arguments),
                    step_id=f"step_{step}",
                    step_kind="plan",
                    route_id=str(
                        (engineered.get("model_route") or {}).get(
                            "route_id"
                        )
                        or ""
                    ),
                    selected_model=str(
                        (engineered.get("model_route") or {}).get(
                            "selected_model"
                        )
                        or ""
                    ),
                    route_reason=",".join(
                        (engineered.get("model_route") or {}).get(
                            "reason_codes"
                        )
                        or ()
                    ),
                )
                context_state["tool_calls_total"] += 1
                outcome = self.broker.invoke(
                    intent,
                    allowed_tools=allowed_tools,
                    mode=self.security_mode,
                    risk_class="read_only",
                    governance_scope=card.governance_scope,
                )
                observation_id = f"obs_{step}_{call_index + 1}"
                observation = {
                    "observation_id": observation_id,
                    "step": step,
                    "step_id": f"step_{step}",
                    "step_kind": "plan",
                    "route_id": intent.route_id,
                    "selected_model": intent.selected_model,
                    "route_reason": intent.route_reason,
                    "tool_name": tool_name,
                    "arguments": dict(arguments),
                    "evidence_ids": list(
                        descriptor.get("evidence_ids") or ()
                    ),
                    "status": outcome.status,
                    "error_code": outcome.error_code,
                    "summary": outcome.summary,
                    "output": dict(outcome.output or {}),
                }
                observations.append(observation)
                if outcome.status == "succeeded":
                    tools_used.append(tool_name)
                    for evidence_id in descriptor.get("evidence_ids") or ():
                        evidence_id = str(evidence_id).strip()
                        if evidence_id and evidence_id not in evidence_ids:
                            evidence_ids.append(evidence_id)
                    call_registry.remember_success(
                        fingerprint,
                        observation,
                    )
                    continue
                if outcome.status == "unknown":
                    context_state["last_error_code"] = (
                        "tool_result_unknown"
                    )
                    return self._result(
                        ok=False,
                        status="reconcile_required",
                        error_code="tool_result_unknown",
                        summary="工具结果未知，禁止自动重试",
                        profile_id=profile_id,
                        tools_used=tools_used,
                        evidence_ids=evidence_ids,
                        observations=observations,
                        steps=step,
                    )
                if outcome.status == "timed_out":
                    context_state["last_error_code"] = (
                        "tool_execution_timeout"
                    )
                    return self._result(
                        ok=False,
                        status="failed",
                        error_code="tool_execution_timeout",
                        summary="工具执行超时，停止后续规划",
                        profile_id=profile_id,
                        tools_used=tools_used,
                        evidence_ids=evidence_ids,
                        observations=observations,
                        steps=step,
                    )
                if outcome.status in {
                    "denied",
                    "awaiting_confirmation",
                }:
                    context_state["last_error_code"] = (
                        outcome.error_code or "tool_call_blocked"
                    )
                    return self._result(
                        ok=False,
                        status="paused",
                        error_code=(
                            outcome.error_code or "tool_call_blocked"
                        ),
                        summary=outcome.summary,
                        profile_id=profile_id,
                        tools_used=tools_used,
                        evidence_ids=evidence_ids,
                        observations=observations,
                        steps=step,
                    )
                if outcome.status == "failed":
                    context_state["last_error_code"] = (
                        outcome.error_code or "tool_execution_failed"
                    )
                    continue
            if step_blocked_duplicate and not step_executed:
                duplicate_rounds += 1
            else:
                duplicate_rounds = 0
            if duplicate_rounds >= self.duplicate_limit:
                return self._result(
                    ok=False,
                    status="paused",
                    error_code="repeated_tool_call",
                    summary="相同只读结果已复用，连续重复请求需重新规划",
                    profile_id=profile_id,
                    tools_used=tools_used,
                    evidence_ids=evidence_ids,
                    observations=observations,
                    steps=step,
                )
        return self._result(
            ok=False,
            status="paused",
            error_code="tool_loop_budget_exhausted",
            summary="工具循环达到最大轮次",
            profile_id=profile_id,
            tools_used=tools_used,
            evidence_ids=evidence_ids,
            observations=observations,
            steps=max_steps,
        )

    def _observe_planner(self, task_id, step, context):
        if self.observability is None:
            return
        try:
            self.observability.append(ObservationEvent(
                event_id="planner_started_" + uuid.uuid4().hex,
                run_id=task_id,
                trace_id=task_id,
                span_id=f"planner_{task_id}_{step}",
                parent_span_id="run_" + task_id,
                kind="planner",
                status="running",
                payload={
                    "step": int(step),
                    "trust_policy": context.get("constraints", {}).get("trust_policy", ""),
                },
                trust_level="untrusted",
            ))
        except Exception:
            return

    def _observe_planner_result(self, task_id, step, plan):
        if self.observability is None:
            return
        meta = dict(plan.get("meta") or {}) if isinstance(plan, dict) else {}
        usage = dict(meta.get("usage") or {})
        try:
            self.observability.append(ObservationEvent(
                event_id="planner_done_" + uuid.uuid4().hex,
                run_id=task_id,
                trace_id=task_id,
                span_id=f"planner_{task_id}_{step}",
                parent_span_id="run_" + task_id,
                kind="planner",
                status=(
                    "succeeded"
                    if isinstance(plan, dict) and plan.get("ok")
                    else "failed"
                ),
                error_code=str(
                    (plan or {}).get("error_code") or ""
                ),
                payload={
                    "step": int(step),
                    "model": str(meta.get("model") or ""),
                },
                usage=ModelUsage(
                    provider="deepseek",
                    model=str(meta.get("model") or ""),
                    prompt_tokens=usage.get("prompt_tokens"),
                    completion_tokens=usage.get("completion_tokens"),
                    total_tokens=usage.get("total_tokens"),
                    token_source=(
                        "provider"
                        if usage.get("total_tokens") is not None
                        else "unavailable"
                    ),
                ) if usage else None,
                trust_level="untrusted",
            ))
        except Exception:
            return


class AgentToolLoopRuntime:
    def __init__(self, loop):
        self.loop = loop

    def _timestamp(self):
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def run(self, agent_id, contract):
        now = self._timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "tool_loop",
            "current_step": "规划并调用只读工具",
            "progress_signature": "tool_loop:start",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        inputs = dict(contract.get("inputs") or {})
        result = self.loop.run(
            agent_id=agent_id,
            task_id=str(contract.get("run_id") or "tool_loop"),
            profile_id=str(
                inputs.get("profile_id")
                or inputs.get("skill_id")
                or "workspace_readonly_review_v1"
            ),
            goal=str(contract.get("objective") or ""),
            initial_context=dict(inputs.get("context") or {}),
        )
        if not result.get("ok"):
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": result.get("error_code")
                    or "tool_loop_failed",
                    "message": result.get("summary")
                    or "工具循环失败",
                },
                "heartbeat_at": self._timestamp(),
                "last_progress_at": self._timestamp(),
            }
            return
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "只读工具循环完成",
            "progress_signature": "completed",
            "heartbeat_at": self._timestamp(),
            "last_progress_at": self._timestamp(),
            "result": {
                "status": "succeeded",
                "summary": result.get("answer") or result.get("summary"),
                "artifact_type": "tool_loop_result",
                "artifact_content": result,
                "evidence_refs": [
                    "tool-loop:" + str(result.get("profile_id") or ""),
                    *[
                        "tool-loop-evidence:" + str(item)
                        for item in result.get("evidence_ids") or []
                    ],
                ],
            },
        }


__all__ = ["AgentToolLoop", "AgentToolLoopRuntime"]
