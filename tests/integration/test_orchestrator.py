import threading

import pytest

from agent.runtime.orchestrator import InvalidTransition, InvestigationService, Phase
from agent.runtime.store import ConcurrencyError, RCAIStore
from benchmark.eval.runner import EvalConfig, apply_environment, build_service
from benchmark.eval.schema import EvalScenario
from backend.incidents.models import Incident


def scenario(**over):
    base = {"scenario_id": "t", "partition": "general", "description": "bad deploy",
            "incident": {"service": "payment-service", "symptom": "Payment API returning HTTP 500", "severity": "CRITICAL"},
            "environment": {"faults": [{"service_name": "payment-service", "fault_type": "bad_deployment", "error_rate": 0.8}],
                            "deployments": [{"service": "payment-service", "version": "4.2.0", "age_seconds": 60}]},
            "expected": {"root_cause_service": "payment-service", "root_cause_category": "deployment"}}
    base.update(over)
    return EvalScenario.model_validate(base)


@pytest.fixture
def setup():
    sc = scenario()
    cluster = apply_environment(sc, 42)
    store = RCAIStore(":memory:")
    svc = build_service(sc, EvalConfig(), cluster, store, None)
    return sc, cluster, store, svc


def incident(sc):
    return Incident(scenario_id="t", service=sc.incident.service, symptom=sc.incident.symptom)


def test_full_lifecycle_requires_approval_then_resolves(setup):
    sc, cluster, store, svc = setup
    inv = svc.create(incident(sc))
    rec = svc.run(inv)
    assert rec.phase == Phase.AWAITING_APPROVAL
    assert rec.report.root_cause_decision.root_cause_category.value == "deployment"
    assert not [e for e in store.list_executions(inv) if e["tool_name"].startswith("remediation.")]  # nothing ran yet
    rec = svc.decide(inv, rec.approval_id, rec.action_hash, True, "tester")
    rec = svc.run(inv)
    assert rec.phase == Phase.RESOLVED
    types = [e["type"] for e in store.list_events(inv)]
    for t in ("HYPOTHESES_GENERATED", "TOOL_EXECUTED", "EVIDENCE_RECORDED", "DIAGNOSIS", "APPROVAL_REQUESTED",
              "APPROVAL_DECIDED", "APPROVAL_USED", "REMEDIATION_EXECUTED", "VERIFICATION_RESULT"):
        assert t in types, t
    assert store.verify_chain()["valid"]


def test_recent_release_alone_is_not_a_diagnosis():
    # the gateway has no database or queue, so deployment starts at 0.42 and timing alone lifts it to 0.67
    sc = scenario(incident={"service": "api-gateway", "symptom": "False alarm, nothing is failing"},
                  environment={"deployments": [{"service": "api-gateway", "version": "9.9.9", "age_seconds": 60}]}, expected={})
    svc = build_service(sc, EvalConfig(), apply_environment(sc, 42), RCAIStore(":memory:"), None)
    rec = svc.run(svc.create(incident(sc)))
    assert rec.phase == Phase.INSUFFICIENT_EVIDENCE
    assert rec.proposal is None
    assert "DEPLOY_TIMING_ONLY" in rec.report.root_cause_decision.description


def test_rejection_ends_investigation_without_side_effects(setup):
    sc, cluster, store, svc = setup
    inv = svc.create(incident(sc))
    rec = svc.run(inv)
    rec = svc.decide(inv, rec.approval_id, rec.action_hash, False, "tester")
    assert rec.phase == Phase.REJECTED
    assert cluster.get_service_map()["payment-service"].fault_injector.get_active_faults()


def test_crash_and_resume_does_not_repeat_completed_tools(setup):
    sc, cluster, store, svc = setup
    inv = svc.create(incident(sc))
    while svc.load(inv).state.current_step < 1:
        svc.advance(inv)
    calls_before = len(store.list_executions(inv))
    svc2 = build_service(sc, EvalConfig(), cluster, store, None)  # new process objects, same durable state
    assert inv in store.resumable_investigations([p.value for p in (Phase.INVESTIGATING, Phase.HYPOTHESIZING, Phase.VALIDATING)])
    rec = svc2.run(inv)
    assert rec.phase == Phase.AWAITING_APPROVAL
    tools = [a.tool_name for a in rec.state.action_history]
    assert len(tools) == len(set(tools))  # no tool repeated after the restart
    assert len(store.list_executions(inv)) >= calls_before


def test_invalid_transition_is_rejected(setup):
    sc, cluster, store, svc = setup
    inv = svc.create(incident(sc))
    rec = svc.load(inv)
    with pytest.raises(InvalidTransition):
        svc._goto(rec, Phase.RESOLVED, [], "skip everything")


def test_concurrent_runs_cannot_both_hold_the_investigation(setup):
    sc, cluster, store, svc = setup
    inv = svc.create(incident(sc))
    assert store.acquire_lease(inv, "other-worker")
    with pytest.raises(ConcurrencyError):
        svc.run(inv)


def test_approval_for_different_action_is_refused(setup):
    sc, cluster, store, svc = setup
    inv = svc.create(incident(sc))
    rec = svc.run(inv)
    with pytest.raises(PermissionError):
        svc.decide(inv, rec.approval_id, "0" * 64, True, "attacker")


def test_inflight_remediation_after_crash_is_escalated_not_retried(setup):
    sc, cluster, store, svc = setup
    inv = svc.create(incident(sc))
    rec = svc.run(inv)
    svc.decide(inv, rec.approval_id, rec.action_hash, True, "tester")
    rec = svc.load(inv)
    # simulate: process died after recording the remediation start but before its result
    store.start_execution("exe_crash", inv, f"{inv}:remediation:{rec.action_hash}", "remediation.x", "")
    rec = svc.run(inv)
    assert rec.phase == Phase.ESCALATED and "outcome unknown" in rec.escalation_reason


def test_missing_service_is_inferred_from_telemetry():
    sc = scenario(incident={"service": None, "symptom": "checkout failing with errors"})
    cluster = apply_environment(sc, 42)
    store = RCAIStore(":memory:")
    svc = build_service(sc, EvalConfig(), cluster, store, None)
    rec = svc.run(svc.create(Incident(scenario_id="t", service="", symptom=sc.incident.symptom)))
    assert any("inferred" in i for i in rec.inferences)
    assert rec.incident.service == "payment-service"
