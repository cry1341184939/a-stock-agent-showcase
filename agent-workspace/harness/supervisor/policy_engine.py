from __future__ import annotations

from datetime import datetime

from .capabilities import (
    HIGH_RISK_CAPABILITIES,
    READ_ONLY_CAPABILITIES,
    SANDBOX_CAPABILITIES,
    grant_satisfied,
)
from .security_models import PolicyDecision


def _parse_time(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return parsed


class PolicyEngine:
    def evaluate(self, request, approval=None):
        requested = tuple(request.requested_capabilities or ())
        if not requested:
            return self._deny("capability_required", "请求未声明能力")
        names = {item.capability for item in requested}
        if request.mode not in {"off", "shadow", "enforce"}:
            return self._deny("mode_invalid", "安全模式非法")
        if request.dry_run:
            return PolicyDecision(
                "dry_run_only",
                "dry_run_requested",
                "本次仅生成 dry-run 结果",
                request.tool_name,
            )
        read_only = names.issubset(READ_ONLY_CAPABILITIES)
        if not read_only and request.mode == "shadow":
            return PolicyDecision(
                "dry_run_only",
                "shadow_side_effect_blocked",
                "shadow模式只记录候选副作用，不执行真实写入",
                request.tool_name,
            )
        if request.mode == "off" and not read_only:
            return self._deny(
                "security_mode_off_side_effect",
                "安全模式关闭时禁止副作用",
            )
        risk = self._risk_category(request.risk_class)
        if names & HIGH_RISK_CAPABILITIES:
            if risk != "high":
                return self._deny(
                    "risk_class_mismatch",
                    "高风险能力必须声明high风险级别",
                )
            return self._high_risk(request, requested, approval)
        if read_only:
            return PolicyDecision(
                "allow",
                "read_only_allowed",
                "只读操作允许执行",
                request.tool_name,
            )
        if names.issubset(SANDBOX_CAPABILITIES):
            if risk != "sandbox":
                return self._deny(
                    "risk_class_mismatch",
                    "沙箱能力必须声明sandbox风险级别",
                )
            return PolicyDecision(
                "allow",
                "sandbox_allowed",
                "沙箱或候选写入允许执行",
                request.tool_name,
            )
        return self._deny(
            "capability_classification_invalid",
            "能力与风险级别无法安全分类",
        )

    @staticmethod
    def _risk_category(value):
        text = str(value or "").strip().lower()
        if text in {"read_only", "readonly", "read"}:
            return "read_only"
        if "sandbox" in text:
            return "sandbox"
        if text in {"high", "high_risk"}:
            return "high"
        return "unknown"

    def _high_risk(self, request, requested, approval):
        if not request.plan_hash:
            return self._deny("plan_hash_required", "高风险动作缺少计划哈希")
        if approval is None or approval.status != "confirmed":
            return PolicyDecision(
                "require_user_confirmation",
                "approval_required",
                "高风险动作需要用户精确确认",
                request.tool_name,
            )
        if request.approval_id and request.approval_id != approval.approval_id:
            return self._deny("approval_id_mismatch", "确认ID与当前动作不匹配")
        if approval.plan_hash != request.plan_hash:
            return self._deny("approval_plan_mismatch", "确认与当前计划不匹配")
        if (
            request.release_id
            and request.release_id != approval.release_id
        ):
            return self._deny(
                "approval_release_mismatch",
                "确认与当前发布版本不匹配",
            )
        if approval.used_at:
            return self._deny("approval_already_used", "该确认已经使用")
        expires_at = _parse_time(approval.expires_at)
        if expires_at is not None and expires_at <= datetime.now().astimezone():
            return self._deny("approval_expired", "该确认已经过期")
        for item in requested:
            if not any(
                grant_satisfied(item, allowed)
                for allowed in approval.capability_grants
            ):
                return self._deny(
                    "approval_scope_mismatch",
                    "确认范围不覆盖当前动作",
                )
        return PolicyDecision(
            "allow",
            "approved_high_risk",
            "高风险动作已在计划哈希范围内确认",
            request.tool_name,
        )

    def _deny(self, code, text):
        return PolicyDecision("deny", code, text)


__all__ = ["PolicyEngine"]
