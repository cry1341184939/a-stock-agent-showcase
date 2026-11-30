from __future__ import annotations

from copy import deepcopy

from .contracts import freeze_bundle


class RepairAgentRuntime:
    def __init__(
        self,
        *,
        planner,
        tools,
        knowledge_reader=None,
        max_rounds=8,
        max_calls=40,
    ):
        self.planner = planner
        self.tools = tools
        self.knowledge_reader = knowledge_reader or (lambda incident: {})
        self.max_rounds = max(1, int(max_rounds))
        self.max_calls = max(1, int(max_calls))

    def _allowed_tools(self):
        value = getattr(self.tools, "allowed_tools", ())
        return {str(item) for item in value or ()}

    def _fail(self, error_code, history, detail=""):
        return {
            "status": "failed",
            "error_code": str(error_code),
            "error_message": str(detail or "")[:300],
            "tool_calls": history,
            "artifact_type": "",
            "artifact_content": {},
            "summary": "Repair Agent未生成可执行维修包",
        }

    def _freeze_result(self, bundle_draft, history, summary=""):
        if not isinstance(bundle_draft, dict):
            return self._fail("schema_invalid", history)
        try:
            bundle = freeze_bundle(deepcopy(bundle_draft))
        except Exception as exc:
            return self._fail(
                "bundle_invalid",
                history,
                str(exc),
            )
        return {
            "status": "succeeded",
            "error_code": "",
            "error_message": "",
            "tool_calls": history,
            "artifact_type": "repair_plan",
            "artifact_content": {
                "incident_id": str(bundle.get("incident_id") or ""),
                "bundle": bundle,
                "bundle_sha256": bundle["bundle_sha256"],
                "action_id": bundle["action_id"],
                "tool_calls": history,
                "evidence_refs": [
                    str(item.get("trace_id") or "")
                    for item in history
                    if item.get("trace_id")
                ],
                "plan_hash": bundle["bundle_sha256"],
            },
            "summary": str(summary or "生成冻结维修包").strip()[:200],
        }

    def run(self, incident_context):
        context = dict(incident_context or {})
        incident = dict(context.get("incident") or {})
        context["knowledge_pack"] = self.knowledge_reader(incident)
        context["allowed_tools"] = sorted(self._allowed_tools())
        history = []
        last_result = None
        for round_index in range(1, self.max_rounds + 1):
            try:
                decision = self.planner({
                    **context,
                    "tool_history": deepcopy(history),
                    "round": round_index,
                    "remaining_calls": self.max_calls - len(history),
                })
            except Exception as exc:
                return self._fail(
                    "repair_planner_failed",
                    history,
                    str(exc),
                )
            if not isinstance(decision, dict):
                return self._fail("schema_invalid", history)
            if not decision.get("ok", True):
                return self._fail(
                    str(decision.get("error_code") or "repair_planner_failed"),
                    history,
                    str(decision.get("error_message") or ""),
                )
            action = str(decision.get("decision") or "")
            if action == "bundle":
                return self._freeze_result(
                    decision.get("bundle_draft"),
                    history,
                    str(decision.get("summary") or ""),
                )
            if action == "stop":
                return self._fail("repair_stopped", history)
            if action != "continue":
                return self._fail("schema_invalid", history)
            tool_calls = decision.get("tool_calls") or []
            if not isinstance(tool_calls, list) or not tool_calls:
                return self._fail("schema_invalid", history)
            allowed = self._allowed_tools()
            for tool_call in tool_calls:
                if not isinstance(tool_call, dict):
                    return self._fail("schema_invalid", history)
                tool_name = str(tool_call.get("tool_name") or "")
                if tool_name not in allowed:
                    return self._fail("tool_not_allowed", history)
                if len(history) >= self.max_calls:
                    return self._fail(
                        "repair_budget_exhausted",
                        history,
                    )
                try:
                    last_result = self.tools.invoke(tool_call)
                except Exception as exc:
                    last_result = {
                        "tool_name": tool_name,
                        "ok": False,
                        "status": "failed",
                        "error": type(exc).__name__,
                        "output": {"message": str(exc)[:300]},
                    }
                history.append(last_result)
        return self._fail(
            "repair_budget_exhausted",
            history,
            str((last_result or {}).get("error") or ""),
        )


__all__ = ["RepairAgentRuntime"]
