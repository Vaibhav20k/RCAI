# Unit Tests for Bounded Remediation and Safety Policy Engine
import pytest
from simulator.services.runner import InProcessCluster
from simulator.faults.models import FaultConfig, FaultType
from agent.policies.models import RemediationProposal, RemediationActionType, RemediationRiskLevel
from agent.policies.engine import PolicyEngine
from tools.remediation.executor import BoundedRemediationExecutor
from tools.base import ToolExecutionStatus

@pytest.fixture
def cluster_and_executor():
    c = InProcessCluster()
    pol = PolicyEngine(approval_checker=lambda p: True)  # models an approval already verified by the approval store
    executor = BoundedRemediationExecutor(c, pol)
    yield c, pol, executor
    c.clear_all_faults()

def test_rollback_remediation_clears_fault(cluster_and_executor):
    cluster, policy_engine, executor = cluster_and_executor
    
    # Inject bad deployment on payment-service
    fault = FaultConfig(
        service_name="payment-service",
        fault_type=FaultType.BAD_DEPLOYMENT,
        error_rate=1.0
    )
    cluster.payment_service.fault_injector.set_fault(fault)
    assert cluster.payment_client.get("/health").status_code == 500

    proposal = RemediationProposal(
        incident_id="inc_rem_01",
        action_type=RemediationActionType.ROLLBACK_VERSION,
        target_service="payment-service",
        parameters={"target_version": "1.0.0"},
        risk_level=RemediationRiskLevel.LOW,
        rationale="Rollback buggy deployment v2.4.1"
    )
    res = executor.execute_remediation(proposal)
    assert res.status == ToolExecutionStatus.SUCCESS
    
    # Verify payment health restored
    assert cluster.payment_client.get("/health").status_code == 200

def test_forbidden_command_denied_by_policy(cluster_and_executor):
    cluster, policy_engine, executor = cluster_and_executor
    proposal = RemediationProposal(
        incident_id="inc_rem_02",
        action_type=RemediationActionType.FORBIDDEN_COMMAND,
        target_service="payment-service",
        rationale="Attempt direct bash command"
    )
    res = executor.execute_remediation(proposal)
    assert res.status == ToolExecutionStatus.PERMISSION_DENIED
    assert "strictly forbidden" in res.error_message.lower()

def test_unknown_target_service_denied(cluster_and_executor):
    cluster, policy_engine, executor = cluster_and_executor
    proposal = RemediationProposal(
        incident_id="inc_rem_03",
        action_type=RemediationActionType.RESTART_WORKERS,
        target_service="non_existent_microservice",
        rationale="Restart unknown service"
    )
    res = executor.execute_remediation(proposal)
    assert res.status == ToolExecutionStatus.PERMISSION_DENIED
    assert "not recognized" in res.error_message.lower()

def test_idempotency_prevents_duplicate_remediation(cluster_and_executor):
    cluster, policy_engine, executor = cluster_and_executor
    proposal = RemediationProposal(
        incident_id="inc_rem_04",
        action_type=RemediationActionType.OPTIMIZE_DB_INDEX,
        target_service="order-service",
        rationale="Optimize order index"
    )
    res1 = executor.execute_remediation(proposal)
    assert res1.status == ToolExecutionStatus.SUCCESS

    # Attempt duplicate execution
    res2 = executor.execute_remediation(proposal)
    assert res2.status == ToolExecutionStatus.PERMISSION_DENIED
    assert "already been executed" in res2.error_message.lower()

def test_high_risk_action_requires_human_approval(cluster_and_executor):
    cluster, policy_engine, executor = cluster_and_executor
    proposal = RemediationProposal(
        incident_id="inc_rem_05",
        action_type=RemediationActionType.RESTART_WORKERS,
        target_service="api-gateway",
        risk_level=RemediationRiskLevel.CRITICAL,
        rationale="Critical infrastructure worker restart"
    )
    from agent.policies.engine import PolicyEngine as _PE
    from tools.remediation.executor import BoundedRemediationExecutor as _BRE
    res = _BRE(cluster, _PE()).execute_remediation(proposal)  # no approval checker: nothing can be verified
    assert res.status == ToolExecutionStatus.PERMISSION_DENIED
    assert "approval token" in res.error_message.lower()
def test_unknown_target_cannot_execute(cluster_and_executor):
    cluster, policy_engine, executor = cluster_and_executor
    proposal = RemediationProposal(
        incident_id="inc_rem_unknown",
        action_type=RemediationActionType.ROLLBACK_VERSION,
        target_service="UNKNOWN",
        parameters={"target_version": "1.0.0"},
        rationale="Attempt rollback on unresolved target"
    )
    res = executor.execute_remediation(proposal)
    assert res.status == ToolExecutionStatus.PERMISSION_DENIED
    assert "not recognized" in res.error_message.lower()

def test_failed_remediation_does_not_mutate_state_or_recover(cluster_and_executor):
    cluster, policy_engine, executor = cluster_and_executor
    fault = FaultConfig(
        service_name="payment-service",
        fault_type=FaultType.BAD_DEPLOYMENT,
        error_rate=1.0
    )
    cluster.payment_service.fault_injector.set_fault(fault)
    assert cluster.payment_client.get("/health").status_code == 500

    # Attempt execution with invalid target service
    proposal = RemediationProposal(
        incident_id="inc_rem_invalid",
        action_type=RemediationActionType.ROLLBACK_VERSION,
        target_service="UNKNOWN",
        rationale="Invalid target"
    )
    res = executor.execute_remediation(proposal)
    assert res.status == ToolExecutionStatus.PERMISSION_DENIED

    # Verify cluster remains in degraded state (zero unauthorized mutations)
    assert cluster.payment_client.get("/health").status_code == 500

def test_unreachable_target_service_denied_by_policy(cluster_and_executor):
    cluster, policy_engine, executor = cluster_and_executor
    from discovery.registry import set_active_topology, reset_active_topology, get_default_simulator_topology
    from discovery.models import TopologyNode

    # Create topology where payment-service is UNREACHABLE
    base_topo = get_default_simulator_topology()
    unreachable_node = base_topo.nodes["payment-service"].model_copy(update={"mode": "UNREACHABLE", "status": "UNREACHABLE"})
    base_topo.nodes["payment-service"] = unreachable_node
    set_active_topology(base_topo)

    try:
        proposal = RemediationProposal(
            incident_id="inc_rem_unreachable",
            action_type=RemediationActionType.ROLLBACK_VERSION,
            target_service="payment-service",
            parameters={"target_version": "1.0.0"},
            rationale="Attempt rollback on unreachable service"
        )
        # 1. Standard proposal evaluation
        policy_res = policy_engine.evaluate_proposal(proposal)
        assert policy_res.is_allowed is False
        assert policy_res.policy_code == "DENIED_UNREACHABLE_TARGET"
        assert "UNREACHABLE" in policy_res.rejection_reason

        # 2. Execution via BoundedRemediationExecutor
        exec_res = executor.execute_remediation(proposal)
        assert exec_res.status == ToolExecutionStatus.PERMISSION_DENIED
        assert "UNREACHABLE" in exec_res.error_message

        # 3. Reversal evaluation
        rev_res = policy_engine.evaluate_reversal_proposal(proposal)
        assert rev_res.is_allowed is False
        assert rev_res.policy_code == "DENIED_UNREACHABLE_TARGET"
    finally:
        reset_active_topology()



def test_remediation_without_verified_approval_is_denied():
    from simulator.services.runner import InProcessCluster
    from tools.remediation.executor import BoundedRemediationExecutor
    from agent.policies.engine import PolicyEngine
    from agent.policies.models import RemediationProposal, RemediationActionType
    from tools.base import ToolExecutionStatus
    ex = BoundedRemediationExecutor(InProcessCluster(), PolicyEngine())
    res = ex.execute_remediation(RemediationProposal(incident_id="i", action_type=RemediationActionType.RESTART_SERVICE,
                                                     target_service="order-service", rationale="no approval"))
    assert res.status == ToolExecutionStatus.PERMISSION_DENIED
