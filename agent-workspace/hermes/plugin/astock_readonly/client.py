from __future__ import annotations

import json
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from .contracts import ALLOWED_RESOURCES, DATE_RESOURCES


class AStockAPIError(ValueError):
    def __init__(self, code, detail=""):
        super().__init__(str(detail or code))
        self.code = str(code or "astock_api_error")
        self.detail = str(detail or "")


class AStockReadOnlyClient:
    """通过固定白名单读取 AStock 8765 的只读 API。"""

    def __init__(
        self,
        base_url="http://127.0.0.1:8765",
        *,
        timeout_seconds=10,
        max_response_bytes=2 * 1024 * 1024,
        opener=None,
    ):
        parsed = urlsplit(str(base_url or "").strip())
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username
            or parsed.password
        ):
            raise AStockAPIError(
                "invalid_base_url",
                "AStock API 必须使用本机回环 HTTP 地址",
            )
        self.base_url = "http://{}".format(
            parsed.netloc or "127.0.0.1:8765"
        )
        self.timeout_seconds = max(1.0, float(timeout_seconds))
        self.max_response_bytes = max(
            1024,
            int(max_response_bytes),
        )
        self._opener = opener or urlopen

    def read(self, resource, trade_date=""):
        name = str(resource or "").strip()
        path = ALLOWED_RESOURCES.get(name)
        if not path:
            raise AStockAPIError(
                "resource_not_allowed",
                "不支持的 AStock 只读资源",
            )
        query = {}
        date_text = str(trade_date or "").strip()
        if date_text:
            if name not in DATE_RESOURCES:
                raise AStockAPIError(
                    "trade_date_not_supported",
                    "该资源不接受交易日参数",
                )
            if (
                len(date_text) != 10
                or date_text[4] != "-"
                or date_text[7] != "-"
                or not date_text.replace("-", "").isdigit()
            ):
                raise AStockAPIError(
                    "invalid_trade_date",
                    "交易日格式必须是 YYYY-MM-DD",
                )
            query["date"] = date_text
        url = self.base_url + path
        if query:
            url += "?" + urlencode(query)
        request = Request(
            url,
            method="GET",
            headers={"Accept": "application/json"},
        )
        try:
            response = self._opener(
                request,
                timeout=self.timeout_seconds,
            )
            with response:
                raw = response.read(self.max_response_bytes + 1)
                status = int(getattr(response, "status", 200) or 200)
        except AStockAPIError:
            raise
        except Exception as exc:
            raise AStockAPIError(
                "connection_failed",
                "{}: {}".format(type(exc).__name__, str(exc)[:180]),
            ) from exc
        if len(raw) > self.max_response_bytes:
            raise AStockAPIError(
                "response_too_large",
                "AStock API 返回内容超过安全上限",
            )
        if status < 200 or status >= 300:
            raise AStockAPIError(
                "http_error",
                "AStock API HTTP {}".format(status),
            )
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise AStockAPIError(
                "invalid_json",
                "AStock API 返回不是合法 JSON",
            ) from exc
        if not isinstance(payload, dict):
            raise AStockAPIError(
                "invalid_payload",
                "AStock API 必须返回 JSON 对象",
            )
        return {
            "ok": True,
            "resource": name,
            "source": "astock_readonly",
            "data": payload,
        }
