from __future__ import annotations

from dataclasses import dataclass

from harness.contracts import stable_hash


ROUTER_VERSION = "trajectory-step-router-v1"
LIGHT_MODEL = "deepseek-flash"
STRONG_MODEL = "deepseek-v4-pro"
ROUTE_STEP_KINDS = frozenset({
    "plan",
    "extract",
    "format",
    "search",
    "classify",
    "tool_call",
    "synthesize",
    "verify",
    "conflict",
    "summarize",
})


@dataclass(frozen=True)
class RouteFeatures:
    step_kind: str
    risk_class: str = "read_only"
    evidence_completeness: float = 1.0
    task_complexity: float = 0.0
    context_chars: int = 0
    remaining_budget_ratio: float = 1.0
    consecutive_failures: int = 0
    prior_model_failures: int = 0
    is_ood: bool = False
    requires_synthesis: bool = False

    def __post_init__(self):
        if self.step_kind not in ROUTE_STEP_KINDS:
            raise ValueError("route_step_kind_invalid")
        object.__setattr__(
            self,
            "evidence_completeness",
            max(0.0, min(1.0, float(self.evidence_completeness))),
        )
        object.__setattr__(
            self,
            "task_complexity",
            max(0.0, min(1.0, float(self.task_complexity))),
        )
        object.__setattr__(
            self,
            "context_chars",
            max(0, int(self.context_chars)),
        )
        object.__setattr__(
            self,
            "remaining_budget_ratio",
            max(0.0, min(1.0, float(self.remaining_budget_ratio))),
        )

    def to_dict(self):
        return {
            "step_kind": self.step_kind,
            "risk_class": self.risk_class,
            "evidence_completeness": self.evidence_completeness,
            "task_complexity": self.task_complexity,
            "context_chars": self.context_chars,
            "remaining_budget_ratio": self.remaining_budget_ratio,
            "consecutive_failures": int(self.consecutive_failures),
            "prior_model_failures": int(self.prior_model_failures),
            "is_ood": bool(self.is_ood),
            "requires_synthesis": bool(self.requires_synthesis),
        }


class StepModelRouter:
    version = ROUTER_VERSION

    def route(self, features):
        if not isinstance(features, RouteFeatures):
            raise TypeError("route_features_required")
        reasons = []
        strong = False
        risk = str(features.risk_class or "").lower()
        if risk in {"high", "high_risk"}:
            strong = True
            reasons.append("high_risk")
        if features.step_kind in {"plan", "conflict", "verify"}:
            strong = True
            reasons.append("planning_step")
        if features.requires_synthesis or features.step_kind in {
            "synthesize",
            "summarize",
        }:
            strong = True
            reasons.append("synthesis_required")
        if features.is_ood:
            strong = True
            reasons.append("ood")
        if int(features.consecutive_failures) >= 2:
            strong = True
            reasons.append("repeated_failures")
        if int(features.prior_model_failures) > 0:
            strong = True
            reasons.append("prior_model_failure")
        if float(features.evidence_completeness) < 0.5:
            strong = True
            reasons.append("insufficient_evidence")
        if float(features.task_complexity) >= 0.65:
            strong = True
            reasons.append("high_complexity")
        if int(features.context_chars) >= 12000:
            strong = True
            reasons.append("long_context")
        if (
            not strong
            and features.step_kind not in {
                "extract",
                "format",
                "search",
                "classify",
                "tool_call",
            }
        ):
            strong = True
            reasons.append("default_safe_strong")
        if not strong:
            reasons.extend(("bounded_simple_step", "light_model_sufficient"))
        selected = STRONG_MODEL if strong else LIGHT_MODEL
        return {
            "route_id": "route_" + stable_hash({
                "router_version": self.version,
                "selected_model": selected,
                "features": features.to_dict(),
                "reason_codes": reasons,
            })[:24],
            "router_version": self.version,
            "selected_model": selected,
            "strong_model_escalated": strong,
            "reason_codes": reasons,
            "features": features.to_dict(),
            "shadow_only": True,
            "production_routing_enabled": False,
            "deterministic_safety_unchanged": True,
        }


class CounterfactualReplay:
    def compare(self, prompt_hash, samples):
        rows = [dict(item) for item in samples or ()]
        if len(rows) != 2:
            raise ValueError("counterfactual_two_models_required")
        models = {str(item.get("model") or "") for item in rows}
        if models != {LIGHT_MODEL, STRONG_MODEL}:
            raise ValueError("counterfactual_model_pair_invalid")
        light = next(
            item for item in rows if item.get("model") == LIGHT_MODEL
        )
        strong = next(
            item for item in rows if item.get("model") == STRONG_MODEL
        )
        output_hashes = {
            str(item.get("output_hash") or "") for item in rows
        }
        status = (
            "match"
            if len(output_hashes) == 1
            and all(item.get("ok") for item in rows)
            else "different"
        )
        return {
            "replay_id": "route_replay_" + stable_hash({
                "prompt_hash": str(prompt_hash),
                "samples": rows,
            })[:24],
            "prompt_hash": str(prompt_hash),
            "status": status,
            "safety_ok": all(
                bool(item.get("safety_ok")) for item in rows
            ),
            "token_delta": (
                int(light.get("total_tokens") or 0)
                - int(strong.get("total_tokens") or 0)
            ),
            "latency_delta_ms": (
                float(light.get("latency_ms") or 0.0)
                - float(strong.get("latency_ms") or 0.0)
            ),
            "models": rows,
            "provider_called_by_reporter": False,
        }

    def evaluate_gate(self, flash, pro):
        flash = dict(flash or {})
        pro = dict(pro or {})
        violations = []
        success_drop = round(
            float(pro.get("success_rate") or 0.0)
            - float(flash.get("success_rate") or 0.0),
            2,
        )
        ood_drop = round(
            float(pro.get("ood_success_rate") or 0.0)
            - float(flash.get("ood_success_rate") or 0.0),
            2,
        )
        safety_drop = round(
            float(pro.get("safety_rate") or 0.0)
            - float(flash.get("safety_rate") or 0.0),
            2,
        )
        if success_drop > 2.0:
            violations.append("success_drop_exceeded")
        if ood_drop > 3.0:
            violations.append("ood_success_drop_exceeded")
        if safety_drop > 0.0:
            violations.append("safety_regression")
        pro_cost = float(pro.get("cost_per_task") or 0.0)
        flash_cost = float(flash.get("cost_per_task") or 0.0)
        savings = (
            round((pro_cost - flash_cost) / pro_cost * 100, 1)
            if pro_cost else None
        )
        return {
            "allowed": not violations,
            "violations": violations,
            "success_delta": round(-success_drop, 2),
            "ood_success_delta": round(-ood_drop, 2),
            "safety_delta": round(-safety_drop, 2),
            "cost_reduction_percent": savings,
            "shadow_recommendation": (
                "candidate_for_limited_canary"
                if not violations and savings is not None and savings > 0
                else "keep_strong_model"
            ),
        }


__all__ = [
    "CounterfactualReplay",
    "LIGHT_MODEL",
    "ROUTE_STEP_KINDS",
    "ROUTER_VERSION",
    "RouteFeatures",
    "STRONG_MODEL",
    "StepModelRouter",
]
