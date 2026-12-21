# Normalize logs from any supported shape (JSON array, JSONL, CSV, plain text, gzip of those) into one schema.
# Timestamps -> UTC epoch seconds. Credentials and PII are redacted before anything is stored.
import csv
import gzip
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

MAX_MESSAGE = 4000
MAX_STACK = 16000

SEVERITY_ALIASES = {"warning": "WARN", "warn": "WARN", "err": "ERROR", "error": "ERROR", "fatal": "FATAL", "critical": "CRITICAL",
                    "crit": "CRITICAL", "info": "INFO", "information": "INFO", "debug": "DEBUG", "trace": "DEBUG", "notice": "INFO"}
FIELD_ALIASES = {
    "ts": ["timestamp", "time", "ts", "@timestamp", "datetime", "date", "asctime"],
    "severity": ["level", "severity", "levelname", "log_level", "status"],
    "service": ["service", "service_name", "app", "application", "logger", "component", "name"],
    "message": ["message", "msg", "log", "text", "event"],
    "exception": ["exception", "error", "exc", "err", "error_message"],
    "stack_trace": ["stack_trace", "stacktrace", "stack", "traceback", "exc_info"],
    "request_id": ["request_id", "requestId", "req_id", "x_request_id"],
    "trace_id": ["trace_id", "traceId", "trace", "otelTraceID", "dd.trace_id"],
    "user_id": ["user_id", "userId", "user", "session_id", "sessionId"],
}

REDACTIONS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"(?i)\b(bearer)\s+[a-z0-9._\-]{8,}"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|secret|password|passwd|pwd|token|authorization)(\s*[=:]\s*)([^\s,;\"']+)"), r"\1\2[REDACTED]"),
    (re.compile(r"\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{8,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
]
CARD = re.compile(r"\b\d(?:[ -]?\d){14,15}\b")  # 15-16 digit cards (Amex, Visa, MC); 13-digit epoch ms excluded


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0
TEXT_LINE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?\s*"
    r"(?:\[(?P<sev1>[A-Za-z]+)\]|(?P<sev2>DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|CRITICAL|FATAL)\b)?\s*[:\-]?\s*"
    r"(?:(?P<svc>[\w.\-]+):\s+)?(?P<msg>.*)$")


class ParseReport:
    def __init__(self):
        self.records: List[Dict[str, Any]] = []
        self.rejected: List[Dict[str, Any]] = []
        self.assumptions: set = set()


def redact(text: Optional[str]) -> Optional[str]:
    if not text:
        return text
    for pat, repl in REDACTIONS:
        text = pat.sub(repl, text)
    # card-like numbers only when they pass Luhn, so ids and epoch timestamps survive
    return CARD.sub(lambda m: "[REDACTED_CARD]" if _luhn_ok(re.sub(r"\D", "", m.group())) else m.group(), text)


def parse_timestamp(value: Any, report: Optional[ParseReport] = None) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and re.fullmatch(r"\d{9,16}(\.\d+)?", value)):
        v = float(value)
        if v > 1e14:
            return v / 1e6  # microseconds
        if v > 1e11:
            return v / 1e3  # milliseconds
        return v
    s = str(value).strip().replace(",", ".")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        if report is not None:
            report.assumptions.add("timestamps without a timezone were treated as UTC")
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _pick(d: Dict[str, Any], key: str) -> Any:
    for alias in FIELD_ALIASES[key]:
        if alias in d and d[alias] not in (None, ""):
            return d[alias]
    return None


def normalize(raw: Dict[str, Any], source: str, default_service: str, allow_user_ids: bool, report: ParseReport,
              received_at: float) -> Optional[Dict[str, Any]]:
    msg = _pick(raw, "message")
    if msg is None and _pick(raw, "exception") is None:
        report.rejected.append({"reason": "no message or exception", "record": str(raw)[:200]})
        return None
    ts = parse_timestamp(_pick(raw, "ts"), report)
    if ts is None:
        ts = received_at
        report.assumptions.add("records without a parseable timestamp were stamped with the ingestion time")
    sev_raw = str(_pick(raw, "severity") or "INFO")
    severity = SEVERITY_ALIASES.get(sev_raw.lower(), sev_raw.upper() if sev_raw.upper() in SEVERITY_ALIASES.values() else "INFO")
    if sev_raw.isdigit():  # HTTP status used as level
        severity = "ERROR" if int(sev_raw) >= 500 else ("WARN" if int(sev_raw) >= 400 else "INFO")
    service = str(_pick(raw, "service") or default_service)[:128]
    exc = _pick(raw, "exception")
    stack = _pick(raw, "stack_trace")
    known = {a for aliases in FIELD_ALIASES.values() for a in aliases}
    meta = {k: v for k, v in raw.items() if k not in known}
    rec = {
        "ts": ts, "severity": severity, "service": service,
        "message": redact(str(msg if msg is not None else exc))[:MAX_MESSAGE],
        "exception": redact(str(exc))[:MAX_MESSAGE] if exc is not None else None,
        "stack_trace": redact(str(stack))[:MAX_STACK] if stack is not None else None,
        "request_id": str(_pick(raw, "request_id"))[:128] if _pick(raw, "request_id") else None,
        "trace_id": str(_pick(raw, "trace_id"))[:128] if _pick(raw, "trace_id") else None,
        "user_id": (str(_pick(raw, "user_id"))[:128] if allow_user_ids and _pick(raw, "user_id") else None),
        "source": source,
        "metadata": json.loads(redact(json.dumps(meta, default=str)[:4000]) or "{}") if meta else {},
    }
    rec["fingerprint"] = hashlib.sha256(json.dumps(
        [rec["ts"], rec["service"], rec["severity"], rec["message"], rec["request_id"], rec["trace_id"]]).encode()).hexdigest()
    return rec


def _iter_records(data: bytes, fmt: str, report: ParseReport) -> Iterable[Dict[str, Any]]:
    text = data.decode("utf-8", errors="replace")
    if fmt == "json":
        doc = json.loads(text)
        items = doc if isinstance(doc, list) else doc.get("logs", [doc]) if isinstance(doc, dict) else []
        for it in items:
            if isinstance(it, dict):
                yield it
            else:
                report.rejected.append({"reason": "not an object", "record": str(it)[:200]})
    elif fmt == "jsonl":
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    yield obj
                else:
                    report.rejected.append({"line": n, "reason": "not an object"})
            except json.JSONDecodeError as e:
                report.rejected.append({"line": n, "reason": f"malformed JSON: {e.msg}"})
    elif fmt == "csv":
        yield from csv.DictReader(io.StringIO(text))
    elif fmt == "text":
        current: Optional[Dict[str, Any]] = None
        for line in text.splitlines():
            if not line.strip():
                continue
            if current and (line.startswith((" ", "\t")) or line.startswith("Traceback") or re.match(r"^\w*(Error|Exception)\b", line)):
                current["stack_trace"] = (current.get("stack_trace", "") + "\n" + line).strip()  # continuation of a stack trace
                continue
            m = TEXT_LINE.match(line)
            if current:
                yield current
            current = {"timestamp": m.group("ts"), "level": m.group("sev1") or m.group("sev2"),
                       "service": m.group("svc"), "message": m.group("msg")} if m else {"message": line}
        if current:
            yield current
    else:
        raise ValueError(f"unsupported format '{fmt}'")


def detect_format(filename: str, data: bytes) -> Tuple[str, bytes]:
    name = filename.lower()
    if name.endswith(".gz") or data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
        name = name[:-3] if name.endswith(".gz") else name
    if name.endswith(".jsonl") or name.endswith(".ndjson"):
        return "jsonl", data
    if name.endswith(".json"):
        return "json", data
    if name.endswith(".csv"):
        return "csv", data
    head = data[:200].lstrip()
    if head.startswith(b"["):
        return "json", data
    if head.startswith(b"{"):
        return "jsonl", data
    return "text", data


def parse_logs(data: bytes, fmt: str, source: str, default_service: str, allow_user_ids: bool = False,
               received_at: Optional[float] = None, max_records: int = 50000) -> ParseReport:
    import time
    rep = ParseReport()
    now = received_at or time.time()
    try:
        for raw in _iter_records(data, fmt, rep):
            if len(rep.records) >= max_records:
                rep.rejected.append({"reason": f"truncated after {max_records} records"})
                break
            rec = normalize(raw, source, default_service, allow_user_ids, rep, now)
            if rec:
                rep.records.append(rec)
    except (json.JSONDecodeError, UnicodeDecodeError, csv.Error) as e:
        rep.rejected.append({"reason": f"file could not be parsed as {fmt}: {e}"})
    return rep
