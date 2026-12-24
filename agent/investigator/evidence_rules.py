# Evidence -> hypothesis assessment rules.
# These rules read only what a tool observed (numbers, log text, deploy timestamps). They contain no
# scenario identifiers, version strings or service-name shortcuts; the eval suite checks that.
import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional

from agent.hypothesis.models import HypothesisCategory as C
from observability.models import NormalizedEvidence

SUPPORT, CONTRADICT = "SUPPORT", "CONTRADICT"

# Generic error-signature families seen in real stacks (SQLAlchemy/psycopg, HTTP clients, OS, brokers).
LOG_SIGNATURES: Dict[C, List[str]] = {
    C.DATABASE: [r"operationalerror", r"queuepool", r"connection pool", r"lock ?timeout", r"locknotavailable",
                 r"deadlock detected", r"statement timeout", r"could not connect to server", r"too many connections",
                 r"replica", r"querycanceled", r"database"],
    C.DEPENDENCY: [r"upstream", r"service unavailable", r"bad gateway", r"circuit breaker", r"readtimeout",
                   r"connection reset by peer", r"gateway timeout", r"partner"],
    C.RESOURCE: [r"memoryerror", r"out of memory", r"oomkilled", r"too many open files", r"emfile",
                 r"thread ?pool", r"workertimeout", r"cpu throttl", r"heap", r"disk i/o"],
    C.QUEUE: [r"consumer lag", r"backlog", r"dead.?letter", r"poison", r"rebalanc", r"queue full", r"consumer"],
    C.DEPLOYMENT: [r"typeerror", r"attributeerror", r"keyerror", r"nullpointer", r"importerror",
                   r"modulenotfound", r"unhandled exception", r"schema mismatch", r"does not exist",
                   r"feature flag", r"config(uration)? (error|invalid|missing)", r"environment variable"],
}
_COMPILED = {cat: [re.compile(p) for p in pats] for cat, pats in LOG_SIGNATURES.items()}

RECENT_DEPLOY_WINDOW_S = 900.0
THRESHOLDS = {
    "cpu_ms_per_request_high": 20.0,
    "cpu_ms_per_request_low": 5.0,
    "db_mean_ms_high": 40.0,
    "db_mean_ms_low": 20.0,
    "dependency_p95_ms_high": 120.0,
    "queue_depth_high": 1000.0,
    "p95_latency_ms_high": 150.0,
    "site_failing_high": 0.05,
    "edge_latency_ms_high": 3000.0,  # whole-page HTTP probe over the internet, not an in-cluster call
}


@dataclass
class Assessment:
    category: C
    effect: str
    weight: float
    evidence_id: str
    rationale: str
    target_service: Optional[str] = None
    fact_key: Optional[str] = None  # same underlying fact seen by two tools must only count once


def classify_log_message(text: str) -> List[C]:
    t = text.lower()
    return [cat for cat, pats in _COMPILED.items() if any(p.search(t) for p in pats)]


def _metric(evidence: List[NormalizedEvidence], name: str) -> Optional[NormalizedEvidence]:
    return next((e for e in evidence if e.data.get("metric") == name), None)


def assess(tool_name: str, evidence: List[NormalizedEvidence], service: str,
           detected_at: Optional[float] = None) -> List[Assessment]:
    if not evidence:
        return []
    out: List[Assessment] = []
    first = evidence[0].evidence_id

    if tool_name == "query_metrics":
        cpu = _metric(evidence, "cpu_ms_per_request")
        p95 = _metric(evidence, "p95_latency_ms")
        if cpu is not None:
            v = float(cpu.data.get("value", 0.0))
            if v >= THRESHOLDS["cpu_ms_per_request_high"]:
                out.append(Assessment(C.RESOURCE, SUPPORT, 0.35, cpu.evidence_id, f"CPU {v:.1f} ms/request is high"))
                if p95 is not None and float(p95.data.get("value", 0)) >= THRESHOLDS["p95_latency_ms_high"]:
                    out.append(Assessment(C.RESOURCE, SUPPORT, 0.2, p95.evidence_id,
                                          f"p95 {float(p95.data['value']):.0f} ms on the same service is consistent with CPU saturation"))
            elif v <= THRESHOLDS["cpu_ms_per_request_low"]:
                out.append(Assessment(C.RESOURCE, CONTRADICT, 0.2, cpu.evidence_id, f"CPU {v:.1f} ms/request is normal"))

    elif tool_name == "query_db_metrics":
        mean = _metric(evidence, "db_query_mean_ms")
        errs = _metric(evidence, "db_error_log_count")
        if mean is not None:
            v = float(mean.data.get("value", 0))
            if v >= THRESHOLDS["db_mean_ms_high"]:
                out.append(Assessment(C.DATABASE, SUPPORT, 0.35, mean.evidence_id, f"DB mean query {v:.1f} ms is high"))
            elif v <= THRESHOLDS["db_mean_ms_low"] and not (errs and float(errs.data.get("value", 0)) > 0):
                out.append(Assessment(C.DATABASE, CONTRADICT, 0.2, mean.evidence_id, f"DB mean query {v:.1f} ms is normal"))
        if errs is not None and float(errs.data.get("value", 0)) > 0:
            out.append(Assessment(C.DATABASE, SUPPORT, 0.25, errs.evidence_id,
                                  f"{int(errs.data['value'])} database error/slow-query log lines"))

    elif tool_name in ("inspect_deployment_history", "compare_versions"):
        ref = detected_at or time.time()
        recent = None
        for e in evidence:
            ts = e.data.get("deployed_at")
            status = str(e.data.get("status", "")).upper()
            if ts is None or status in ("ROLLED_BACK",):
                continue
            if 0 <= ref - float(ts) <= RECENT_DEPLOY_WINDOW_S:
                recent = e
        if recent is not None:
            # timing alone is correlation, so this weight cannot reach the conclusion threshold by itself
            out.append(Assessment(C.DEPLOYMENT, SUPPORT, 0.25, recent.evidence_id,
                                  f"deployment {recent.data.get('version') or recent.data.get('current_version')} landed {int(ref - float(recent.data['deployed_at']))}s before detection",
                                  fact_key=f"deploy:{recent.data.get('service')}:{recent.data.get('version') or recent.data.get('current_version')}:{recent.data.get('deployed_at')}"))
        else:
            out.append(Assessment(C.DEPLOYMENT, CONTRADICT, 0.25, first, f"no deployment in the {int(RECENT_DEPLOY_WINDOW_S)}s before detection",
                                  fact_key="deploy:none-recent"))

    elif tool_name == "inspect_dependency_health":
        def view(e):
            d = e.data.get("data", {}) if isinstance(e.data.get("data"), dict) else {}
            status, p95 = str(d.get("status", "")).upper(), d.get("probe_latency_ms")
            bad = status in ("UNHEALTHY", "DEGRADED", "DOWN") or int(e.data.get("status_code", 200)) >= 500 \
                or (p95 is not None and float(p95) >= THRESHOLDS["dependency_p95_ms_high"])
            return e, d, status, p95, bad
        views = [view(e) for e in evidence if not e.data.get("clue")]
        known = [v for v in views if v[2] != "UNKNOWN"]
        if not known:
            return out
        # one stopped dependency matters more than any number of healthy ones
        e, d, status, p95, unhealthy = max(known, key=lambda v: (v[4], v[2] == "DOWN"))
        dep_svc = d.get("service") or e.data.get("dependency_service")
        if unhealthy and d.get("source") == "prometheus":
            # like a recent release: on its own this weight cannot reach the conclusion threshold
            out.append(Assessment(C.DEPENDENCY, SUPPORT, 0.25, e.evidence_id, f"{e.summary}, and {service} needs it", target_service=dep_svc))
            now, before, limit = d.get("site_failing"), d.get("site_failing_before"), THRESHOLDS["site_failing_high"]
            # being down at the same time is not enough: the failures must also have started after it stopped
            if status == "DOWN" and now is not None and before is not None and now >= limit > before:
                out.append(Assessment(C.DEPENDENCY, SUPPORT, 0.3, e.evidence_id, target_service=dep_svc,
                                      rationale=f"{now:.0%} of requests to {service} fail now; before {dep_svc} stopped it was {before:.0%}"))
        elif unhealthy:
            out.append(Assessment(C.DEPENDENCY, SUPPORT, 0.35, e.evidence_id, f"dependency status {status or e.data.get('status_code')}, p95={p95}",
                                  target_service=dep_svc))
        elif len(known) == len(views):  # "all healthy" only when every one of them could be checked
            out.append(Assessment(C.DEPENDENCY, CONTRADICT, 0.25, e.evidence_id, f"dependency healthy ({status})"))

    elif tool_name == "inspect_service_health":
        for e in evidence:
            if "url" in e.data and "is_up" in e.data:  # external HTTP probe of a registered application
                what = e.data.get("status_code") or e.data.get("error_class") or "no response"
                if not e.data["is_up"]:
                    out.append(Assessment(C.AVAILABILITY, SUPPORT, 0.5, e.evidence_id, f"HTTP probe of {e.data['url']} failed: {what}"))
                elif float(e.data.get("latency_ms") or 0) >= THRESHOLDS["edge_latency_ms_high"]:
                    out.append(Assessment(C.AVAILABILITY, SUPPORT, 0.2, e.evidence_id,
                                          f"HTTP probe answered {what} but took {e.data.get('latency_ms')} ms"))
                else:
                    out.append(Assessment(C.AVAILABILITY, CONTRADICT, 0.3, e.evidence_id,
                                          f"HTTP probe answered {what} in {e.data.get('latency_ms')} ms"))
            depth = e.data.get("queue_depth")
            if depth is None:
                continue
            if float(depth) >= THRESHOLDS["queue_depth_high"]:
                out.append(Assessment(C.QUEUE, SUPPORT, 0.35, e.evidence_id, f"queue depth {depth}"))
            else:
                out.append(Assessment(C.QUEUE, CONTRADICT, 0.2, e.evidence_id, f"queue depth {depth} is normal"))

    elif tool_name == "query_logs":
        errors = [e for e in evidence if str(e.data.get("level", "")).upper() in ("WARN", "WARNING", "ERROR", "CRITICAL", "FATAL")]
        if errors:
            counts: Dict[C, int] = {}
            sample: Dict[C, str] = {}
            for e in errors:
                for cat in classify_log_message(str(e.data.get("message", "")) + " " + str(e.data.get("error", ""))):
                    counts[cat] = counts.get(cat, 0) + 1
                    sample.setdefault(cat, e.evidence_id)
            for cat, n in counts.items():
                share = n / len(errors)
                if share >= 0.3:
                    out.append(Assessment(cat, SUPPORT, round(0.15 + 0.15 * share, 3), sample[cat],
                                          f"{n}/{len(errors)} error logs match {cat.value} signatures"))

    elif tool_name == "query_traces":
        slow = [e for e in evidence if e.data.get("service_name") and e.data.get("service_name") != service]
        if slow:
            worst = max(slow, key=lambda e: float(e.data.get("duration_ms", 0)))
            if float(worst.data.get("duration_ms", 0)) >= THRESHOLDS["dependency_p95_ms_high"]:
                out.append(Assessment(C.DEPENDENCY, SUPPORT, 0.25, worst.evidence_id,
                                      f"slowest span is downstream {worst.data.get('service_name')} ({worst.data.get('duration_ms')}ms)",
                                      target_service=worst.data.get("service_name")))
    return out


# Which hypothesis categories each tool can inform; drives information-gain tool selection.
TOOL_INFORMS: Dict[str, List[C]] = {
    "query_metrics": [C.RESOURCE],
    "query_db_metrics": [C.DATABASE],
    "inspect_deployment_history": [C.DEPLOYMENT],
    "compare_versions": [C.DEPLOYMENT],
    "inspect_dependency_health": [C.DEPENDENCY],
    "inspect_service_health": [C.QUEUE, C.AVAILABILITY],
    "query_logs": [C.DATABASE, C.DEPENDENCY, C.RESOURCE, C.QUEUE, C.DEPLOYMENT],
    "query_traces": [C.DEPENDENCY],
}
