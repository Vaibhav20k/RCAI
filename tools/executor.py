# Reliable tool execution layer: central authorization, timeouts, classified errors, bounded retries
# with exponential backoff + jitter, per-tool circuit breakers, output validation and execution records.
import concurrent.futures
import json
import random
import re
import threading
import time
import uuid
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set

import httpx
from pydantic import BaseModel, Field, ValidationError

from agent.runtime.canonical import canonical_hash
from tools.base import BaseTool, ToolExecutionStatus, ToolPermission, ToolResult


class ErrorClass(str, Enum):
    TIMEOUT = "TIMEOUT"
    CONNECTION_REFUSED = "CONNECTION_REFUSED"
    RATE_LIMITED = "RATE_LIMITED"
    UPSTREAM_5XX = "UPSTREAM_5XX"
    UPSTREAM_4XX = "UPSTREAM_4XX"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    SCHEMA_INVALID = "SCHEMA_INVALID"
    EMPTY_RESULT = "EMPTY_RESULT"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
    INTEGRITY_FAILED = "INTEGRITY_FAILED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    CIRCUIT_OPEN = "CIRCUIT_OPEN"
    NOT_FOUND = "NOT_FOUND"
    INTERNAL = "INTERNAL"


RETRYABLE: Set[ErrorClass] = {
    ErrorClass.TIMEOUT, ErrorClass.CONNECTION_REFUSED, ErrorClass.RATE_LIMITED,
    ErrorClass.UPSTREAM_5XX, ErrorClass.INVALID_RESPONSE, ErrorClass.SOURCE_UNAVAILABLE,
}

# Diagnostic fallbacks: if the primary source is down, ask a different source the same question.
FALLBACK_TOOLS: Dict[str, List[str]] = {
    "query_metrics": ["inspect_service_health", "query_logs"],
    "query_db_metrics": ["query_traces", "query_logs"],
    "inspect_deployment_history": ["compare_versions"],
    "inspect_dependency_health": ["query_traces"],
    "query_traces": ["query_logs"],
}

SECRET_KEY_RE = re.compile(r"(pass|secret|token|key|auth|credential|cookie)", re.I)


class RetryPolicy(BaseModel):
    max_attempts: int = 3
    base_delay_s: float = 0.1
    max_delay_s: float = 2.0
    jitter: float = 0.5  # +/- fraction of the computed delay

    def delay_for(self, attempt: int, rng: random.Random, retry_after: Optional[float] = None) -> float:
        if retry_after is not None:
            return min(retry_after, self.max_delay_s)
        d = min(self.max_delay_s, self.base_delay_s * (2 ** (attempt - 1)))
        return max(0.0, d * (1 + rng.uniform(-self.jitter, self.jitter)))


class ToolAttempt(BaseModel):
    attempt: int
    started_at: float
    duration_ms: float
    outcome: str  # SUCCESS or an ErrorClass
    message: Optional[str] = None


class ToolExecutionRecord(BaseModel):
    execution_id: str
    investigation_id: Optional[str]
    tool_name: str
    input_summary: Dict[str, Any]
    started_at: float
    ended_at: float
    duration_ms: float
    success: bool
    status: str
    error_class: Optional[ErrorClass] = None
    error_message: Optional[str] = None
    retry_count: int = 0
    attempts: List[ToolAttempt] = Field(default_factory=list)
    output_summary: str = ""
    reused_from_previous_run: bool = False
    fallback_for: Optional[str] = None


class ExecutionOutcome(BaseModel):
    result: ToolResult
    record: ToolExecutionRecord


class PermissionDeniedError(Exception):
    pass


class ToolError(Exception):
    """Raised by tools/adapters to report a classified failure explicitly."""

    def __init__(self, error_class: ErrorClass, message: str, retry_after: Optional[float] = None):
        super().__init__(message)
        self.error_class = error_class
        self.retry_after = retry_after


class CircuitBreaker:
    CLOSED, OPEN, HALF_OPEN = "CLOSED", "OPEN", "HALF_OPEN"

    def __init__(self, failure_threshold: int = 3, cooldown_s: float = 30.0, clock: Callable[[], float] = time.monotonic):
        self.failure_threshold = failure_threshold
        self.cooldown_s = cooldown_s
        self._clock = clock
        self.state = self.CLOSED
        self.failures = 0
        self.opened_at = 0.0
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self.state == self.OPEN and self._clock() - self.opened_at >= self.cooldown_s:
                self.state = self.HALF_OPEN  # let exactly one probe through
                return True
            return self.state != self.OPEN

    def on_success(self) -> None:
        with self._lock:
            self.state, self.failures = self.CLOSED, 0

    def on_failure(self) -> None:
        with self._lock:
            self.failures += 1
            if self.state == self.HALF_OPEN or self.failures >= self.failure_threshold:
                self.state, self.opened_at = self.OPEN, self._clock()


def summarize_args(args: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in args.items():
        if SECRET_KEY_RE.search(k):
            out[k] = "***redacted***"
        elif isinstance(v, (int, float, bool)) or v is None:
            out[k] = v
        else:
            s = str(v)
            out[k] = s if len(s) <= 120 else s[:117] + "..."
    return out


def classify_exception(exc: BaseException) -> ToolError:
    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, (concurrent.futures.TimeoutError, TimeoutError, httpx.TimeoutException)):
        return ToolError(ErrorClass.TIMEOUT, f"timed out: {exc}")
    if isinstance(exc, (httpx.ConnectError, ConnectionRefusedError, ConnectionError)):
        return ToolError(ErrorClass.CONNECTION_REFUSED, f"connection failed: {exc}")
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 429:
            ra = exc.response.headers.get("Retry-After")
            return ToolError(ErrorClass.RATE_LIMITED, "HTTP 429 rate limited", float(ra) if ra and ra.isdigit() else None)
        if code >= 500:
            return ToolError(ErrorClass.UPSTREAM_5XX, f"HTTP {code}")
        if code == 404:
            return ToolError(ErrorClass.NOT_FOUND, "HTTP 404")
        return ToolError(ErrorClass.UPSTREAM_4XX, f"HTTP {code}")
    if isinstance(exc, ValidationError):
        return ToolError(ErrorClass.SCHEMA_INVALID, f"schema validation failed: {exc.error_count()} error(s)")
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        return ToolError(ErrorClass.INVALID_RESPONSE, f"malformed response: {exc}")
    return ToolError(ErrorClass.INTERNAL, f"{type(exc).__name__}: {exc}")


def classify_result(result: ToolResult) -> Optional[ToolError]:
    """Maps a tool's own status to an error class. None means a usable result."""
    if result.status == ToolExecutionStatus.SUCCESS:
        if not result.evidence:
            return ToolError(ErrorClass.EMPTY_RESULT, "tool reported success but returned no evidence")
        bad = [e.evidence_id for e in result.evidence if not e.verify_integrity()]
        if bad:
            return ToolError(ErrorClass.INTEGRITY_FAILED, f"evidence hash mismatch: {bad}")
        return None
    msg = result.error_message or result.status.value
    if result.status == ToolExecutionStatus.NO_EVIDENCE_FOUND:
        return ToolError(ErrorClass.EMPTY_RESULT, msg)
    if result.status == ToolExecutionStatus.EVIDENCE_SOURCE_UNAVAILABLE:
        return ToolError(ErrorClass.SOURCE_UNAVAILABLE, msg)
    if result.status == ToolExecutionStatus.PERMISSION_DENIED:
        return ToolError(ErrorClass.PERMISSION_DENIED, msg)
    return ToolError(ErrorClass.INTERNAL, msg)


class ToolExecutor:
    """The only path through which the agent invokes tools."""

    def __init__(self, registry: Any, store: Any = None, retry_policy: Optional[RetryPolicy] = None,
                 breaker_threshold: int = 3, breaker_cooldown_s: float = 30.0, seed: Optional[int] = None,
                 sleep: Callable[[float], None] = time.sleep, on_record: Optional[Callable[[ToolExecutionRecord], None]] = None):
        self.registry = registry
        self.store = store
        self.retry_policy = retry_policy or RetryPolicy()
        self._breaker_threshold = breaker_threshold
        self._breaker_cooldown = breaker_cooldown_s
        self._breakers: Dict[str, CircuitBreaker] = {}
        self._rng = random.Random(seed)
        self._sleep = sleep
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="rcai-tool")
        self._on_record = on_record

    def breaker(self, tool_name: str) -> CircuitBreaker:
        if tool_name not in self._breakers:
            self._breakers[tool_name] = CircuitBreaker(self._breaker_threshold, self._breaker_cooldown)
        return self._breakers[tool_name]

    def breaker_states(self) -> Dict[str, str]:
        return {k: b.state for k, b in self._breakers.items()}

    @staticmethod
    def authorize(tool: BaseTool, allowed: Set[ToolPermission]) -> None:
        if tool.permission_level == ToolPermission.FORBIDDEN:
            raise PermissionDeniedError(f"tool '{tool.name}' is FORBIDDEN")
        if tool.permission_level not in allowed:
            raise PermissionDeniedError(
                f"tool '{tool.name}' requires {tool.permission_level.value}; caller allowed {sorted(p.value for p in allowed)}")

    def execute(self, tool_name: str, args: Dict[str, Any], investigation_id: Optional[str] = None,
                idempotency_key: Optional[str] = None,
                allowed_permissions: Optional[Set[ToolPermission]] = None,
                fallback_for: Optional[str] = None) -> ExecutionOutcome:
        allowed = allowed_permissions or {ToolPermission.READ_ONLY}
        execution_id = f"exe_{uuid.uuid4().hex[:12]}"
        started = time.time()
        summary = summarize_args(args)

        def finish(result: ToolResult, err: Optional[ToolError], attempts: List[ToolAttempt], reused: bool = False) -> ExecutionOutcome:
            ended = time.time()
            rec = ToolExecutionRecord(
                execution_id=execution_id, investigation_id=investigation_id, tool_name=tool_name, input_summary=summary,
                started_at=started, ended_at=ended, duration_ms=round((ended - started) * 1000, 2),
                success=err is None, status=result.status.value, error_class=err.error_class if err else None,
                error_message=str(err) if err else None, retry_count=max(0, len(attempts) - 1), attempts=attempts,
                output_summary=_summarize_output(result), reused_from_previous_run=reused, fallback_for=fallback_for)
            if self.store is not None and not reused:
                self.store.finish_execution(execution_id, rec.status, rec.error_class.value if rec.error_class else None,
                                            len(attempts), rec.duration_ms, rec.output_summary,
                                            result.model_dump(mode="json") if err is None else None)
            if self._on_record:
                self._on_record(rec)
            return ExecutionOutcome(result=result, record=rec)

        # Resume safety: a completed call with the same idempotency key is replayed, not re-run.
        if self.store is not None and idempotency_key:
            prev = self.store.find_execution(idempotency_key)
            if prev and prev["status"] == ToolExecutionStatus.SUCCESS.value and prev["result_json"]:
                return finish(ToolResult.model_validate(json.loads(prev["result_json"])), None, [], reused=True)
            if prev:  # an unfinished or failed earlier attempt: re-run under a fresh key suffix
                idempotency_key = f"{idempotency_key}#retry-{uuid.uuid4().hex[:6]}"

        tool = self.registry.get_tool(tool_name)
        if tool is None:
            err = ToolError(ErrorClass.NOT_FOUND, f"unknown tool '{tool_name}'")
            return self._denied_or_missing(tool_name, err, investigation_id, idempotency_key, summary, execution_id, finish)
        try:
            self.authorize(tool, allowed)
        except PermissionDeniedError as e:
            err = ToolError(ErrorClass.PERMISSION_DENIED, str(e))
            return self._denied_or_missing(tool_name, err, investigation_id, idempotency_key, summary, execution_id, finish)

        if self.store is not None:
            self.store.start_execution(execution_id, investigation_id, idempotency_key, tool_name, json.dumps(summary))

        breaker = self.breaker(tool_name)
        # Never blindly retry side-effecting tools: we may not know whether the first call took effect.
        max_attempts = self.retry_policy.max_attempts if tool.permission_level == ToolPermission.READ_ONLY else 1
        attempts: List[ToolAttempt] = []
        last_err: Optional[ToolError] = None
        last_result: Optional[ToolResult] = None
        for attempt in range(1, max_attempts + 1):
            if not breaker.allow():
                last_err = ToolError(ErrorClass.CIRCUIT_OPEN, f"circuit open for '{tool_name}' after repeated failures")
                attempts.append(ToolAttempt(attempt=attempt, started_at=time.time(), duration_ms=0.0,
                                            outcome=ErrorClass.CIRCUIT_OPEN.value, message=str(last_err)))
                break
            t0 = time.time()
            try:
                fut = self._pool.submit(tool.execute, **args)
                # shortcut: a timed-out call's thread keeps running (Python cannot kill threads); move I/O tools to async clients if this matters
                raw = fut.result(timeout=tool.timeout_seconds)
                result = raw if isinstance(raw, ToolResult) else ToolResult.model_validate(raw)
                err = classify_result(result)
            except BaseException as exc:  # noqa: BLE001 - classified and recorded, never swallowed
                result, err = None, classify_exception(exc)
            dur = round((time.time() - t0) * 1000, 2)
            attempts.append(ToolAttempt(attempt=attempt, started_at=t0, duration_ms=dur,
                                        outcome="SUCCESS" if err is None else err.error_class.value,
                                        message=None if err is None else str(err)))
            last_result, last_err = result, err
            if err is None:
                breaker.on_success()
                break
            if err.error_class == ErrorClass.EMPTY_RESULT:
                breaker.on_success()  # the source answered; "nothing found" is information, not an outage
                break
            breaker.on_failure()
            if err.error_class not in RETRYABLE or attempt == max_attempts:
                break
            self._sleep(self.retry_policy.delay_for(attempt, self._rng, err.retry_after))

        if last_result is None or last_err is not None and last_err.error_class != ErrorClass.EMPTY_RESULT:
            status = ToolExecutionStatus.NO_EVIDENCE_FOUND if last_err and last_err.error_class == ErrorClass.EMPTY_RESULT \
                else ToolExecutionStatus.EVIDENCE_SOURCE_UNAVAILABLE
            last_result = ToolResult(tool_name=tool_name, status=status, error_message=str(last_err) if last_err else None,
                                     evidence=[])
        return finish(last_result, last_err, attempts)

    def _denied_or_missing(self, tool_name, err, investigation_id, idempotency_key, summary, execution_id, finish):
        if self.store is not None:
            self.store.start_execution(execution_id, investigation_id, idempotency_key, tool_name, json.dumps(summary))
        status = ToolExecutionStatus.PERMISSION_DENIED if err.error_class == ErrorClass.PERMISSION_DENIED else ToolExecutionStatus.ERROR
        res = ToolResult(tool_name=tool_name, status=status, error_message=str(err))
        return finish(res, err, [ToolAttempt(attempt=1, started_at=time.time(), duration_ms=0.0, outcome=err.error_class.value,
                                             message=str(err))])


def _summarize_output(result: ToolResult) -> str:
    if result.evidence:
        return "; ".join(e.summary for e in result.evidence[:3])[:300]
    return (result.error_message or result.status.value)[:300]


def idempotency_key_for(investigation_id: str, step: int, tool_name: str, args: Dict[str, Any]) -> str:
    return f"{investigation_id}:{step}:{tool_name}:{canonical_hash(args)[:16]}"
