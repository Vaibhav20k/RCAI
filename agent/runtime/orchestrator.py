# Persistent, resumable investigation orchestrator.
# Every advance() does one unit of work, then checkpoints state + events atomically (optimistic locking),
# so a crash loses at most the step in flight and a restart resumes from the last checkpoint.
import concurrent.futures
import logging
import os
import threading
import time
import uuid
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set

from pydantic import BaseModel, Field

from agent.hypothesis.generator import HypothesisGenerator
from agent.hypothesis.models import HypothesisSet, HypothesisStatus
from agent.investigator.loop import ActiveInvestigator
from agent.investigator.state import InvestigationActionRecord, InvestigationState
from agent.policies.engine import DESTRUCTIVE_ACTIONS, PolicyEngine
from agent.policies.models import ExecutionAuthorizationMode, RemediationActionType, RemediationProposal
from agent.runtime.canonical import canonical_hash
from agent.runtime.store import ConcurrencyError, RCAIStore
from agent.verification.engine import RootCauseVerifier
from agent.verification.models import IncidentReport
from backend.config import get_settings
from backend.incidents.models import AgentIncidentView, Incident, IncidentSeverity, IncidentStatus
from tools.executor import ToolExecutor

log = logging.getLogger("rcai.orchestrator")


class Phase(str, Enum):
    RECEIVED = "RECEIVED"
    VALIDATING = "VALIDATING"
    HYPOTHESIZING = "HYPOTHESIZING"
    INVESTIGATING = "INVESTIGATING"
    DIAGNOSING = "DIAGNOSING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    RESOLVED = "RESOLVED"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    ESCALATED = "ESCALATED"
    REJECTED = "REJECTED"
    ROLLED_BACK = "ROLLED_BACK"
    FAILED = "FAILED"


TRANSITIONS: Dict[Phase, Set[Phase]] = {
    Phase.RECEIVED: {Phase.VALIDATING},
    Phase.VALIDATING: {Phase.HYPOTHESIZING, Phase.INSUFFICIENT_EVIDENCE},
    Phase.HYPOTHESIZING: {Phase.INVESTIGATING},
    Phase.INVESTIGATING: {Phase.INVESTIGATING, Phase.DIAGNOSING},
    Phase.DIAGNOSING: {Phase.AWAITING_APPROVAL, Phase.EXECUTING, Phase.INSUFFICIENT_EVIDENCE, Phase.ESCALATED},
    Phase.AWAITING_APPROVAL: {Phase.EXECUTING, Phase.REJECTED},
    Phase.EXECUTING: {Phase.VERIFYING, Phase.ESCALATED},
    Phase.VERIFYING: {Phase.RESOLVED, Phase.ROLLED_BACK},
}
TERMINAL = {Phase.RESOLVED, Phase.INSUFFICIENT_EVIDENCE, Phase.ESCALATED, Phase.REJECTED, Phase.ROLLED_BACK, Phase.FAILED}
RUNNABLE = [Phase.RECEIVED, Phase.VALIDATING, Phase.HYPOTHESIZING, Phase.INVESTIGATING, Phase.DIAGNOSING,
            Phase.EXECUTING, Phase.VERIFYING]


class InvalidTransition(Exception):
    pass


class InvestigationRecord(BaseModel):
    investigation_id: str
    incident: AgentIncidentView
    phase: Phase = Phase.RECEIVED
    state: InvestigationState
    missing_information: List[str] = Field(default_factory=list)
    assumptions: List[str] = Field(default_factory=list)
    inferences: List[str] = Field(default_factory=list)
    confidence_history: List[Dict[str, Any]] = Field(default_factory=list)
    report: Optional[IncidentReport] = None
    proposal: Optional[RemediationProposal] = None
    approval_id: Optional[str] = None
    action_hash: Optional[str] = None
    approval_consumed: bool = False
    outcome: Optional[Dict[str, Any]] = None
    escalation_reason: Optional[str] = None
    error: Optional[str] = None
    phase_history: List[Dict[str, Any]] = Field(default_factory=list)
    created_at: float = Field(default_factory=time.time)


def action_hash_for(investigation_id: str, proposal: RemediationProposal) -> str:
    return canonical_hash({"investigation_id": investigation_id, "incident_id": proposal.incident_id,
                           "action_type": proposal.action_type.value, "target_service": proposal.target_service,
                           "parameters": proposal.parameters})


class InvestigationService:
    def __init__(self, store: RCAIStore, registry: Any, *, llm_backend: Any = None,
                 policy_engine: Optional[PolicyEngine] = None, remediation_executor: Any = None,
                 outcome_verifier: Any = None, executor: Optional[ToolExecutor] = None,
                 max_tool_calls: int = 12, confidence_threshold: float = 0.70, decision_margin: float = 0.20,
                 topology_services: Optional[Callable[[], Set[str]]] = None, workers: int = 4,
                 owner_id: Optional[str] = None, scope_topology: bool = False,
                 db_services: Optional[Callable[[], Set[str]]] = None, environment_id: Optional[str] = None,
                 edge_services: Optional[Callable[[], Set[str]]] = None):
        self.store = store
        self.registry = registry
        self.llm_backend = llm_backend
        self.executor = executor or ToolExecutor(registry, store=store)
        self.policy_engine = policy_engine or PolicyEngine()
        self.policy_engine.approval_checker = self._approval_is_consumed
        self.remediation_executor = remediation_executor
        if self.remediation_executor is not None and hasattr(self.remediation_executor, "policy_engine"):
            self.remediation_executor.policy_engine = self.policy_engine
        self.outcome_verifier = outcome_verifier
        self.investigator = ActiveInvestigator(tool_registry=registry, max_tool_calls=max_tool_calls,
                                               confidence_threshold=confidence_threshold, llm_backend=llm_backend,
                                               executor=self.executor, decision_margin=decision_margin, use_memory=False)
        self.verifier = RootCauseVerifier(min_confidence_for_certainty=0.65, llm_backend=llm_backend,
                                          decision_margin=decision_margin)
        self.max_tool_calls = max_tool_calls
        if topology_services is None:
            from discovery.registry import get_current_topology_services
            topology_services = get_current_topology_services
        self.topology_services = topology_services
        self.scope_topology = scope_topology  # real environments: policy/playbooks validate against this env's services
        self.db_services = db_services
        self.edge_services = edge_services
        self.environment_id = environment_id
        self.owner_id = owner_id or f"worker-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="rcai-inv")
        self._futures: Dict[str, concurrent.futures.Future] = {}
        self._futures_lock = threading.Lock()

    # ---------------- creation / queries ----------------
    def create(self, incident: Any, idempotency_key: Optional[str] = None, environment_id: Optional[str] = None) -> str:
        view = incident.to_agent_view() if isinstance(incident, Incident) else incident
        inv_id = f"inv_{uuid.uuid4().hex[:10]}"
        rec = InvestigationRecord(investigation_id=inv_id, incident=view,
                                  state=InvestigationState(investigation_id=inv_id, incident=view,
                                                           hypothesis_set=HypothesisSet(incident_id=view.incident_id),
                                                           budget_max_tool_calls=self.max_tool_calls))
        # ground truth is never persisted next to agent-visible state
        self.store.save_incident(view.incident_id, view.model_dump(mode="json"), environment_id)
        return self.store.create_investigation(inv_id, view.incident_id, rec.phase.value, rec.model_dump(mode="json"),
                                               idempotency_key=idempotency_key)

    def load(self, investigation_id: str) -> Optional[InvestigationRecord]:
        row = self.store.load_investigation(investigation_id)
        return InvestigationRecord.model_validate(row["state"]) if row else None

    # ---------------- execution ----------------
    def run(self, investigation_id: str, max_units: int = 200) -> InvestigationRecord:
        """Advance until terminal or waiting for a human. Holds a lease so two workers never run one investigation."""
        if not self.store.acquire_lease(investigation_id, self.owner_id):
            raise ConcurrencyError(f"investigation {investigation_id} is being run by another worker")
        try:
            for _ in range(max_units):
                rec = self.load(investigation_id)
                if rec is None:
                    raise KeyError(investigation_id)
                if rec.phase in TERMINAL or rec.phase == Phase.AWAITING_APPROVAL:
                    return rec
                self.store.acquire_lease(investigation_id, self.owner_id)  # renew
                self.advance(investigation_id)
            return self.load(investigation_id)
        finally:
            self.store.release_lease(investigation_id, self.owner_id)

    def submit(self, investigation_id: str) -> concurrent.futures.Future:
        with self._futures_lock:
            fut = self._futures.get(investigation_id)
            if fut and not fut.done():
                return fut
            fut = self._pool.submit(self._run_logged, investigation_id)
            self._futures[investigation_id] = fut
            return fut

    def _run_logged(self, investigation_id: str) -> None:
        try:
            self.run(investigation_id)
        except ConcurrencyError as e:
            log.info("skip run: %s", e)
        except Exception:
            log.exception("investigation %s crashed", investigation_id)

    def resume_all(self) -> List[str]:
        ids = self.store.resumable_investigations([p.value for p in RUNNABLE])
        for i in ids:
            self.store.append_event(i, "RESUMED", {"owner": self.owner_id})
            self.submit(i)
        return ids

    def advance(self, investigation_id: str) -> Phase:
        if not self.scope_topology:
            return self._advance(investigation_id)
        from discovery.registry import db_services_override, edge_services_override, topology_override
        t1 = topology_override.set(self.topology_services())
        t2 = db_services_override.set(self.db_services() if self.db_services else set())
        t3 = edge_services_override.set(self.edge_services() if self.edge_services else set())
        try:
            return self._advance(investigation_id)
        finally:
            topology_override.reset(t1)
            db_services_override.reset(t2)
            edge_services_override.reset(t3)

    def _advance(self, investigation_id: str) -> Phase:
        row = self.store.load_investigation(investigation_id)
        version = row["version"]
        rec = InvestigationRecord.model_validate(row["state"])
        events: List[Dict[str, Any]] = []
        before = rec.phase
        try:
            handler = getattr(self, f"_do_{rec.phase.value.lower()}")
            handler(rec, events)
        except InvalidTransition:
            raise
        except Exception as exc:  # recorded, never swallowed: the investigation ends FAILED with the reason
            log.exception("advance failed for %s in %s", investigation_id, rec.phase)
            rec.error = f"{type(exc).__name__}: {exc}"
            self._goto(rec, Phase.FAILED, events, f"internal error: {rec.error}", force=True)
        self.store.save_investigation(investigation_id, version, rec.phase.value, rec.model_dump(mode="json"), events)
        if rec.phase != before:
            log.info("investigation %s %s -> %s", investigation_id, before.value, rec.phase.value)
        return rec.phase

    def _goto(self, rec: InvestigationRecord, to: Phase, events: List[Dict[str, Any]], reason: str, force: bool = False) -> None:
        if not force and to not in TRANSITIONS.get(rec.phase, set()):
            raise InvalidTransition(f"{rec.phase.value} -> {to.value} is not allowed")
        rec.phase_history.append({"from": rec.phase.value, "to": to.value, "reason": reason, "ts": time.time()})
        events.append({"type": "PHASE_CHANGED", "payload": {"from": rec.phase.value, "to": to.value, "reason": reason}})
        rec.phase = to

    # ---------------- phase handlers ----------------
    def _do_received(self, rec: InvestigationRecord, events: List[Dict[str, Any]]) -> None:
        self._goto(rec, Phase.VALIDATING, events, "incident accepted")

    def _do_validating(self, rec: InvestigationRecord, events: List[Dict[str, Any]]) -> None:
        inc = rec.incident
        services = self.topology_services()
        if not inc.symptom or len(inc.symptom.strip()) < 10:
            rec.missing_information.append("symptom description is missing or too short to guide the investigation")
        if not inc.incident_window:
            inc.incident_window = {"start_ts": inc.detected_at - 900, "end_ts": inc.detected_at}
            rec.assumptions.append("incident window not supplied; assumed the 15 minutes before detection")
        if not inc.service or inc.service not in services:
            rec.missing_information.append(f"affected service '{inc.service or ''}' is missing or not in the discovered topology")
            inferred = self._infer_service(rec, services, events)
            if inferred is None:
                events.append({"type": "INCIDENT_VALIDATED", "payload": {"missing": rec.missing_information, "assumptions": rec.assumptions}})
                self._goto(rec, Phase.INSUFFICIENT_EVIDENCE, events,
                           "no affected service supplied and no service shows anomalous telemetry")
                return
            inc.service = inferred
            rec.state.incident = inc
            rec.inferences.append(f"affected service inferred from telemetry as '{inferred}' (not confirmed by the reporter)")
        from agent.investigator.evidence_rules import TOOL_INFORMS
        absent = sorted(t for t in TOOL_INFORMS if self.registry.get_tool(t) is None)
        if absent:
            rec.missing_information.append(f"no data source configured for: {', '.join(absent)} (those signals cannot be checked)")
        events.append({"type": "INCIDENT_VALIDATED", "payload": {"missing": rec.missing_information,
                                                                 "assumptions": rec.assumptions, "inferences": rec.inferences}})
        self._goto(rec, Phase.HYPOTHESIZING, events, "incident validated")

    def _infer_service(self, rec: InvestigationRecord, services: Set[str], events: List[Dict[str, Any]]) -> Optional[str]:
        if self.registry.get_tool("query_metrics") is None and self.registry.get_tool("query_logs") is not None:
            return self._infer_service_from_logs(rec, events)
        best, best_score = None, 0.0
        for svc in sorted(services):
            if rec.state.current_step >= rec.state.budget_max_tool_calls:
                break
            out = self.executor.execute("query_metrics", {"service": svc}, investigation_id=rec.investigation_id,
                                        idempotency_key=f"{rec.investigation_id}:sweep:{svc}")
            rec.state.current_step += 1
            for ev in out.result.evidence:
                rec.state.evidence_store[ev.evidence_id] = ev
            rec.state.action_history.append(InvestigationActionRecord(
                step_index=rec.state.current_step, tool_name="query_metrics", arguments={"service": svc},
                result_status=out.result.status.value, evidence_ids=[e.evidence_id for e in out.result.evidence],
                duration_ms=out.record.duration_ms, selection_reason="Topology sweep: incident did not name a valid service",
                execution_id=out.record.execution_id, error_class=out.record.error_class.value if out.record.error_class else None,
                retry_count=out.record.retry_count))
            events.append({"type": "TOOL_EXECUTED", "payload": out.record.model_dump(mode="json")})
            err = next((e.data.get("value", 0.0) for e in out.result.evidence if e.data.get("metric") == "error_rate"), 0.0)
            if float(err) > best_score:
                best, best_score = svc, float(err)
        return best if best_score >= 0.05 else None

    def _infer_service_from_logs(self, rec: InvestigationRecord, events: List[Dict[str, Any]]) -> Optional[str]:
        """No metrics source (typical for log-only environments): pick the service with the most recent error logs."""
        out = self.executor.execute("query_logs", {"limit": 1000}, investigation_id=rec.investigation_id,
                                    idempotency_key=f"{rec.investigation_id}:sweep:logs")
        rec.state.current_step += 1
        for ev in out.result.evidence:
            rec.state.evidence_store[ev.evidence_id] = ev
        rec.state.action_history.append(InvestigationActionRecord(
            step_index=rec.state.current_step, tool_name="query_logs", arguments={"limit": 1000},
            result_status=out.result.status.value, evidence_ids=[e.evidence_id for e in out.result.evidence],
            duration_ms=out.record.duration_ms, selection_reason="Service sweep from error logs: incident did not name a valid service",
            execution_id=out.record.execution_id, error_class=out.record.error_class.value if out.record.error_class else None))
        events.append({"type": "TOOL_EXECUTED", "payload": out.record.model_dump(mode="json")})
        counts: Dict[str, int] = {}
        for ev in out.result.evidence:
            if str(ev.data.get("level", "")).upper() in ("ERROR", "CRITICAL", "FATAL") and ev.data.get("service"):
                counts[ev.data["service"]] = counts.get(ev.data["service"], 0) + 1
        if not counts:
            return None
        svc, n = max(counts.items(), key=lambda kv: kv[1])
        return svc if n >= 3 else None

    def _do_hypothesizing(self, rec: InvestigationRecord, events: List[Dict[str, Any]]) -> None:
        hs = HypothesisGenerator.generate_candidate_hypotheses(
            incident=rec.incident, evidence=list(rec.state.evidence_store.values()) or None, llm_backend=self.llm_backend)
        rec.state.hypothesis_set = hs
        self._snapshot_confidence(rec)
        events.append({"type": "HYPOTHESES_GENERATED", "payload": {
            "source": hs.source, "hypotheses": [{"id": h.hypothesis_id, "category": h.category.value,
                                                 "target": h.target_service, "confidence": h.confidence} for h in hs.hypotheses]}})
        self._goto(rec, Phase.INVESTIGATING, events, f"{len(hs.hypotheses)} competing hypotheses ({hs.source})")

    def _do_investigating(self, rec: InvestigationRecord, events: List[Dict[str, Any]]) -> None:
        state = rec.state
        n_before = len(state.action_history)
        self.investigator.step(state)
        for action in state.action_history[n_before:]:
            events.append({"type": "TOOL_SELECTED", "payload": {"step": action.step_index, "tool": action.tool_name,
                                                                "arguments": action.arguments, "reason": action.selection_reason}})
            events.append({"type": "TOOL_EXECUTED", "payload": {
                "step": action.step_index, "tool": action.tool_name, "status": action.result_status,
                "execution_id": action.execution_id, "error_class": action.error_class, "retry_count": action.retry_count,
                "fallback_for": action.fallback_for, "duration_ms": action.duration_ms}})
            for ev_id in action.evidence_ids:
                ev = state.evidence_store.get(ev_id)
                if ev:
                    events.append({"type": "EVIDENCE_RECORDED", "payload": {
                        "evidence_id": ev_id, "hash": ev.provenance.hash_signature, "source": ev.source.value,
                        "tool": action.tool_name, "execution_id": action.execution_id, "summary": ev.summary[:200]}})
            if action.hypothesis_impact:
                events.append({"type": "HYPOTHESES_UPDATED", "payload": {"step": action.step_index,
                                                                         "impact": action.hypothesis_impact,
                                                                         "assessments": action.assessments}})
        self._snapshot_confidence(rec)
        if state.is_completed:
            self._goto(rec, Phase.DIAGNOSING, events, f"investigation loop stopped: {state.stop_reason}")

    def _do_diagnosing(self, rec: InvestigationRecord, events: List[Dict[str, Any]]) -> None:
        report = self.verifier.generate_incident_report(rec.state)
        rec.report = report
        d = report.root_cause_decision
        events.append({"type": "DIAGNOSIS", "payload": {"is_unknown": d.is_unknown, "service": d.root_cause_service,
                                                        "category": d.root_cause_category.value, "confidence": d.confidence,
                                                        "description": d.description, "supporting": d.supporting_evidence_ids,
                                                        "unresolved": d.unresolved_questions}})
        if d.is_unknown:
            failed = [a.tool_name for a in rec.state.action_history if a.error_class and a.error_class != "EMPTY_RESULT"]
            if failed:
                rec.missing_information.append(f"evidence sources that failed: {sorted(set(failed))}")
            rec.missing_information.extend(d.unresolved_questions)
            self._goto(rec, Phase.INSUFFICIENT_EVIDENCE, events, d.description)
            return
        proposal = report.recommended_proposal
        if proposal is None:
            rec.escalation_reason = "no catalogue playbook fits the diagnosis"
            self._goto(rec, Phase.ESCALATED, events, rec.escalation_reason)
            return
        proposal.investigation_id = rec.investigation_id
        policy = self.policy_engine.evaluate_proposal(proposal, require_approval=False)
        if not policy.is_allowed:
            rec.escalation_reason = f"policy rejected proposal: {policy.policy_code} {policy.rejection_reason}"
            self._goto(rec, Phase.ESCALATED, events, rec.escalation_reason)
            return
        rec.proposal = proposal
        rec.action_hash = action_hash_for(rec.investigation_id, proposal)
        if self.remediation_executor is None:
            events.append({"type": "REMEDIATION_PROPOSED", "payload": {"action": proposal.action_type.value,
                                                                       "target": proposal.target_service, "parameters": proposal.parameters,
                                                                       "risk": proposal.risk_level.value, "executable": False}})
            rec.escalation_reason = "read-only environment: remediation recommended for a human to apply; nothing was executed"
            self._goto(rec, Phase.ESCALATED, events, rec.escalation_reason)
            return
        events.append({"type": "REMEDIATION_PROPOSED", "payload": {"action": proposal.action_type.value,
                                                                   "target": proposal.target_service,
                                                                   "parameters": proposal.parameters,
                                                                   "risk": proposal.risk_level.value,
                                                                   "action_hash": rec.action_hash}})
        auto_ok, auto_reason = self.policy_engine.evaluate_auto_execution_eligibility(proposal, d)
        if auto_ok and proposal.action_type not in DESTRUCTIVE_ACTIONS:
            proposal.authorization_mode = ExecutionAuthorizationMode.PRE_AUTHORIZED_AUTO
            self._goto(rec, Phase.EXECUTING, events, f"pre-authorized: {auto_reason}")
            return
        rec.approval_id = self.store.create_approval(rec.investigation_id, rec.action_hash, proposal.model_dump(mode="json"))
        events.append({"type": "APPROVAL_REQUESTED", "payload": {"approval_id": rec.approval_id, "action_hash": rec.action_hash}})
        self._goto(rec, Phase.AWAITING_APPROVAL, events,
                   f"human approval required ({auto_reason if not auto_ok else 'destructive action'})")

    def _do_awaiting_approval(self, rec: InvestigationRecord, events: List[Dict[str, Any]]) -> None:
        appr = self.store.get_approval(rec.approval_id) if rec.approval_id else None
        if appr and appr["status"] == "APPROVED":
            self._goto(rec, Phase.EXECUTING, events, f"approved by {appr['decided_by']}")
        elif appr and appr["status"] == "REJECTED":
            self._goto(rec, Phase.REJECTED, events, f"rejected by {appr['decided_by']}")

    def _do_executing(self, rec: InvestigationRecord, events: List[Dict[str, Any]]) -> None:
        p = rec.proposal
        key = f"{rec.investigation_id}:remediation:{rec.action_hash}"
        prior = self.store.find_execution(key)
        if prior is not None:
            if prior["status"] == "RUNNING":
                # crashed mid-call: we cannot know whether it took effect, so a human decides
                rec.escalation_reason = "remediation was in flight during a crash; outcome unknown, not retried"
                self._goto(rec, Phase.ESCALATED, events, rec.escalation_reason)
                return
            if prior["status"] == "SUCCESS":
                self._goto(rec, Phase.VERIFYING, events, "remediation already executed before restart")
                return
        if p.authorization_mode == ExecutionAuthorizationMode.HUMAN_APPROVED and not rec.approval_consumed:
            if not self.store.consume_approval(rec.approval_id, rec.action_hash):
                rec.escalation_reason = "approval missing, already used, or does not match this exact action"
                self._goto(rec, Phase.ESCALATED, events, rec.escalation_reason)
                return
            rec.approval_consumed = True
            p.approval_id = rec.approval_id
        if self.remediation_executor is None:
            rec.escalation_reason = "no remediation executor is configured for this environment"
            self._goto(rec, Phase.ESCALATED, events, rec.escalation_reason)
            return
        rec.outcome = {"pre_metrics": self._snapshot_metrics(p.target_service)}
        exec_id = f"exe_{uuid.uuid4().hex[:12]}"
        self.store.start_execution(exec_id, rec.investigation_id, key, f"remediation.{p.action_type.value}",
                                   canonical_hash(p.parameters)[:16])
        t0 = time.time()
        res = self.remediation_executor.execute_remediation(p)
        self.store.finish_execution(exec_id, res.status.value, None if res.status.value == "SUCCESS" else "REMEDIATION_FAILED",
                                    1, round((time.time() - t0) * 1000, 2), res.error_message or "executed", None)
        events.append({"type": "REMEDIATION_EXECUTED", "payload": {"execution_id": exec_id, "status": res.status.value,
                                                                   "error": res.error_message,
                                                                   "authorization_mode": p.authorization_mode.value}})
        if res.status.value != "SUCCESS":
            rec.escalation_reason = f"remediation rejected or failed: {res.error_message}"
            self._goto(rec, Phase.ESCALATED, events, rec.escalation_reason)
            return
        self._goto(rec, Phase.VERIFYING, events, "remediation applied; verifying independently")

    def _do_verifying(self, rec: InvestigationRecord, events: List[Dict[str, Any]]) -> None:
        p = rec.proposal
        pre = (rec.outcome or {}).get("pre_metrics", {})
        v = self.outcome_verifier
        if hasattr(v, "verify_live_remediation_outcome"):
            res = v.verify_live_remediation_outcome(proposal=p, pre_metrics=pre, incident=None,
                                                    executor_reversal_fn=getattr(self.remediation_executor, "trigger_reversal", None))
        else:
            res = v.verify_remediation_outcome(proposal=p, pre_metrics=pre, incident=None)
        rec.outcome = res.model_dump(mode="json")
        events.append({"type": "VERIFICATION_RESULT", "payload": {"recovered": res.is_recovered, "status": res.status,
                                                                  "summary": res.verification_summary}})
        if res.is_recovered:
            self._goto(rec, Phase.RESOLVED, events, res.verification_summary)
        else:
            rec.escalation_reason = f"post-remediation verification failed: {res.verification_summary}"
            self._goto(rec, Phase.ROLLED_BACK, events, rec.escalation_reason)

    # ---------------- approvals ----------------
    def decide(self, investigation_id: str, approval_id: str, action_hash: str, approve: bool, decided_by: str) -> InvestigationRecord:
        rec = self.load(investigation_id)
        if rec is None:
            raise KeyError(investigation_id)
        if rec.phase != Phase.AWAITING_APPROVAL or rec.approval_id != approval_id or rec.action_hash != action_hash:
            raise PermissionError("approval does not match the pending action of this investigation")
        if not self.store.decide_approval(approval_id, action_hash, approve, decided_by):
            raise PermissionError("approval already decided or hash mismatch")
        self.advance(investigation_id)  # AWAITING_APPROVAL -> EXECUTING/REJECTED
        return self.load(investigation_id)

    def _approval_is_consumed(self, proposal: RemediationProposal) -> bool:
        """Policy-engine hook: true at most once per approval, and only for the exact approved action."""
        if not proposal.approval_id or not proposal.investigation_id:
            return False
        appr = self.store.get_approval(proposal.approval_id)
        if not appr or appr["investigation_id"] != proposal.investigation_id:
            return False
        expected = action_hash_for(proposal.investigation_id, proposal)
        return appr["action_hash"] == expected and self.store.mark_approval_executed(proposal.approval_id, expected)

    # ---------------- helpers ----------------
    def _snapshot_confidence(self, rec: InvestigationRecord) -> None:
        rec.confidence_history.append({"step": rec.state.current_step, "ts": time.time(),
                                       "hypotheses": {h.hypothesis_id: {"category": h.category.value, "confidence": h.confidence,
                                                                        "status": h.status.value}
                                                      for h in rec.state.hypothesis_set.hypotheses}})

    def _snapshot_metrics(self, service: str) -> Dict[str, Any]:
        v = self.outcome_verifier
        try:
            if hasattr(v, "capture_metrics_snapshot"):
                return v.capture_metrics_snapshot(service)
            if hasattr(v, "query_live_metrics_snapshot"):
                return v.query_live_metrics_snapshot(service)
        except Exception as exc:  # a missing baseline weakens verification; record it rather than fail the run
            return {"error": f"pre-remediation snapshot failed: {exc}"}
        return {}
