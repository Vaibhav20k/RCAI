import json

import httpx
import pytest

from agent.runtime.store import RCAIStore
from observability.models import EvidenceSource, EvidenceType, NormalizedEvidence
from simulator.faults.tool_faults import FaultyTool
from tools.base import BaseTool, ToolExecutionStatus, ToolPermission, ToolResult
from tools.executor import CircuitBreaker, ErrorClass, RetryPolicy, ToolExecutor
from tools.registry import ToolRegistry


class OkTool(BaseTool):
    name: str = "ok_tool"
    description: str = "returns one evidence item"
    calls: int = 0

    def execute(self, **kw) -> ToolResult:
        self.calls += 1
        ev = NormalizedEvidence.create(EvidenceSource.METRICS, EvidenceType.METRIC_SERIES, "x", {"v": 1}, "q", "c")
        return ToolResult(tool_name=self.name, status=ToolExecutionStatus.SUCCESS, evidence=[ev])


class MutatingTool(OkTool):
    name: str = "mutating_tool"
    permission_level: ToolPermission = ToolPermission.APPROVAL_REQUIRED


def make(tool, store=None, **kw):
    reg = ToolRegistry()
    reg.register_tool(tool)
    sleeps = []
    ex = ToolExecutor(reg, store=store, retry_policy=RetryPolicy(max_attempts=3, base_delay_s=0.01), seed=1,
                      sleep=sleeps.append, **kw)
    return ex, sleeps


@pytest.mark.parametrize("mode,error", [
    ("http_500", ErrorClass.UPSTREAM_5XX), ("rate_limit", ErrorClass.RATE_LIMITED),
    ("malformed_json", ErrorClass.INVALID_RESPONSE), ("schema_invalid", ErrorClass.SCHEMA_INVALID),
    ("unavailable", ErrorClass.CONNECTION_REFUSED), ("empty", ErrorClass.EMPTY_RESULT),
])
def test_errors_are_classified(mode, error):
    ex, _ = make(FaultyTool(OkTool(), mode))
    out = ex.execute("ok_tool", {})
    assert out.record.error_class == error
    assert out.record.success is False


def test_timeout_is_classified_and_retried():
    ex, sleeps = make(FaultyTool(OkTool(), "timeout", timeout_seconds=0.05))
    out = ex.execute("ok_tool", {})
    assert out.record.error_class == ErrorClass.TIMEOUT
    assert len(out.record.attempts) == 3 and len(sleeps) == 2


def test_transient_failure_recovers_with_backoff():
    inner = OkTool()
    ex, sleeps = make(FaultyTool(inner, "flaky", count=2))
    out = ex.execute("ok_tool", {})
    assert out.record.success and out.record.retry_count == 2
    assert sleeps[1] > sleeps[0] * 0.9  # exponential (with jitter)


def test_non_retryable_errors_are_not_retried():
    ex, sleeps = make(FaultyTool(OkTool(), "schema_invalid"))
    out = ex.execute("ok_tool", {})
    assert len(out.record.attempts) == 1 and not sleeps


def test_circuit_breaker_opens_then_half_opens():
    t = [0.0]
    cb = CircuitBreaker(failure_threshold=2, cooldown_s=10, clock=lambda: t[0])
    cb.on_failure(); cb.on_failure()
    assert cb.state == "OPEN" and not cb.allow()
    t[0] = 11
    assert cb.allow() and cb.state == "HALF_OPEN"
    cb.on_failure()
    assert cb.state == "OPEN"


def test_open_circuit_short_circuits_calls():
    ex, _ = make(FaultyTool(OkTool(), "http_500"), breaker_threshold=2)
    ex.execute("ok_tool", {})  # 2 failures inside the first call open the breaker
    out = ex.execute("ok_tool", {})
    assert out.record.error_class == ErrorClass.CIRCUIT_OPEN


def test_side_effecting_tool_denied_for_investigation_and_never_retried():
    tool = MutatingTool()
    ex, _ = make(tool)
    out = ex.execute("mutating_tool", {})
    assert out.result.status == ToolExecutionStatus.PERMISSION_DENIED and tool.calls == 0
    out = ex.execute("mutating_tool", {}, allowed_permissions={ToolPermission.APPROVAL_REQUIRED})
    assert tool.calls == 1


def test_completed_call_is_replayed_not_rerun_after_restart():
    store = RCAIStore(":memory:")
    tool = OkTool()
    ex, _ = make(tool, store=store)
    ex.execute("ok_tool", {"service": "a"}, investigation_id="inv", idempotency_key="inv:1:ok")
    ex2, _ = make(tool, store=store)  # "restarted" executor, same durable store
    out = ex2.execute("ok_tool", {"service": "a"}, investigation_id="inv", idempotency_key="inv:1:ok")
    assert out.record.reused_from_previous_run and tool.calls == 1


def test_secrets_are_redacted_from_records():
    ex, _ = make(OkTool())
    out = ex.execute("ok_tool", {"api_key": "sk-live-123", "service": "a"})
    assert out.record.input_summary["api_key"] == "***redacted***"
    assert "sk-live-123" not in json.dumps(out.record.model_dump(mode="json"))
