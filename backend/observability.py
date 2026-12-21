# Structured logging with correlation ids, and RCAI's own Prometheus metrics (separate registry from
# the simulated services so the two never mix).
import contextvars
import json
import logging
import re
import time
from typing import Optional

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

request_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("request_id", default=None)
investigation_id_var: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("investigation_id", default=None)

_SECRETISH = re.compile(r"(?i)(authorization|api[_-]?key|token|secret|password)(\"?\s*[:=]\s*\"?)([^\s\",]+)")


def redact(text: str) -> str:
    return _SECRETISH.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        doc = {"ts": round(record.created, 3), "level": record.levelname, "logger": record.name,
               "msg": redact(record.getMessage())}
        rid, iid = request_id_var.get(), investigation_id_var.get()
        if rid:
            doc["request_id"] = rid
        if iid:
            doc["investigation_id"] = iid
        if record.exc_info:
            doc["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(doc)


def configure_logging(fmt: str = "json") -> None:
    root = logging.getLogger("rcai")
    if getattr(root, "_rcai_configured", False):
        return
    h = logging.StreamHandler()
    h.setFormatter(JsonFormatter() if fmt == "json" else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(h)
    root.setLevel(logging.INFO)
    root.propagate = False
    root._rcai_configured = True


REGISTRY = CollectorRegistry()
HTTP_REQUESTS = Counter("rcai_http_requests_total", "API requests", ["method", "route", "status"], registry=REGISTRY)
TOOL_EXECUTIONS = Counter("rcai_tool_executions_total", "Tool executions", ["tool", "outcome"], registry=REGISTRY)
TOOL_RETRIES = Counter("rcai_tool_retries_total", "Tool retry attempts", ["tool"], registry=REGISTRY)
TOOL_DURATION = Histogram("rcai_tool_duration_seconds", "Tool execution wall time incl. retries", ["tool"], registry=REGISTRY)
ACTIVE_INVESTIGATIONS = Gauge("rcai_active_investigations", "Investigations not yet terminal", registry=REGISTRY)


def record_tool_execution(rec) -> None:
    TOOL_EXECUTIONS.labels(rec.tool_name, "success" if rec.success else (rec.error_class.value if rec.error_class else "error")).inc()
    if rec.retry_count:
        TOOL_RETRIES.labels(rec.tool_name).inc(rec.retry_count)
    TOOL_DURATION.labels(rec.tool_name).observe(rec.duration_ms / 1000.0)
    logging.getLogger("rcai.tools").info(
        "tool=%s execution=%s success=%s error=%s retries=%d duration_ms=%.1f",
        rec.tool_name, rec.execution_id, rec.success, rec.error_class.value if rec.error_class else None,
        rec.retry_count, rec.duration_ms)


def now() -> float:
    return time.time()
