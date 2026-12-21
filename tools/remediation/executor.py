# Bounded Remediation Tools and Executor
import time
from typing import Dict, Any, Optional
from tools.base import BaseTool, ToolResult, ToolExecutionStatus, ToolPermission
from agent.policies.models import RemediationProposal, RemediationActionType
from agent.policies.engine import PolicyEngine
from simulator.services.runner import InProcessCluster
from observability.deployments.store import global_deployment_store, DeploymentRecord
from observability.models import NormalizedEvidence, EvidenceSource, EvidenceType

from simulator.faults.models import FaultType

CURES = {
    RemediationActionType.ROLLBACK_VERSION: {FaultType.BAD_DEPLOYMENT},
    RemediationActionType.ROLLBACK_DEPLOY: {FaultType.BAD_DEPLOYMENT},
    RemediationActionType.TOGGLE_FEATURE_FLAG: {FaultType.BAD_DEPLOYMENT},
    RemediationActionType.OPTIMIZE_DB_INDEX: {FaultType.DATABASE_REGRESSION},
    RemediationActionType.RESTART_SERVICE: {FaultType.RESOURCE_SATURATION, FaultType.DATABASE_REGRESSION},
    RemediationActionType.RESTART_WORKERS: {FaultType.RESOURCE_SATURATION, FaultType.QUEUE_BACKLOG, FaultType.DATABASE_REGRESSION},
    RemediationActionType.CIRCUIT_BREAKER: {FaultType.DEPENDENCY_LATENCY},
    RemediationActionType.SCALE_WORKERS: {FaultType.QUEUE_BACKLOG, FaultType.RESOURCE_SATURATION},
    RemediationActionType.SCALE_REPLICAS: {FaultType.QUEUE_BACKLOG, FaultType.RESOURCE_SATURATION},
    RemediationActionType.FLUSH_CACHE: set(),
}


class BoundedRemediationExecutor:
    def __init__(self, cluster: InProcessCluster, policy_engine: Optional[PolicyEngine] = None):
        self.cluster = cluster
        self.policy_engine = policy_engine or PolicyEngine()

    def execute_remediation(self, proposal: RemediationProposal) -> ToolResult:
        t0 = time.perf_counter()
        
        # 1. Enforce Policy check (deterministic safety boundary)
        policy_res = self.policy_engine.evaluate_proposal(proposal)
        if not policy_res.is_allowed:
            return ToolResult(
                tool_name=proposal.action_type.value,
                status=ToolExecutionStatus.PERMISSION_DENIED,
                error_message=policy_res.rejection_reason,
                duration_ms=(time.perf_counter() - t0) * 1000.0
            )

        if policy_res.requires_human_approval:
            return ToolResult(
                tool_name=proposal.action_type.value,
                status=ToolExecutionStatus.PERMISSION_DENIED,
                error_message=f"Action requires human approval token: {policy_res.approval_token}",
                duration_ms=(time.perf_counter() - t0) * 1000.0
            )

        # 2. Execute bounded remediation against cluster services
        service_obj = self.cluster.get_service_map().get(proposal.target_service)
        if not service_obj:
            return ToolResult(
                tool_name=proposal.action_type.value,
                status=ToolExecutionStatus.ERROR,
                error_message=f"Service {proposal.target_service} not found in cluster",
                duration_ms=(time.perf_counter() - t0) * 1000.0
            )

        action = proposal.action_type
        # Simulated effect: an action only cures the fault types it would cure in reality, so a wrong
        # remediation leaves the system degraded and post-verification catches it.
        target = service_obj
        if action == RemediationActionType.CIRCUIT_BREAKER:
            target = self.cluster.get_service_map().get("dependency-service") or service_obj
        elif action in (RemediationActionType.SCALE_WORKERS, RemediationActionType.SCALE_REPLICAS) and \
                not any(f.fault_type in CURES[action] for f in service_obj.fault_injector.get_active_faults()):
            target = self.cluster.get_service_map().get("worker-service") or service_obj
        for f in target.fault_injector.get_active_faults():
            if f.fault_type in CURES.get(action, set()):
                target.fault_injector.set_fault(f.model_copy(update={"enabled": False}))

        if action in [RemediationActionType.ROLLBACK_VERSION, RemediationActionType.ROLLBACK_DEPLOY]:
            target_version = proposal.parameters.get("target_version", "1.0.0")
            service_obj.version = target_version
            global_deployment_store.record_deployment(
                DeploymentRecord(
                    deployment_id=f"rollback_{proposal.target_service}_{int(time.time())}",
                    service=proposal.target_service,
                    version=target_version,
                    status="ROLLED_BACK",
                    change_description=f"Automated rollback for incident {proposal.incident_id}"
                )
            )

        self.policy_engine.record_execution(proposal)
        duration_ms = (time.perf_counter() - t0) * 1000.0
        auth_mode_str = proposal.authorization_mode.value
        
        ev = NormalizedEvidence.create(
            source=EvidenceSource.DEPLOYMENTS,
            evidence_type=EvidenceType.DEPLOYMENT_EVENT,
            summary=f"[{auth_mode_str}] Executed bounded remediation {proposal.action_type.value} on {proposal.target_service}",
            data={
                "proposal_id": proposal.proposal_id,
                "action": proposal.action_type.value,
                "target": proposal.target_service,
                "authorization_mode": auth_mode_str
            },
            query=f"remediation.execute({proposal.action_type.value})",
            collector="BoundedRemediationExecutor",
            reliability=1.0
        )
        return ToolResult(
            tool_name=proposal.action_type.value,
            status=ToolExecutionStatus.SUCCESS,
            evidence=[ev],
            raw_output={"status": "EXECUTED", "proposal_id": proposal.proposal_id, "authorization_mode": auth_mode_str},
            duration_ms=duration_ms
        )
