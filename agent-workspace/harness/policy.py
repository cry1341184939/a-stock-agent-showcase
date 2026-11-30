# -*- coding: utf-8 -*-
"""第一阶段 Policy：未知操作拒绝，通知只允许 dry-run。"""
from __future__ import annotations

import uuid

from . import models


def evaluate(request):
    request = request or {}
    action = str(request.get("action") or "")
    mode = str(request.get("mode") or "")
    if action == "notify_user":
        decision = "dry_run_only"
        reason = "第一阶段通知只允许 dry-run"
    elif mode == "real_write":
        decision = "require_user_confirmation"
        reason = "真实写入需要用户确认"
    elif mode in {"read_only", "dry_run"}:
        decision = "allow"
        reason = "演示范围内的只读或 dry-run 操作"
    else:
        decision = "deny"
        reason = "未知权限请求默认拒绝"
    return models.PolicyDecision(
        decision_id="policy_" + uuid.uuid4().hex,
        decision=decision,
        reason=reason,
        policy_version="harness-policy-v1",
        scope=action or "unknown",
    )


__all__ = ["evaluate"]
