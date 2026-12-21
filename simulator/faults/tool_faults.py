# Tool-level fault injection for reliability evaluation: wraps a real tool and makes it fail the way
# real integrations fail (timeouts, 5xx, 429, garbage payloads, outages mid-investigation).
import json
import threading
import time
from typing import Any

import httpx
from pydantic import PrivateAttr

from tools.base import BaseTool, ToolExecutionStatus, ToolResult


def _http_error(code: int, headers: dict = None) -> httpx.HTTPStatusError:
    req = httpx.Request("GET", "http://simulated-integration/")
    return httpx.HTTPStatusError(f"HTTP {code}", request=req, response=httpx.Response(code, headers=headers or {}, request=req))


class FaultyTool(BaseTool):
    _inner: Any = PrivateAttr()
    _mode: str = PrivateAttr()
    _count: int = PrivateAttr(default=1)
    _calls: int = PrivateAttr(default=0)
    _lock: Any = PrivateAttr()

    def __init__(self, inner: BaseTool, mode: str, count: int = 1, timeout_seconds: float = 0.3):
        super().__init__(name=inner.name, description=inner.description, permission_level=inner.permission_level,
                         timeout_seconds=timeout_seconds if mode == "timeout" else inner.timeout_seconds,
                         cost_estimate=inner.cost_estimate)
        self._inner, self._mode, self._count = inner, mode, count
        self._lock = threading.Lock()

    @property
    def calls(self) -> int:
        return self._calls

    def execute(self, **kwargs) -> ToolResult:
        with self._lock:
            self._calls += 1
            n = self._calls
        m = self._mode
        if m == "flaky":
            if n <= self._count:
                raise _http_error(503)
            return self._inner.execute(**kwargs)
        if m == "unavailable_after":
            if n > self._count:
                raise httpx.ConnectError("connection refused: integration went away")
            return self._inner.execute(**kwargs)
        if m == "timeout":
            time.sleep(self.timeout_seconds + 0.4)
            return self._inner.execute(**kwargs)
        if m == "http_500":
            raise _http_error(500)
        if m == "rate_limit":
            raise _http_error(429, {"Retry-After": "0"})
        if m == "malformed_json":
            return json.loads("{'not': valid json")  # raises JSONDecodeError, like a truncated upstream body
        if m == "schema_invalid":
            return {"tool_name": self.name, "status": "WHATEVER", "evidence": "not-a-list"}
        if m == "empty":
            return ToolResult(tool_name=self.name, status=ToolExecutionStatus.SUCCESS, evidence=[])
        if m == "unavailable":
            raise httpx.ConnectError("connection refused")
        raise ValueError(f"unknown tool fault mode {m}")
