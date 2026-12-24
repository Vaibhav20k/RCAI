# Versioned API. Every response uses one envelope: {"data": ..., "error": null, "meta": {...}}.
# Investigations run in a background worker; HTTP handlers only create, read and decide.
import asyncio
import json
import threading
import time
import uuid
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from agent.runtime.orchestrator import TERMINAL, Phase
from backend.incidents.models import Incident, IncidentSeverity
from backend.observability import request_id_var
from backend.runtime import get_runtime
from backend.security import require_api_key

router = APIRouter(prefix="/api/v1")


def ok(data: Any, **meta) -> Dict[str, Any]:
    return {"data": data, "error": None, "meta": {"request_id": request_id_var.get(), **meta}}


class IncidentCreate(BaseModel):
    service: Optional[str] = Field(None, max_length=128)
    symptom: str = Field("", max_length=4000)
    severity: IncidentSeverity = IncidentSeverity.HIGH


class InvestigationCreate(BaseModel):
    incident_id: Optional[str] = None
    incident: Optional[IncidentCreate] = None


class ApprovalDecision(BaseModel):
    approval_id: str
    action_hash: str = Field(min_length=64, max_length=64)
    decision: Literal["approve", "reject"]
    approver: str = Field(min_length=1, max_length=128)


class EvaluationCreate(BaseModel):
    partitions: Optional[List[str]] = None
    scenario_ids: Optional[List[str]] = None
    backend: Literal["deterministic", "ollama", "hosted"] = "deterministic"
    model: Optional[str] = None


def _summary(rec) -> Dict[str, Any]:
    st = rec.state
    d = rec.report.root_cause_decision if rec.report else None
    return {
        "investigation_id": rec.investigation_id, "incident": rec.incident.model_dump(mode="json"),
        "phase": rec.phase.value, "is_terminal": rec.phase in TERMINAL,
        "awaiting_approval": rec.phase == Phase.AWAITING_APPROVAL,
        "missing_information": rec.missing_information, "assumptions": rec.assumptions, "inferences": rec.inferences,
        "hypothesis_source": st.hypothesis_set.source,
        "hypotheses": [h.model_dump(mode="json") for h in st.hypothesis_set.get_ranked_hypotheses()],
        "steps": [a.model_dump(mode="json") for a in st.action_history],
        "budget": {"tool_calls_used": st.current_step, "tool_calls_max": st.budget_max_tool_calls,
                   "active_seconds": round(st.active_seconds, 3), "stop_reason": st.stop_reason},
        "confidence_history": rec.confidence_history,
        "diagnosis": d.model_dump(mode="json") if d else None,
        "report_summary": rec.report.executive_summary if rec.report else None,
        "proposal": rec.proposal.model_dump(mode="json") if rec.proposal else None,
        "approval": {"approval_id": rec.approval_id, "action_hash": rec.action_hash} if rec.approval_id else None,
        "outcome": rec.outcome, "escalation_reason": rec.escalation_reason, "error": rec.error,
        "phase_history": rec.phase_history, "created_at": rec.created_at,
    }


def _load(inv_id: str):
    rec = get_runtime().service.load(inv_id)
    if rec is None:
        raise HTTPException(404, f"investigation {inv_id} not found")
    return rec


# ---------------- health ----------------
@router.get("/health/live")
def live():
    return ok({"status": "UP"})


@router.get("/health/ready")
def ready():
    rt = get_runtime()
    try:
        db_ok = rt.store.ping()
    except Exception as exc:
        raise HTTPException(503, f"database not ready: {exc}")
    return ok({"status": "READY" if db_ok else "NOT_READY", "database": db_ok,
               "circuit_breakers": rt.executor.breaker_states()})


# ---------------- incidents & investigations ----------------
@router.post("/incidents", status_code=201)
def create_incident(body: IncidentCreate, who: str = Depends(require_api_key)):
    inc = Incident(scenario_id="manual", service=body.service or "", symptom=body.symptom, severity=body.severity,
                   data_source="simulated", target_mode="SIMULATED")
    get_runtime().store.save_incident(inc.incident_id, inc.to_agent_view().model_dump(mode="json"))
    return ok(inc.to_agent_view().model_dump(mode="json"))


@router.get("/incidents")
def list_incidents(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    return ok(get_runtime().store.list_incidents(limit, offset), limit=limit, offset=offset)


@router.post("/investigations", status_code=202)
def create_investigation(body: InvestigationCreate, who: str = Depends(require_api_key),
                         idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    rt = get_runtime()
    if body.incident_id:
        data = rt.store.get_incident(body.incident_id)
        if data is None:
            raise HTTPException(404, f"incident {body.incident_id} not found")
        from backend.incidents.models import AgentIncidentView
        view = AgentIncidentView.model_validate(data)
    elif body.incident:
        i = body.incident
        view = Incident(scenario_id="manual", service=i.service or "", symptom=i.symptom, severity=i.severity).to_agent_view()
    else:
        raise HTTPException(422, "provide incident_id or incident")
    inv_id = rt.service.create(view, idempotency_key=idempotency_key)
    rt.service.submit(inv_id)
    return ok({"investigation_id": inv_id, "status_url": f"/api/v1/investigations/{inv_id}",
               "stream_url": f"/api/v1/investigations/{inv_id}/stream"})


@router.get("/investigations")
def list_investigations(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                        incident_id: Optional[str] = None):
    return ok(get_runtime().store.list_investigations(limit, offset, incident_id), limit=limit, offset=offset)


@router.get("/investigations/{inv_id}")
def get_investigation(inv_id: str):
    return ok(_summary(_load(inv_id)))


@router.get("/investigations/{inv_id}/events")
def get_events(inv_id: str, after_seq: int = Query(0, ge=0), limit: int = Query(500, ge=1, le=2000)):
    _load(inv_id)
    return ok(get_runtime().store.list_events(inv_id, after_seq, limit))


@router.get("/investigations/{inv_id}/stream")
async def stream(inv_id: str, after_seq: int = 0):
    """Server-sent events relayed from the persisted event log (not synthesized), so a reconnect resumes."""
    _load(inv_id)
    rt = get_runtime()

    async def gen():
        seq, idle = after_seq, 0
        while True:
            events = rt.store.list_events(inv_id, seq, 200)
            for e in events:
                seq = e["seq"]
                yield f"id: {seq}\nevent: {e['type']}\ndata: {json.dumps(e, default=str)}\n\n"
            rec = rt.service.load(inv_id)
            if not events and (rec.phase in TERMINAL or rec.phase == Phase.AWAITING_APPROVAL):
                yield f"event: END\ndata: {json.dumps({'phase': rec.phase.value})}\n\n"
                return
            idle = 0 if events else idle + 1
            if idle and idle % 30 == 0:
                yield ": keepalive\n\n"
            await asyncio.sleep(0.25)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@router.get("/investigations/{inv_id}/evidence")
def get_evidence(inv_id: str):
    rec = _load(inv_id)
    related: Dict[str, List[str]] = {}
    for h in rec.state.hypothesis_set.hypotheses:
        for e in h.supporting_evidence:
            related.setdefault(e, []).append(f"supports {h.category.value}")
        for e in h.contradicting_evidence:
            related.setdefault(e, []).append(f"contradicts {h.category.value}")
    tool_of = {e: a.tool_name for a in rec.state.action_history for e in a.evidence_ids}
    out = []
    for ev in rec.state.evidence_store.values():
        out.append({**ev.model_dump(mode="json"), "tool": tool_of.get(ev.evidence_id),
                    "integrity_verified": ev.verify_integrity(), "related_hypotheses": related.get(ev.evidence_id, [])})
    return ok(sorted(out, key=lambda e: e["timestamp"]))


@router.get("/investigations/{inv_id}/tool-executions")
def get_tool_executions(inv_id: str):
    _load(inv_id)
    return ok(get_runtime().store.list_executions(inv_id))


@router.post("/investigations/{inv_id}/approval")
def decide(inv_id: str, body: ApprovalDecision, who: str = Depends(require_api_key)):
    rt = get_runtime()
    svc = rt.service_for_investigation(inv_id)
    try:
        rec = svc.decide(inv_id, body.approval_id, body.action_hash, body.decision == "approve", f"{body.approver} ({who})")
    except KeyError:
        raise HTTPException(404, f"investigation {inv_id} not found")
    except PermissionError as e:
        raise HTTPException(409, str(e))
    if rec.phase == Phase.EXECUTING:
        svc.submit(inv_id)
    return ok({"phase": rec.phase.value})


@router.post("/investigations/{inv_id}/resume")
def resume(inv_id: str, who: str = Depends(require_api_key)):
    rec = _load(inv_id)
    if rec.phase in TERMINAL or rec.phase == Phase.AWAITING_APPROVAL:
        raise HTTPException(409, f"investigation is {rec.phase.value}; nothing to resume")
    get_runtime().service_for_investigation(inv_id).submit(inv_id)
    return ok({"phase": rec.phase.value, "resumed": True})


@router.get("/audit/verify")
def verify_audit():
    return ok(get_runtime().store.verify_chain())


# ---------------- overview / config ----------------
@router.get("/overview")
def overview():
    rt = get_runtime()
    counts = rt.store.phase_counts()
    terminal = {p.value for p in TERMINAL}
    with rt.store._lock:
        tool = rt.store._conn.execute("SELECT COUNT(*), SUM(status='SUCCESS'), SUM(attempts>1) FROM tool_executions "
                                      "WHERE tool_name NOT LIKE 'remediation.%'").fetchone()
        diag = rt.store._conn.execute(
            "SELECT AVG(e.ts - i.created_at) FROM events e JOIN investigations i ON e.investigation_id=i.investigation_id "
            "WHERE e.type='DIAGNOSIS'").fetchone()[0]
    return ok({
        "investigations_total": sum(counts.values()),
        "active": sum(v for k, v in counts.items() if k not in terminal),
        "awaiting_approval": counts.get("AWAITING_APPROVAL", 0),
        "resolved": counts.get("RESOLVED", 0),
        "failed": counts.get("FAILED", 0),
        "insufficient_evidence": counts.get("INSUFFICIENT_EVIDENCE", 0),
        "escalated": counts.get("ESCALATED", 0) + counts.get("ROLLED_BACK", 0),
        "by_phase": counts,
        "avg_seconds_to_diagnosis": round(diag, 2) if diag is not None else None,
        "tool_executions": tool[0] or 0,
        "tool_success_rate": round((tool[1] or 0) / tool[0], 4) if tool[0] else None,
        "tool_retry_rate": round((tool[2] or 0) / tool[0], 4) if tool[0] else None,
        "circuit_breakers": rt.executor.breaker_states(),
        "recent_events": rt.store.list_events(None, max(0, _last_seq(rt) - 25), 25),
        "data_source": rt.settings.DATA_SOURCE,
    })


def _last_seq(rt) -> int:
    with rt.store._lock:
        return rt.store._conn.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]


@router.get("/config")
def config():
    s = get_runtime().settings
    return ok({
        "llm": {"backend": s.LLM_BACKEND, "model": s.OLLAMA_MODEL if s.LLM_BACKEND == "ollama" else (
            s.HOSTED_LLM_MODEL if s.LLM_BACKEND == "hosted" else "deterministic-rules"),
            "hosted_key_configured": bool(s.HOSTED_LLM_API_KEY)},
        "budgets": {"max_tool_calls": s.MAX_TOOL_CALLS_PER_INVESTIGATION, "confidence_threshold": s.INVESTIGATION_CONFIDENCE_THRESHOLD,
                    "decision_margin": s.DECISION_MARGIN},
        "tool_reliability": {"max_attempts": s.TOOL_MAX_ATTEMPTS, "retry_base_delay_s": s.TOOL_RETRY_BASE_DELAY_S,
                             "breaker_threshold": s.CIRCUIT_BREAKER_THRESHOLD, "breaker_cooldown_s": s.CIRCUIT_BREAKER_COOLDOWN_S,
                             "tools": [{"name": t.name, "permission": t.permission_level.value, "timeout_s": t.timeout_seconds,
                                        "cost": t.cost_estimate} for t in get_runtime().registry.list_tools()]},
        "safety": {"auto_execute_enabled": s.AUTO_EXECUTE_ENABLED, "auto_execute_playbooks": s.AUTO_EXECUTE_PLAYBOOKS,
                   "auto_execute_confidence_threshold": s.AUTO_EXECUTE_CONFIDENCE_THRESHOLD,
                   "api_key_configured": bool(s.RCAI_API_KEY), "remediation_target": s.REMEDIATION_EXECUTION_TARGET},
        "data_source": s.DATA_SOURCE,
        "note": "read-only view; change via environment variables and restart",
    })


# ---------------- evaluation ----------------
@router.post("/evaluations", status_code=202)
def start_evaluation(body: EvaluationCreate, who: str = Depends(require_api_key)):
    rt = get_runtime()
    if not rt.eval_lock.acquire(blocking=False):
        raise HTTPException(409, "an evaluation is already running")
    from benchmark.eval.runner import EvalConfig, run_evaluation
    cfg = EvalConfig(partitions=body.partitions, scenario_ids=body.scenario_ids, backend=body.backend, model=body.model)
    holder: Dict[str, Any] = {}

    def work():
        try:
            holder["result"] = run_evaluation(cfg, rt.store)
        finally:
            rt.eval_lock.release()

    t = threading.Thread(target=work, name="rcai-eval", daemon=True)
    rt.eval_thread = t
    t.start()
    return ok({"started": True, "config": cfg.model_dump()})


@router.get("/evaluations")
def list_evaluations(limit: int = Query(50, ge=1, le=200)):
    runs = get_runtime().store.list_eval_runs(limit)
    return ok(runs, running=get_runtime().eval_lock.locked())


@router.get("/evaluations/{run_id}")
def get_evaluation(run_id: str):
    rt = get_runtime()
    run = next((r for r in rt.store.list_eval_runs(500) if r["run_id"] == run_id), None)
    if run is None:
        raise HTTPException(404, f"evaluation {run_id} not found")
    return ok({**run, "results": rt.store.get_eval_results(run_id)})


# ---------------- simulator (demo only, clearly labelled) ----------------
@router.post("/simulator/scenarios/{scenario_id}/inject", status_code=201)
def inject_scenario(scenario_id: str, who: str = Depends(require_api_key)):
    """Applies a v3 dataset scenario's environment to the in-process simulator and opens an incident.
    Only the scenario's incident text reaches the agent."""
    from benchmark.eval.schema import load_dataset
    rt = get_runtime()
    from benchmark.eval.runner import DEFAULT_DATASET
    ds, _ = load_dataset(DEFAULT_DATASET)
    sc = next((s for s in ds.scenarios if s.scenario_id == scenario_id), None)
    if sc is None or sc.partition == "safety":
        raise HTTPException(404, f"injectable scenario {scenario_id} not found")
    _apply_to_cluster(rt, sc)
    inc = Incident(scenario_id=f"sim_{uuid.uuid4().hex[:6]}", service=sc.incident.service or "", symptom=sc.incident.symptom,
                   severity=IncidentSeverity(sc.incident.severity), data_source="simulated", target_mode="SIMULATED")
    rt.active_practice = inc.incident_id
    rt.store.save_incident(inc.incident_id, inc.to_agent_view().model_dump(mode="json"))
    return ok({"incident": inc.to_agent_view().model_dump(mode="json"), "data_source": "SIMULATED"})


@router.get("/simulator/scenarios")
def list_injectable():
    from benchmark.eval.schema import load_dataset
    from benchmark.eval.runner import DEFAULT_DATASET
    ds, _ = load_dataset(DEFAULT_DATASET)
    return ok([{"scenario_id": s.scenario_id, "partition": s.partition, "description": s.description,
                "service": s.incident.service, "symptom": s.incident.symptom}
               for s in ds.scenarios if s.partition != "safety"])


def _apply_to_cluster(rt, sc) -> None:
    from benchmark.eval.runner import apply_environment
    apply_environment(sc, seed=42, cluster=rt.cluster)
