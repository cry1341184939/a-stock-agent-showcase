from __future__ import annotations


def _test_evidence_passed(item):
    if (
        not item.get("ok")
        or str(item.get("status") or "") != "passed"
    ):
        return False
    returncode = item.get("returncode")
    if type(returncode) is not int:
        return False
    expected = item.get("expected_exit_codes")
    if not isinstance(expected, list) or not expected:
        return False
    try:
        return returncode in {
            int(value)
            for value in expected
        }
    except (TypeError, ValueError):
        return False


class HermesCodingReleaseAgent:
    """Single Hermes coding turn bound to one mission-scoped tool session."""

    def __init__(self, *, broker, runner):
        self.broker = broker
        self.runner = runner

    def run(
        self,
        mission,
        prior_observations=None,
        *,
        sandbox=None,
    ):
        mission = dict(mission or {})
        mission_id = str(mission.get("mission_id") or "")
        if not mission_id:
            return {
                "ok": False,
                "status": "failed",
                "error_code": "coding_mission_id_required",
                "summary": "",
                "observations": [],
                "tools_used": [],
                "steps": 0,
                "meta": {},
            }
        if sandbox is None:
            return {
                "ok": False,
                "status": "failed",
                "error_code": "coding_sandbox_unavailable",
                "summary": "",
                "observations": [],
                "tools_used": [],
                "steps": 0,
                "meta": {},
            }
        try:
            started = self.broker.begin(
                mission_id=mission_id,
                sandbox=sandbox,
                allowed_paths=mission.get("allowed_paths") or (),
                test_commands=mission.get("test_commands") or (),
            )
        except Exception as exc:
            return {
                "ok": False,
                "status": "failed",
                "error_code": getattr(
                    exc,
                    "code",
                    "coding_tool_session_failed",
                ),
                "summary": str(exc)[:300],
                "observations": [],
                "tools_used": [],
                "steps": 0,
                "meta": {},
            }
        session = {
            **started,
            "broker": self.broker,
            "prior_observations": list(prior_observations or []),
        }
        ended = {"ok": False, "audit": []}
        try:
            raw_result = dict(
                self.runner(mission, session) or {}
            )
        except Exception as exc:
            raw_result = {
                "ok": False,
                "error_code": "hermes_coding_request_error",
                "summary": "{}: {}".format(
                    type(exc).__name__,
                    str(exc)[:300],
                ),
            }
        finally:
            try:
                ended = self.broker.end(started["token"])
            except Exception as exc:
                if raw_result.get("ok"):
                    raw_result = {
                        "ok": False,
                        "error_code": "coding_tool_session_end_failed",
                        "summary": (
                            type(exc).__name__
                            + ": "
                            + str(exc)[:300]
                        ),
                    }
                ended = {"ok": False, "audit": []}
        audit = list(ended.get("audit") or [])
        summary = str(
            raw_result.get("summary")
            or raw_result.get("answer")
            or ""
        ).strip()
        meta = {
            "kernel": "hermes",
            "model": str(raw_result.get("model") or ""),
            "usage": (
                raw_result.get("usage")
                if isinstance(raw_result.get("usage"), dict)
                else {}
            ),
        }
        if not raw_result.get("ok"):
            return {
                "ok": False,
                "status": "failed",
                "error_code": str(
                    raw_result.get("error_code")
                    or "hermes_coding_failed"
                ),
                "summary": summary,
                "observations": audit,
                "tools_used": [
                    item["tool_name"] for item in audit
                ],
                "steps": 1,
                "meta": meta,
            }
        latest_edit = -1
        for index, item in enumerate(audit):
            if (
                item.get("tool_name") == "coding_apply_edits"
                and item.get("ok")
            ):
                latest_edit = index
        if latest_edit < 0:
            return {
                "ok": False,
                "status": "failed",
                "error_code": "hermes_coding_tool_evidence_incomplete",
                "summary": "Hermes未生成可审计的精确编辑。",
                "observations": audit,
                "tools_used": [
                    item["tool_name"] for item in audit
                ],
                "steps": 1,
                "meta": meta,
            }
        # 只接受最后一次成功编辑之后的登记测试；同一命令一旦失败
        # 即保持失败，后续成功不会清除阻断。
        later_tools = audit[latest_edit + 1:]
        if any(
            item.get("tool_name") == "coding_apply_edits"
            and not item.get("ok")
            for item in later_tools
        ):
            return {
                "ok": False,
                "status": "failed",
                "error_code": "hermes_coding_tool_evidence_incomplete",
                "summary": "最后一次成功编辑后出现失败编辑，必须重新验证。",
                "observations": audit,
                "tools_used": [
                    item["tool_name"] for item in audit
                ],
                "steps": 1,
                "meta": meta,
            }
        test_results = {}
        failed_tests = set()
        invalid_test_evidence = False
        last_test_index = -1
        for index, item in enumerate(later_tools):
            if item.get("tool_name") != "coding_run_tests":
                continue
            command_id = str(
                (item.get("arguments") or {}).get("command_id") or ""
            )
            passed = bool(command_id) and _test_evidence_passed(item)
            if not command_id:
                invalid_test_evidence = True
            else:
                test_results[command_id] = (
                    test_results.get(command_id, True)
                    and passed
                )
                if not passed:
                    failed_tests.add(command_id)
            last_test_index = index
        required_tests = {
            str(item.get("command_id") or "")
            for item in mission.get("test_commands") or []
            if str(item.get("command_id") or "").strip()
        }
        tests_complete = (
            bool(required_tests)
            and not failed_tests
            and not invalid_test_evidence
            and (
            all(
                test_results.get(command_id) is True
                for command_id in required_tests
            )
            )
        )
        collected = (
            last_test_index >= 0
            and any(
                item.get("tool_name") == "coding_collect_diff"
                and item.get("ok")
                for item in later_tools[last_test_index + 1:]
            )
        )
        if not tests_complete or not collected:
            return {
                "ok": False,
                "status": "failed",
                "error_code": "hermes_coding_tool_evidence_incomplete",
                "summary": (
                    "最后一次精确编辑后必须至少运行一次登记测试"
                    "并收集Diff。"
                ),
                "observations": audit,
                "tools_used": [
                    item["tool_name"] for item in audit
                ],
                "steps": 1,
                "meta": meta,
            }
        return {
            "ok": True,
            "status": "finished",
            "summary": summary,
            "observations": audit,
            "tools_used": [
                item["tool_name"] for item in audit
            ],
            "steps": 1,
            "meta": meta,
        }


__all__ = ["HermesCodingReleaseAgent"]
