from __future__ import annotations

import json
import os
import re
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    Request,
    build_opener,
)


MAX_RESPONSE_BYTES = 8 * 1024 * 1024
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{24,512}$")


class CodingBridgeError(RuntimeError):
    def __init__(self, code, detail=""):
        super().__init__(str(code))
        self.code = str(code)
        self.detail = str(detail or "")


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(
        self,
        req,
        fp,
        code,
        msg,
        headers,
        newurl,
    ):
        return None


def _no_redirect_opener():
    return build_opener(_NoRedirectHandler()).open


class CodingBridgeClient:
    def __init__(
        self,
        *,
        base_url=None,
        token=None,
        opener=None,
        timeout_seconds=900,
    ):
        base_url = str(
            base_url
            or os.environ.get("A_STOCK_CODING_BROKER_URL")
            or "http://127.0.0.1:8766"
        ).strip().rstrip("/")
        parsed = urlsplit(base_url)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise CodingBridgeError("coding_bridge_url_invalid")
        token = str(
            token
            or os.environ.get("A_STOCK_CODING_BRIDGE_TOKEN")
            or ""
        ).strip()
        if not token:
            raise CodingBridgeError("coding_bridge_token_missing")
        if not TOKEN_RE.fullmatch(token):
            raise CodingBridgeError("coding_bridge_token_invalid")
        self.base_url = base_url
        self.token = token
        self.opener = opener or _no_redirect_opener()
        self.timeout_seconds = max(1.0, float(timeout_seconds))

    def execute(self, tool_name, arguments):
        body = json.dumps(
            {
                "tool_name": str(tool_name),
                "arguments": dict(arguments or {}),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        request = Request(
            self.base_url + "/api/internal/coding/tools",
            data=body,
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with self.opener(
                request,
                timeout=self.timeout_seconds,
            ) as response:
                status = int(getattr(response, "status", 0) or 0)
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except Exception as exc:
            raise CodingBridgeError(
                "coding_bridge_request_failed",
                "{}: {}".format(type(exc).__name__, str(exc)[:180]),
            ) from exc
        if status < 200 or status >= 300:
            raise CodingBridgeError(
                "coding_bridge_http_error",
                str(status),
            )
        if len(raw) > MAX_RESPONSE_BYTES:
            raise CodingBridgeError("coding_bridge_response_too_large")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise CodingBridgeError(
                "coding_bridge_response_invalid"
            ) from exc
        if not isinstance(payload, dict):
            raise CodingBridgeError(
                "coding_bridge_response_invalid"
            )
        return payload
