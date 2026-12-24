# Process-wide wiring of the agent runtime: one durable store, one tool executor, one investigation service.
import logging
import threading
from typing import Any, Optional

from agent.runtime.orchestrator import InvestigationService
from agent.runtime.store import RCAIStore
from agent.policies.engine import PolicyEngine
from agent.verification.outcome import get_outcome_verifier
from backend.config import get_settings
from backend.observability import record_tool_execution
from simulator.scenarios.runner import ScenarioRunner
from simulator.services.runner import InProcessCluster
from tools.executor import RetryPolicy, ToolExecutor
from tools.registry import create_default_investigation_tools
from tools.remediation.factory import get_remediation_executor

log = logging.getLogger("rcai.runtime")


class Runtime:
    def __init__(self, db_path: Optional[str] = None):
        s = get_settings()
        self.settings = s
        self.cluster = InProcessCluster()
        self.scenario_runner = ScenarioRunner(self.cluster)
        self.registry = create_default_investigation_tools(self.cluster)
        self.store = RCAIStore(db_path or s.RCAI_DB_PATH)
        self.executor = ToolExecutor(
            self.registry, store=self.store,
            retry_policy=RetryPolicy(max_attempts=s.TOOL_MAX_ATTEMPTS, base_delay_s=s.TOOL_RETRY_BASE_DELAY_S),
            breaker_threshold=s.CIRCUIT_BREAKER_THRESHOLD, breaker_cooldown_s=s.CIRCUIT_BREAKER_COOLDOWN_S,
            on_record=record_tool_execution)
        self.policy_engine = PolicyEngine()
        self.remediation_executor = get_remediation_executor(self.cluster, self.policy_engine)
        self.outcome_verifier = get_outcome_verifier(self.cluster)
        llm = None
        if s.LLM_BACKEND in ("ollama", "hosted"):
            from agent.llm.factory import get_llm_backend
            llm = get_llm_backend()
        self.service = InvestigationService(
            self.store, self.registry, llm_backend=llm, policy_engine=self.policy_engine,
            remediation_executor=self.remediation_executor, outcome_verifier=self.outcome_verifier,
            executor=self.executor, max_tool_calls=s.MAX_TOOL_CALLS_PER_INVESTIGATION,
            confidence_threshold=s.INVESTIGATION_CONFIDENCE_THRESHOLD, decision_margin=s.DECISION_MARGIN)
        self.active_practice: Optional[str] = None  # incident whose fault is in the simulator now; a new fault or a restart clears it
        self.eval_lock = threading.Lock()
        self.eval_thread: Optional[threading.Thread] = None

    _environments = None

    @property
    def environments(self):
        if self._environments is None:
            from integrations.env_runtime import EnvironmentManager
            self._environments = EnvironmentManager(self.store, self.settings.RCAI_SECRET_KEY)
        return self._environments

    def environment_of(self, investigation_id: str):
        row = self.store.load_investigation(investigation_id)
        if row is None:
            return None
        with self.store._lock:
            r = self.store._conn.execute("SELECT environment_id FROM incidents WHERE incident_id=?", (row["incident_id"],)).fetchone()
        return r[0] if r and r[0] else None

    def service_for_investigation(self, investigation_id: str):
        """Environment investigations must be advanced by their own service (registry, topology, executors)."""
        env_id = self.environment_of(investigation_id)
        return self.environments.service_for(env_id) if env_id else self.service

    def resume(self) -> list:
        from agent.runtime.orchestrator import RUNNABLE
        ids = self.store.resumable_investigations([p.value for p in RUNNABLE])
        for i in ids:
            svc = self.service_for_investigation(i)
            self.store.append_event(i, "RESUMED", {"owner": svc.owner_id})
            svc.submit(i)
        if ids:
            log.info("resumed %d investigation(s) after restart: %s", len(ids), ids)
        return ids


_runtime: Optional[Runtime] = None
_lock = threading.Lock()


def get_runtime() -> Runtime:
    global _runtime
    with _lock:
        if _runtime is None:
            _runtime = Runtime()
        return _runtime


def reset_runtime(rt: Any = None) -> None:
    global _runtime
    with _lock:
        _runtime = rt
