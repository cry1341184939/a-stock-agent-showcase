from __future__ import annotations

import hashlib
import json
import secrets
import shlex
import threading
from pathlib import PurePosixPath


CODING_TOOL_NAMES = frozenset({
    "coding_read",
    "coding_search",
    "coding_apply_edits",
    "coding_run_tests",
    "coding_collect_diff",
})
MAX_AUDIT_EVENTS = 200
MAX_DIFF_CHARS = 120000


class CodingToolError(ValueError):
    def __init__(self, code, detail=""):
        super().__init__(str(code))
        self.code = str(code)
        self.detail = str(detail or "")


def _bounded_json(value, limit=8000):
    text = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    if len(text) <= limit:
        return value
    return {
        "truncated": True,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "preview": text[:limit],
    }


def _audit_arguments(tool_name, arguments):
    if not isinstance(arguments, dict):
        return {
            "invalid_arguments_type": type(arguments).__name__,
        }
    if tool_name == "coding_apply_edits":
        edits = []
        for edit in arguments.get("edits") or []:
            if not isinstance(edit, dict):
                continue
            old = str(edit.get("old") or "")
            new = str(edit.get("new") or "")
            edits.append({
                "path": str(edit.get("path") or ""),
                "change_type": str(
                    edit.get("change_type") or "replace"
                ),
                "old_chars": len(old),
                "old_sha256": hashlib.sha256(
                    old.encode("utf-8")
                ).hexdigest(),
                "new_chars": len(new),
                "new_sha256": hashlib.sha256(
                    new.encode("utf-8")
                ).hexdigest(),
            })
        return {
            "edit_count": len(edits),
            "edits": edits,
        }
    if tool_name == "coding_search":
        query = str(arguments.get("query") or "")
        return {
            "query_chars": len(query),
            "query_sha256": hashlib.sha256(
                query.encode("utf-8")
            ).hexdigest(),
            "paths": list(arguments.get("paths") or []),
            "max_results": arguments.get("max_results"),
        }
    if tool_name == "coding_read":
        return {
            "path": str(arguments.get("path") or ""),
            "start_line": arguments.get("start_line"),
            "max_lines": arguments.get("max_lines"),
        }
    if tool_name == "coding_run_tests":
        return {
            "command_id": str(arguments.get("command_id") or ""),
        }
    return {}


def _normalize_relative_path(value):
    text = str(value or "").strip().replace("\\", "/")
    pure = PurePosixPath(text)
    if (
        not text
        or any(
            ord(character) < 32 or ord(character) == 127
            for character in text
        )
        or pure.is_absolute()
        or any(part in {"", ".", ".."} for part in pure.parts)
    ):
        raise CodingToolError("coding_path_invalid")
    return str(pure)


def _path_is_allowed(path, allowed_paths):
    return any(
        path == allowed
        or path.startswith(allowed.rstrip("/") + "/")
        for allowed in allowed_paths
    )


class CodingToolBroker:
    def __init__(self):
        self._lock = threading.RLock()
        self._session = None

    def begin(
        self,
        *,
        mission_id,
        sandbox,
        allowed_paths,
        test_commands,
    ):
        with self._lock:
            if self._session is not None:
                raise CodingToolError("coding_session_busy")
            normalized_paths = tuple(
                _normalize_relative_path(item)
                for item in (allowed_paths or ())
            )
            if not normalized_paths:
                raise CodingToolError("coding_allowed_paths_required")
            commands = {}
            for item in test_commands or ():
                command = dict(item or {})
                command_id = str(command.get("command_id") or "")
                argv = [str(value) for value in command.get("argv") or ()]
                if not command_id or not argv or command_id in commands:
                    raise CodingToolError("coding_test_command_invalid")
                commands[command_id] = {
                    "command_id": command_id,
                    "argv": argv,
                    "cwd": str(command.get("cwd") or "."),
                    "timeout_seconds": max(
                        1,
                        min(
                            int(command.get("timeout_seconds") or 900),
                            1800,
                        ),
                    ),
                    "expected_exit_codes": [
                        int(value)
                        for value in (
                            command.get("expected_exit_codes") or [0]
                        )
                    ],
                }
            token = "coding_" + secrets.token_urlsafe(32)
            self._session = {
                "token": token,
                "mission_id": str(mission_id),
                "sandbox": sandbox,
                "allowed_paths": normalized_paths,
                "test_commands": commands,
                "audit": [],
            }
            return {
                "ok": True,
                "token": token,
                "mission_id": str(mission_id),
                "tools": sorted(CODING_TOOL_NAMES),
            }

    def end(self, token):
        with self._lock:
            session = self._session
            if session is None or session["token"] != str(token):
                return {"ok": True, "audit": []}
            audit = list(session["audit"])
            self._session = None
            return {"ok": True, "audit": audit}

    def audit(self, token):
        with self._lock:
            session = self._session
            if session is None or session["token"] != str(token):
                return []
            return list(session["audit"])

    def execute(self, token, tool_name, arguments):
        with self._lock:
            session = self._session
            if session is None or session["token"] != str(token):
                return {
                    "ok": False,
                    "error": "coding_session_not_found",
                }
            tool_name = str(tool_name or "")
            if tool_name not in CODING_TOOL_NAMES:
                return {
                    "ok": False,
                    "error": "coding_tool_not_allowed",
                }
            if arguments is None:
                normalized_arguments = {}
            elif isinstance(arguments, dict):
                normalized_arguments = dict(arguments)
            else:
                return {
                    "ok": False,
                    "error": "coding_arguments_invalid",
                }
            try:
                result = self._dispatch(
                    session,
                    tool_name,
                    normalized_arguments,
                )
            except CodingToolError as exc:
                result = {
                    "ok": False,
                    "error": exc.code,
                    "detail": exc.detail,
                }
            except Exception as exc:
                result = {
                    "ok": False,
                    "error": type(exc).__name__,
                    "detail": str(exc)[:300],
                }
            audit = {
                "tool_name": tool_name,
                "arguments": _bounded_json(
                    _audit_arguments(
                        tool_name,
                        normalized_arguments,
                    ),
                    2000,
                ),
                "ok": bool(result.get("ok")),
                "error": str(result.get("error") or ""),
                "changed_paths": [
                    str(path)
                    for path in result.get("changed_paths") or []
                    if str(path or "").strip()
                ],
            }
            if tool_name == "coding_apply_edits":
                change_types = sorted({
                    str(
                        (edit or {}).get("change_type")
                        or "replace"
                    )
                    for edit in normalized_arguments.get("edits") or []
                    if isinstance(edit, dict)
                })
                if result.get("ok"):
                    audit["change_types"] = change_types
                else:
                    audit["requested_change_types"] = change_types
            if tool_name == "coding_run_tests":
                audit.update({
                    "status": str(
                        result.get("status") or "failed"
                    ),
                    "returncode": result.get("returncode"),
                    "expected_exit_codes": list(
                        result.get("expected_exit_codes") or []
                    ),
                })
            session["audit"].append(audit)
            del session["audit"][:-MAX_AUDIT_EVENTS]
            return result

    def _require_path(self, session, value):
        path = _normalize_relative_path(value)
        if not _path_is_allowed(path, session["allowed_paths"]):
            raise CodingToolError("coding_path_not_allowed", path)
        return path

    def _dispatch(self, session, tool_name, arguments):
        if tool_name == "coding_read":
            return self._read(session, arguments)
        if tool_name == "coding_search":
            return self._search(session, arguments)
        if tool_name == "coding_apply_edits":
            return self._apply_edits(session, arguments)
        if tool_name == "coding_run_tests":
            return self._run_tests(session, arguments)
        return self._collect_diff(session)

    def _read(self, session, arguments):
        path = self._require_path(session, arguments.get("path"))
        start_line = max(1, int(arguments.get("start_line") or 1))
        max_lines = max(
            1,
            min(int(arguments.get("max_lines") or 400), 900),
        )
        return session["sandbox"].tool(
            session["mission_id"],
            "repo.read",
            {
                "path": path,
                "start_line": start_line,
                "max_lines": max_lines,
            },
            timeout=900,
        )

    def _search(self, session, arguments):
        query = str(arguments.get("query") or "").strip()
        if not query:
            raise CodingToolError("coding_query_required")
        raw_paths = arguments.get("paths") or session["allowed_paths"]
        if not isinstance(raw_paths, (list, tuple)):
            raise CodingToolError("coding_paths_invalid")
        paths = [
            self._require_path(session, item)
            for item in raw_paths
        ]
        max_results = max(
            1,
            min(int(arguments.get("max_results") or 50), 100),
        )
        return session["sandbox"].tool(
            session["mission_id"],
            "repo.search",
            {
                "query": query,
                "paths": paths,
                "max_results": max_results,
            },
            timeout=900,
        )

    def _apply_edits(self, session, arguments):
        edits = arguments.get("edits")
        if not isinstance(edits, list) or not edits or len(edits) > 20:
            raise CodingToolError("coding_edits_required")
        normalized_edits = []
        paths = set()
        for edit in edits:
            if not isinstance(edit, dict):
                raise CodingToolError("coding_edit_invalid")
            path = self._require_path(session, edit.get("path"))
            if path in paths:
                # 同一批内同一文件只允许一个结构化变更；多段修改必须
                # 由调用方先合并成一个 replace，避免写入顺序歧义。
                raise CodingToolError(
                    "coding_edit_path_duplicate",
                    path,
                )
            paths.add(path)
            change_type = str(
                edit.get("change_type") or "replace"
            ).strip().lower()
            if change_type not in {"create", "delete", "replace"}:
                raise CodingToolError(
                    "coding_edit_change_type_invalid",
                    change_type,
                )
            old = edit.get("old")
            new = edit.get("new")
            if change_type == "replace" and (
                not isinstance(old, str) or not old
            ):
                raise CodingToolError("coding_edit_invalid")
            if change_type in {"create", "replace"} and (
                not isinstance(new, str)
            ):
                raise CodingToolError("coding_edit_invalid")
            if (
                change_type == "delete"
                and old is not None
                and not isinstance(old, str)
            ):
                raise CodingToolError("coding_edit_invalid")
            if change_type == "create" and old not in (None, ""):
                raise CodingToolError("coding_edit_invalid")
            if change_type == "delete" and new not in (None, ""):
                raise CodingToolError("coding_edit_invalid")
            if change_type == "delete" and not isinstance(old, str):
                raise CodingToolError("coding_edit_invalid")
            normalized_edits.append({
                "path": path,
                "change_type": change_type,
                **({"old": old} if old is not None else {}),
                **({"new": new} if new is not None else {}),
            })
        return session["sandbox"].tool(
            session["mission_id"],
            "repo.apply_edits",
            {"edits": normalized_edits},
            timeout=900,
        )

    def _run_tests(self, session, arguments):
        command_id = str(arguments.get("command_id") or "")
        command = session["test_commands"].get(command_id)
        if command is None:
            raise CodingToolError(
                "coding_test_command_not_allowed",
                command_id,
            )
        shell = shlex.join(command["argv"])
        if command["cwd"] not in {"", "."}:
            shell = "cd {} && {}".format(
                shlex.quote(command["cwd"]),
                shell,
            )
        result = session["sandbox"].tool(
            session["mission_id"],
            "terminal.run",
            {
                "command": shell,
                "timeout_seconds": command["timeout_seconds"],
            },
            timeout=command["timeout_seconds"],
        )
        result = dict(result or {})
        returncode = result.get("returncode")
        expected = list(command["expected_exit_codes"])
        if returncode is None:
            return {
                **result,
                "ok": False,
                "status": "failed",
                "error": "coding_test_returncode_missing",
                "command_id": command_id,
                "expected_exit_codes": expected,
            }
        try:
            actual_returncode = int(returncode)
        except (TypeError, ValueError):
            return {
                **result,
                "ok": False,
                "status": "failed",
                "error": "coding_test_returncode_invalid",
                "command_id": command_id,
                "expected_exit_codes": expected,
            }
        passed = (
            actual_returncode in expected
        )
        return {
            **result,
            "ok": passed,
            "status": "passed" if passed else "failed",
            "command_id": command_id,
            "expected_exit_codes": expected,
        }

    def _collect_diff(self, session):
        result = dict(
            session["sandbox"].collect(session["mission_id"]) or {}
        )
        diff = str(result.get("diff") or "")
        if len(diff) > MAX_DIFF_CHARS:
            return {
                "ok": False,
                "error": "coding_diff_too_large",
                "characters": len(diff),
                "limit": MAX_DIFF_CHARS,
            }
        return result


__all__ = [
    "CODING_TOOL_NAMES",
    "CodingToolBroker",
    "CodingToolError",
    "MAX_DIFF_CHARS",
]
