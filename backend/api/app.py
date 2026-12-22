# RCAI API. New clients use /api/v1 (backend/api/v1.py). The unversioned routes below are kept for the
# existing console and scripts; they are thin adapters over the same persistent InvestigationService.
import base64
import hmac
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from agent.runtime.orchestrator import TERMINAL, Phase
from backend.api.v1 import router as v1_router
from backend.config import get_settings
from backend.escalation.dispatcher import global_escalation_dispatcher
from backend.incidents.models import Incident, IncidentStatus
from backend.ingestion.models import AlertIngestionResult, AlertmanagerPayload
from backend.ingestion.normalizer import AlertNormalizer
from backend.observability import ACTIVE_INVESTIGATIONS, HTTP_REQUESTS, REGISTRY, configure_logging, request_id_var
from backend.runtime import get_runtime
from backend.security import require_api_key
from benchmark.scenarios.registry import ALL_SCENARIOS
from discovery.registry import get_current_topology

settings = get_settings()
configure_logging(settings.LOG_FORMAT)
log = logging.getLogger("rcai.api")

app = FastAPI(title="RCAI Investigation API", version="3.0.0",
              description="Persistent, tool-using incident investigation agent. See /docs and docs/API_REFERENCE.md.")
app.include_router(v1_router)
from backend.api.environments import router as env_router  # noqa: E402
app.include_router(env_router)

origins = [o for o in settings.ALLOWED_ORIGINS if o != "*"]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False,
                   allow_methods=["GET", "POST", "PUT"], allow_headers=["Content-Type", "X-API-Key", "Authorization", "Idempotency-Key", "X-Request-ID"])


@app.middleware("http")
async def correlation_middleware(request: Request, call_next):
    rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
    token = request_id_var.set(rid)
    t0 = time.perf_counter()
    try:
        response = await call_next(request)
    finally:
        request_id_var.reset(token)
    route = request.scope.get("route")
    HTTP_REQUESTS.labels(request.method, getattr(route, "path", "unmatched"), str(response.status_code)).inc()
    response.headers["X-Request-ID"] = rid
    if request.url.path.startswith("/api/"):
        log.info("%s %s -> %d in %.1fms", request.method, request.url.path, response.status_code, (time.perf_counter() - t0) * 1000)
    else:
        response.headers.setdefault("Cache-Control", "no-cache")  # browsers revalidate the console files, so updates show at once
    return response


def _envelope_error(request: Request, status: int, code: str, message: Any):
    if request.url.path.startswith("/api/v1"):
        return JSONResponse(status_code=status, content={"data": None, "error": {"code": code, "message": message},
                                                          "meta": {"request_id": request_id_var.get()}})
    return JSONResponse(status_code=status, content={"detail": message})


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    return _envelope_error(request, exc.status_code, f"HTTP_{exc.status_code}", exc.detail)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return _envelope_error(request, 422, "VALIDATION_ERROR", json.loads(json.dumps(exc.errors(), default=str)))


@app.on_event("startup")
def on_startup():
    rt = get_runtime()
    if settings.RCAI_RESUME_ON_STARTUP:
        rt.resume()
    rt.environments.start_scheduler()
    if not settings.RCAI_API_KEY:
        log.warning("RCAI_API_KEY not set: mutating endpoints accept loopback clients only")


@app.get("/metrics")
def metrics():
    counts = get_runtime().store.phase_counts()
    ACTIVE_INVESTIGATIONS.set(sum(v for k, v in counts.items() if k not in {p.value for p in TERMINAL}))
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)


# ------------------------------------------------------------------ legacy routes
incidents_db: Dict[str, Incident] = {}  # legacy view: incidents created through unversioned routes


def _seed() -> Incident:
    rt = get_runtime()
    sc = ALL_SCENARIOS[0]
    rt.scenario_runner.execute_scenario(sc)
    inc = Incident(scenario_id=f"sim_{uuid.uuid4().hex[:6]}", service=sc.service, symptom=sc.symptom_description, severity=sc.severity)
    incidents_db[inc.incident_id] = inc
    rt.store.save_incident(inc.incident_id, inc.to_agent_view().model_dump(mode="json"))
    return inc


seed_inc = _seed()
scenario_runner = get_runtime().scenario_runner  # legacy alias used by older scripts/tests

PHASE_TO_STATUS = {Phase.RESOLVED: IncidentStatus.RESOLVED, Phase.ROLLED_BACK: IncidentStatus.UNRESOLVED,
                   Phase.ESCALATED: IncidentStatus.ESCALATED, Phase.INSUFFICIENT_EVIDENCE: IncidentStatus.ESCALATED,
                   Phase.FAILED: IncidentStatus.ESCALATED, Phase.REJECTED: IncidentStatus.UNRESOLVED,
                   Phase.AWAITING_APPROVAL: IncidentStatus.REMEDIATION_PENDING}


ACTIVE_STATUSES = {IncidentStatus.DETECTED, IncidentStatus.INVESTIGATING, IncidentStatus.ROOT_CAUSE_PROPOSED,
                   IncidentStatus.REMEDIATION_PENDING}


def _sync_status(inc: Incident, rec) -> None:
    if rec is not None and rec.phase in PHASE_TO_STATUS:
        inc.status = PHASE_TO_STATUS[rec.phase]


@app.get("/health")
def health():
    return {"status": "UP", "service": "rcai-investigation-backend", "version": "3.0.0",
            "llm_backend": settings.LLM_BACKEND, "data_source": settings.DATA_SOURCE,
            "remediation_target": settings.REMEDIATION_EXECUTION_TARGET,
            "auto_execution_enabled": settings.AUTO_EXECUTE_ENABLED, "timestamp": time.time()}


@app.get("/api/scenarios")
def list_scenarios():
    # ground truth is intentionally not returned: the console must not be able to show the answer
    return [{"scenario_id": sc.scenario_id, "name": sc.name, "service": sc.service, "symptom": sc.symptom_description,
             "severity": sc.severity.value} for sc in ALL_SCENARIOS]


@app.post("/api/scenarios/inject/{scenario_id}")
def inject_scenario(scenario_id: str, who: str = Depends(require_api_key)):
    sc = next((s for s in ALL_SCENARIOS if s.scenario_id == scenario_id), None)
    if not sc:
        raise HTTPException(status_code=404, detail=f"Scenario {scenario_id} not found")
    rt = get_runtime()
    rt.scenario_runner.execute_scenario(sc)
    inc = Incident(scenario_id=f"sim_{uuid.uuid4().hex[:6]}", service=sc.service, symptom=sc.symptom_description,
                   severity=sc.severity, status=IncidentStatus.DETECTED)
    incidents_db[inc.incident_id] = inc
    rt.store.save_incident(inc.incident_id, inc.to_agent_view().model_dump(mode="json"))
    return {"status": "INJECTED", "scenario_id": sc.scenario_id, "incident": inc.to_agent_view().model_dump(mode="json")}


def _latest_investigation(incident_id: str):
    rows = get_runtime().store.list_investigations(1, 0, incident_id)
    return get_runtime().service.load(rows[0]["investigation_id"]) if rows else None


@app.get("/api/incidents")
def list_incidents():
    out = []
    for inc in incidents_db.values():
        rec = _latest_investigation(inc.incident_id)
        out.append({"incident_id": inc.incident_id, "scenario_id": inc.scenario_id, "service": inc.service,
                    "symptom": inc.symptom, "severity": inc.severity.value,
                    "status": rec.phase.value if rec else inc.status.value, "started_at": inc.started_at,
                    "detected_at": inc.detected_at, "target_mode": inc.target_mode, "data_source": inc.data_source,
                    "has_investigation": rec is not None,
                    "has_remediation": bool(rec and rec.phase in (Phase.RESOLVED, Phase.ROLLED_BACK))})
    return out


def _legacy_payload(rec) -> Dict[str, Any]:
    st = rec.state
    return {
        "investigation_id": rec.investigation_id, "incident_id": rec.incident.incident_id, "phase": rec.phase.value,
        "target_mode": rec.incident.target_mode, "data_source": rec.incident.data_source,
        "is_completed": st.is_completed or rec.phase in TERMINAL, "stop_reason": st.stop_reason,
        "steps_taken": st.current_step, "current_step": st.current_step,
        "hypotheses": [h.model_dump(mode="json") for h in st.hypothesis_set.hypotheses],
        "action_history": [a.model_dump(mode="json") for a in st.action_history],
        "evidence_store": {k: {**v.model_dump(mode="json"), "integrity_verified": v.verify_integrity()} for k, v in st.evidence_store.items()},
        "budget": {"tool_calls_used": st.current_step, "tool_calls_max": st.budget_max_tool_calls,
                   "time_seconds_used": round(st.active_seconds, 2), "time_seconds_max": st.budget_max_seconds},
        "top_hypothesis": st.final_root_cause_hypothesis.model_dump(mode="json") if st.final_root_cause_hypothesis else None,
        "report": rec.report.model_dump(mode="json") if rec.report else None,
        "approval": {"approval_id": rec.approval_id, "action_hash": rec.action_hash} if rec.approval_id else None,
        "missing_information": rec.missing_information, "inferences": rec.inferences,
        "escalation_reason": rec.escalation_reason,
    }


@app.get("/api/incidents/{incident_id}")
def get_incident(incident_id: str):
    inc = incidents_db.get(incident_id)
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found")
    rec = _latest_investigation(incident_id)
    return {"incident": inc.to_agent_view().model_dump(mode="json"),
            "investigation": _legacy_payload(rec) if rec else None,
            "report": rec.report.model_dump(mode="json") if rec and rec.report else None,
            "outcome": rec.outcome if rec and rec.phase in (Phase.RESOLVED, Phase.ROLLED_BACK) else None}


@app.post("/api/investigate/{incident_id}")
def trigger_investigation(incident_id: str, who: str = Depends(require_api_key)):
    """Legacy synchronous run (blocks until diagnosis/approval). Prefer POST /api/v1/investigations."""
    inc = incidents_db.get(incident_id)
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found")
    rt = get_runtime()
    inv_id = rt.service.create(inc)
    rec = rt.service.run(inv_id)
    _sync_status(inc, rec)
    return _legacy_payload(rec)


class RemediationRequest(BaseModel):
    incident_id: str
    approval_id: Optional[str] = None
    action_hash: Optional[str] = None
    approver: str = "console-operator"
    action_type: Optional[str] = None
    target_service: Optional[str] = None
    parameters: Dict[str, Any] = {}
    rationale: str = ""


@app.post("/api/remediate")
def execute_remediation(req: RemediationRequest, who: str = Depends(require_api_key)):
    """Approves the investigation's pending action and runs it. The action executed is always the one the
    agent proposed and the approval hash covers; a caller cannot substitute a different action here."""
    if req.incident_id not in incidents_db:
        raise HTTPException(status_code=404, detail="Incident not found")
    rec = _latest_investigation(req.incident_id)
    if rec is None or rec.phase != Phase.AWAITING_APPROVAL:
        return JSONResponse(status_code=409, content={"status": "BLOCKED", "policy_code": "NO_PENDING_APPROVAL",
                                                      "error": "no investigation is awaiting approval for this incident", "is_recovered": False})
    if not req.approval_id or not req.action_hash:
        return JSONResponse(status_code=403, content={"status": "BLOCKED", "policy_code": "APPROVAL_REQUIRED",
                                                      "error": "approval_id and action_hash of the pending proposal are required",
                                                      "pending": {"approval_id": rec.approval_id, "action_hash": rec.action_hash},
                                                      "is_recovered": False})
    rt = get_runtime()
    try:
        rt.service.decide(rec.investigation_id, req.approval_id, req.action_hash, True, f"{req.approver} ({who})")
    except PermissionError as e:
        return JSONResponse(status_code=403, content={"status": "BLOCKED", "policy_code": "APPROVAL_MISMATCH", "error": str(e), "is_recovered": False})
    rec = rt.service.run(rec.investigation_id)
    _sync_status(incidents_db[req.incident_id], rec)
    recovered = rec.phase == Phase.RESOLVED
    return {"status": "SUCCESS" if rec.phase in (Phase.RESOLVED, Phase.ROLLED_BACK) else "BLOCKED",
            "incident_status": rec.phase.value, "is_recovered": recovered, "escalation_reason": rec.escalation_reason,
            "outcome": rec.outcome}


@app.post("/api/alerts/webhook", response_model=AlertIngestionResult)
def receive_alertmanager_webhook(payload: AlertmanagerPayload, authorization: Optional[str] = Header(None),
                                 x_alertmanager_secret: Optional[str] = Header(None, alias="X-Alertmanager-Secret"),
                                 secret: Optional[str] = None, token: Optional[str] = None):
    s = get_settings()
    if s.ALERTMANAGER_WEBHOOK_SECRET:
        expected = s.ALERTMANAGER_WEBHOOK_SECRET.strip()
        auth = (authorization or "").strip()
        candidates = [x_alertmanager_secret, auth[7:] if auth.startswith("Bearer ") else None, secret, token]
        if auth.startswith("Basic "):
            try:
                candidates += base64.b64decode(auth[6:].strip()).decode("utf-8").split(":", 1)
            except (ValueError, UnicodeDecodeError):
                pass  # malformed Basic header simply doesn't match
        if not any(c and hmac.compare_digest(c.strip(), expected) for c in candidates):
            raise HTTPException(status_code=401, detail="Unauthorized: Invalid or missing Alertmanager webhook authentication secret")
    rt = get_runtime()
    created, started, duplicates, errors = [], [], 0, []
    for alert in payload.alerts:
        if alert.status.lower() != "firing":
            continue
        try:
            inc = AlertNormalizer.normalize_alertmanager_alert(alert)
            active = [i for i in incidents_db.values() if i.service == inc.service and i.status in ACTIVE_STATUSES]
            if active:
                duplicates += 1
                continue
            incidents_db[inc.incident_id] = inc
            rt.store.save_incident(inc.incident_id, inc.to_agent_view().model_dump(mode="json"))
            created.append(inc.incident_id)
            if s.AUTO_START_INVESTIGATION_ON_ALERT:
                inv_id = rt.service.create(inc, idempotency_key=f"alert:{alert.fingerprint}" if getattr(alert, "fingerprint", None) else None)
                rec = rt.service.run(inv_id)
                _sync_status(inc, rec)
                started.append(inc.incident_id)
                if rec.phase in (Phase.INSUFFICIENT_EVIDENCE, Phase.ESCALATED, Phase.ROLLED_BACK, Phase.FAILED):
                    reason = rec.escalation_reason or (rec.report.root_cause_decision.description if rec.report else rec.phase.value)
                    brief = global_escalation_dispatcher.build_brief(incident=inc, investigation_state=rec.state,
                                                                     incident_report=rec.report, reason=reason)
                    global_escalation_dispatcher.dispatch_escalation(brief, incident=inc)
        except Exception as exc:  # per-alert failure is reported in the response, the batch continues
            log.exception("alert ingestion failed")
            errors.append(str(exc))
    return AlertIngestionResult(status="PROCESSED", total_alerts_received=len(payload.alerts), incidents_created=created,
                                investigations_started=started, duplicates_skipped=duplicates, errors=errors)


@app.get("/api/escalations")
def list_escalations():
    return {"escalations": [b.model_dump() for b in global_escalation_dispatcher.active_escalations.values()]}


@app.get("/api/escalations/{incident_id}")
def get_escalation(incident_id: str):
    brief = global_escalation_dispatcher.active_escalations.get(incident_id)
    if not brief:
        raise HTTPException(status_code=404, detail="Escalation brief not found for this incident")
    return brief.model_dump()


@app.get("/api/benchmark/summary")
def get_benchmark_summary():
    """Latest recorded v3 evaluation run. Nothing is precomputed or hardcoded: no run -> NOT_EVALUATED."""
    runs = [r for r in get_runtime().store.list_eval_runs(20) if r["status"] == "COMPLETED"]
    if not runs:
        return {"status": "NOT_EVALUATED", "benchmarks": {}, "ablations": {},
                "note": "no evaluation has been run on this instance; POST /api/v1/evaluations or run scripts/run_eval.py --db"}
    r = runs[0]
    return {"status": "EVALUATED", "run_id": r["run_id"], "evaluated_at": r["finished_at"],
            "benchmarks": (r["summary"] or {}).get("metrics", {}), "ablations": {}, "meta": (r["summary"] or {}).get("meta")}


@app.post("/api/benchmark/run")
def run_benchmark_suite(who: str = Depends(require_api_key)):
    from backend.api.v1 import EvaluationCreate, start_evaluation
    return start_evaluation(EvaluationCreate(), who)


@app.get("/api/benchmark/llm")
def get_llm_benchmark_summary():
    runs = get_runtime().store.list_eval_runs(100)
    latest: Dict[str, Any] = {}
    for r in runs:
        key = (r["config"].get("model") or {}).get("backend", "unknown")
        latest.setdefault(key, {"run_id": r["run_id"], "status": r["status"], "summary": r["summary"]})
    return {"status": "EVALUATED" if latest else "NOT_EVALUATED", "llm_benchmarks": latest}


@app.get("/api/topology")
def get_topology():
    topo = get_current_topology()
    return {"nodes": [{**n.to_dict(), "status": "DEGRADED" if (not n.has_metrics and topo.discovery_mode == "docker") else "UNKNOWN"}
                      for n in topo.nodes.values()]}


@app.get("/api/topology/scrape-config")
def get_topology_scrape_config():
    topo = get_current_topology()
    return {"discovery_mode": topo.discovery_mode, "scrape_config_yaml": topo.generate_prometheus_scrape_config()}


class LoadComposeRequest(BaseModel):
    compose_file: str


@app.post("/api/topology/load-compose")
def load_compose_manifest_endpoint(req: LoadComposeRequest, who: str = Depends(require_api_key)):
    from discovery.registry import load_compose_topology
    p = Path(req.compose_file)
    if p.suffix.lower() not in (".yml", ".yaml") or not p.is_file():
        raise HTTPException(status_code=404, detail="compose manifest not found (must be an existing .yml/.yaml file)")
    topo = load_compose_topology(p)
    for sid in topo.nodes.keys():
        get_runtime().cluster.register_service(sid)
    return {"status": "SUCCESS", "discovery_mode": topo.discovery_mode, "services": list(topo.nodes.keys()),
            "nodes": [n.to_dict() for n in topo.nodes.values()]}


@app.get("/api/investigate/stream/{incident_id}")
async def stream_investigation(incident_id: str):
    """Legacy SSE: starts an investigation and relays its persisted events, then a COMPLETE event."""
    inc = incidents_db.get(incident_id)
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found")
    import asyncio
    rt = get_runtime()
    inv_id = rt.service.create(inc)
    rt.service.submit(inv_id)

    async def gen():
        yield f"data: {json.dumps({'event': 'START', 'investigation_id': inv_id, 'incident_id': incident_id})}\n\n"
        seq = 0
        while True:
            for e in rt.store.list_events(inv_id, seq, 200):
                seq = e["seq"]
                yield f"data: {json.dumps({'event': 'STEP', 'type': e['type'], 'payload': e['payload']}, default=str)}\n\n"
            rec = rt.service.load(inv_id)
            if rec.phase in TERMINAL or rec.phase == Phase.AWAITING_APPROVAL:
                if not rt.store.list_events(inv_id, seq, 1):
                    yield f"data: {json.dumps({'event': 'COMPLETE', **_legacy_payload(rec)}, default=str)}\n\n"
                    return
            await asyncio.sleep(0.2)

    return StreamingResponse(gen(), media_type="text/event-stream")


_frontend_path = Path(__file__).resolve().parent.parent.parent / "frontend"
if _frontend_path.exists():
    app.mount("/", StaticFiles(directory=str(_frontend_path), html=True), name="frontend")
