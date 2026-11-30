from __future__ import annotations

import hashlib
import json
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable


def _json_text(value) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _hash(value) -> str:
    return hashlib.sha256(_json_text(value).encode("utf-8")).hexdigest()


def _time_text(value) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.astimezone()
        return value.isoformat(timespec="seconds")
    return str(value or "")


class DeterministicProbe:
    def __init__(
        self,
        *,
        check_id,
        scope,
        collect: Callable[[], dict],
        command_or_query="",
        interval_seconds=30,
        failure_threshold=3,
        failure_window_seconds=90,
        recovery_threshold=2,
        immediate=False,
        check_version="1.0.0",
    ):
        self.check_id = str(check_id)
        self.scope = str(scope)
        self.collect = collect
        self.command_or_query = str(command_or_query or "")
        self.interval_seconds = max(1, int(interval_seconds))
        self.failure_threshold = max(1, int(failure_threshold))
        self.failure_window_seconds = max(
            self.interval_seconds,
            int(failure_window_seconds),
        )
        self.recovery_threshold = max(1, int(recovery_threshold))
        self.immediate = bool(immediate)
        self.check_version = str(check_version)
        self._last_probe_at = None

    def probe(self, now: datetime) -> dict | None:
        current = now.astimezone() if now.tzinfo else now.astimezone()
        if self._last_probe_at is not None:
            elapsed = (current - self._last_probe_at).total_seconds()
            if elapsed < self.interval_seconds:
                return None
        self._last_probe_at = current
        try:
            result = dict(self.collect() or {})
        except Exception as exc:
            result = {
                "ok": False,
                "fact": "探针执行失败",
                "severity": "critical",
                "evidence": {
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:300],
                },
                "failure_code": "probe_exception",
            }
        ok = bool(result.get("ok"))
        status = "ok" if ok else "failed"
        fact = str(
            result.get("fact")
            or ("检查正常" if ok else "检查失败")
        )
        severity = str(
            result.get("severity")
            or ("info" if ok else "warning")
        )
        evidence = dict(result.get("evidence") or {})
        fingerprint_basis = {
            "check_id": self.check_id,
            "scope": self.scope,
            "failure_code": str(
                result.get("failure_code")
                or ("healthy" if ok else "check_failed")
            ),
        }
        incident_fingerprint = _hash(fingerprint_basis)
        observed_at = _time_text(current)
        event_at = _time_text(result.get("event_at") or current)
        valid_until = _time_text(
            current + timedelta(seconds=self.interval_seconds * 2)
        )
        payload = {
            "schema_version": 1,
            "check_id": self.check_id,
            "check_version": self.check_version,
            "scope": self.scope,
            "status": status,
            "fact": fact,
            "severity": severity,
            "event_at": event_at,
            "observed_at": observed_at,
            "valid_until": valid_until,
            "command_or_query": self.command_or_query,
            "evidence": evidence,
            "evidence_sha256": _hash(evidence),
            "incident_fingerprint": incident_fingerprint,
        }
        payload["observation_id"] = (
            "obs_" + _hash(payload)[:32]
        )
        return payload


class HttpJsonProbe(DeterministicProbe):
    def __init__(
        self,
        *,
        check_id,
        scope,
        url,
        expected_field=None,
        timeout_seconds=3,
        **kwargs,
    ):
        self.url = str(url)
        self.expected_field = str(expected_field or "")
        self.timeout_seconds = max(1, int(timeout_seconds))
        super().__init__(
            check_id=check_id,
            scope=scope,
            collect=self._collect,
            command_or_query="GET " + self.url,
            **kwargs,
        )

    def _collect(self):
        try:
            with urllib.request.urlopen(
                self.url,
                timeout=self.timeout_seconds,
            ) as response:
                body = response.read().decode("utf-8", errors="replace")
                status = int(response.status)
        except urllib.error.HTTPError as exc:
            return {
                "ok": False,
                "fact": "HTTP检查失败",
                "severity": "critical",
                "evidence": {"http_status": exc.code},
                "failure_code": "http_error",
            }
        except Exception as exc:
            return {
                "ok": False,
                "fact": "HTTP连接失败",
                "severity": "critical",
                "evidence": {
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:300],
                },
                "failure_code": "connection_error",
            }
        try:
            payload = json.loads(body)
        except Exception:
            payload = {}
        ok = status == 200
        if ok and self.expected_field:
            ok = bool(payload.get(self.expected_field))
        return {
            "ok": ok,
            "fact": "HTTP健康检查正常" if ok else "HTTP健康字段异常",
            "severity": "info" if ok else "critical",
            "evidence": {
                "http_status": status,
                "payload": payload,
            },
            "failure_code": "" if ok else "health_not_ready",
        }


class SqliteIntegrityProbe(DeterministicProbe):
    def __init__(self, *, check_id, scope, db_path, **kwargs):
        self.db_path = Path(db_path).resolve()
        super().__init__(
            check_id=check_id,
            scope=scope,
            collect=self._collect,
            command_or_query="PRAGMA integrity_check",
            immediate=True,
            failure_threshold=1,
            **kwargs,
        )

    def _collect(self):
        if not self.db_path.exists():
            return {
                "ok": False,
                "fact": "数据库文件不存在",
                "severity": "critical",
                "evidence": {"path": str(self.db_path)},
                "failure_code": "database_missing",
            }
        uri = self.db_path.as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=3)
        try:
            integrity = str(
                connection.execute("PRAGMA integrity_check").fetchone()[0]
            )
            quick_check = str(
                connection.execute("PRAGMA quick_check").fetchone()[0]
            )
        finally:
            connection.close()
        ok = integrity == "ok" and quick_check == "ok"
        return {
            "ok": ok,
            "fact": "数据库完整性正常" if ok else "数据库完整性异常",
            "severity": "info" if ok else "critical",
            "evidence": {
                "path": str(self.db_path),
                "integrity": integrity,
                "quick_check": quick_check,
            },
            "failure_code": "" if ok else "database_integrity_failed",
        }


__all__ = [
    "DeterministicProbe",
    "HttpJsonProbe",
    "SqliteIntegrityProbe",
]
