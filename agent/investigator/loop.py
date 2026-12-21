# Active Investigation Loop: select the most informative tool, run it through the reliable executor,
# update hypotheses from what it observed, stop when one hypothesis clearly wins or the budget runs out.
import time
import uuid
from typing import List, Optional

from agent.hypothesis.generator import HypothesisGenerator
from agent.hypothesis.models import Hypothesis, HypothesisSet, HypothesisStatus
from agent.investigator import evidence_rules
from agent.investigator.state import InvestigationActionRecord, InvestigationState
from agent.llm.interface import BaseLLMBackend
from agent.routing.selector import EvidenceSelector
from backend.incidents.models import AgentIncidentView
from observability.models import NormalizedEvidence
from tools.executor import FALLBACK_TOOLS, ToolExecutor, idempotency_key_for
from tools.registry import ToolRegistry, create_default_investigation_tools


class ActiveInvestigator:

    def __init__(
        self,
        tool_registry: Optional[ToolRegistry] = None,
        max_tool_calls: int = 15,
        max_time_seconds: float = 60.0,
        confidence_threshold: float = 0.70,
        llm_backend: Optional[BaseLLMBackend] = None,
        executor: Optional[ToolExecutor] = None,
        decision_margin: float = 0.20,
        use_memory: bool = True,
    ):
        self.tool_registry = tool_registry or create_default_investigation_tools()
        self.selector = EvidenceSelector(self.tool_registry, use_memory=use_memory)
        self.max_tool_calls = max_tool_calls
        self.max_time_seconds = max_time_seconds
        self.confidence_threshold = confidence_threshold
        self.decision_margin = decision_margin
        self.llm_backend = llm_backend
        self.executor = executor or ToolExecutor(self.tool_registry)

    def start_investigation(self, incident: AgentIncidentView,
                            initial_evidence: Optional[List[NormalizedEvidence]] = None) -> InvestigationState:
        hypo_set = HypothesisGenerator.generate_candidate_hypotheses(
            incident=incident, evidence=initial_evidence, llm_backend=self.llm_backend)
        return InvestigationState(
            investigation_id=f"inv_{uuid.uuid4().hex[:8]}",
            incident=incident,
            hypothesis_set=hypo_set,
            budget_max_tool_calls=self.max_tool_calls,
            budget_max_seconds=self.max_time_seconds,
        )

    def is_conclusive(self, hs: HypothesisSet) -> bool:
        ranked = sorted(hs.get_active_hypotheses(), key=lambda h: h.confidence, reverse=True)
        if not ranked or ranked[0].confidence < self.confidence_threshold:
            return False
        # two strong explanations at once = contradictory evidence; keep investigating instead of guessing
        return len(ranked) == 1 or ranked[0].confidence - ranked[1].confidence >= self.decision_margin

    def _finish(self, state: InvestigationState, reason: str) -> InvestigationState:
        state.is_completed = True
        state.stop_reason = reason
        state.final_root_cause_hypothesis = state.hypothesis_set.get_top_hypothesis()
        return state

    def step(self, state: InvestigationState) -> InvestigationState:
        if state.is_completed:
            return state
        if state.current_step >= state.budget_max_tool_calls or state.active_seconds >= state.budget_max_seconds:
            return self._finish(state, "BUDGET_EXHAUSTED")
        if self.is_conclusive(state.hypothesis_set):
            return self._finish(state, "CONFIDENCE_THRESHOLD_REACHED")

        executed = [(a.tool_name, str(a.arguments.get("service", ""))) for a in state.action_history]
        details = self.selector.select_next_action_details(
            state.hypothesis_set, executed, state.incident.service, state.incident.symptom)
        if not details:
            return self._finish(state, "NO_FURTHER_ACTIONS")

        t0 = time.time()
        tool_name, args, reason, cost = details
        action = self._run_tool(state, tool_name, args, reason, cost)
        # tool failed after its retries: ask a different source the same question, if one exists
        if action.error_class and action.error_class != "EMPTY_RESULT" and state.current_step < state.budget_max_tool_calls:
            done = {a.tool_name for a in state.action_history}
            for fb in FALLBACK_TOOLS.get(tool_name, []):
                if fb not in done and self.tool_registry.get_tool(fb):
                    fb_args = self.selector.args_for(fb, state.incident.service)
                    self._run_tool(state, fb, fb_args, f"Fallback: {tool_name} failed ({action.error_class})",
                                   self.tool_registry.get_tool(fb).cost_estimate, fallback_for=tool_name)
                    break
        state.active_seconds += time.time() - t0

        if self.is_conclusive(state.hypothesis_set):
            self._finish(state, "CONFIDENCE_THRESHOLD_REACHED")
        return state

    def run_investigation(self, incident: AgentIncidentView) -> InvestigationState:
        state = self.start_investigation(incident)
        while not state.is_completed:
            state = self.step(state)
        return state

    def _run_tool(self, state: InvestigationState, tool_name: str, args: dict, reason: str, cost: float,
                  fallback_for: Optional[str] = None) -> InvestigationActionRecord:
        step_no = state.current_step + 1
        outcome = self.executor.execute(tool_name, args, investigation_id=state.investigation_id,
                                        idempotency_key=idempotency_key_for(state.investigation_id, step_no, tool_name, args),
                                        fallback_for=fallback_for)
        result, rec = outcome.result, outcome.record
        prev = {h.hypothesis_id: (h.confidence, h.status) for h in state.hypothesis_set.hypotheses}
        for ev in result.evidence:
            state.evidence_store[ev.evidence_id] = ev
        assessments = self._process_tool_evidence(state.hypothesis_set, result.evidence, tool_name,
                                                  state.incident.service, state.incident.detected_at)
        impact = []
        for h in state.hypothesis_set.hypotheses:
            old_c, old_s = prev.get(h.hypothesis_id, (0.0, HypothesisStatus.OPEN))
            if h.confidence != old_c or h.status != old_s:
                impact.append({"hypothesis_id": h.hypothesis_id, "category": h.category.value,
                               "target_service": h.target_service, "previous_confidence": old_c,
                               "new_confidence": h.confidence, "status": h.status.value,
                               "change": round(h.confidence - old_c, 3)})
        action = InvestigationActionRecord(
            step_index=step_no, tool_name=tool_name, arguments=args, result_status=result.status.value,
            evidence_ids=[e.evidence_id for e in result.evidence], duration_ms=rec.duration_ms,
            selection_reason=reason, estimated_cost=cost, hypothesis_impact=impact,
            execution_id=rec.execution_id, error_class=rec.error_class.value if rec.error_class else None,
            retry_count=rec.retry_count, attempts=[a.model_dump() for a in rec.attempts], fallback_for=fallback_for,
            reused_result=rec.reused_from_previous_run,
            assessments=[{"category": a.category.value, "effect": a.effect, "weight": a.weight,
                          "evidence_id": a.evidence_id, "rationale": a.rationale} for a in assessments])
        state.action_history.append(action)
        state.current_step = step_no
        return action

    def _process_tool_evidence(self, hypo_set: HypothesisSet, evidence_list: List[NormalizedEvidence],
                               tool_name: str, target_service: str,
                               detected_at: Optional[float] = None) -> List[evidence_rules.Assessment]:
        assessments = evidence_rules.assess(tool_name, evidence_list, target_service, detected_at)
        for a in assessments:
            h = next((x for x in hypo_set.hypotheses if x.category == a.category and x.status != HypothesisStatus.REJECTED), None)
            if h is None:
                if a.effect != evidence_rules.SUPPORT:
                    continue
                # evidence pointed at a failure mode nobody hypothesised: add it rather than ignore it
                h = Hypothesis(incident_id=hypo_set.incident_id, target_service=a.target_service or target_service,
                               category=a.category, description=f"Emerged from evidence: {a.rationale}",
                               confidence=0.15, next_action=None)
                hypo_set.hypotheses.append(h)
            if a.fact_key:
                if a.fact_key in h.credited_facts:
                    continue  # e.g. deployment history and version diff both report the same release
                h.credited_facts.append(a.fact_key)
            if a.target_service and a.effect == evidence_rules.SUPPORT:
                h.target_service = a.target_service  # localize to the downstream service the evidence names
            if a.effect == evidence_rules.SUPPORT:
                h.add_supporting_evidence(a.evidence_id, weight=a.weight)
            else:
                h.add_contradicting_evidence(a.evidence_id, weight=a.weight)
        return assessments
