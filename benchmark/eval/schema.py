# Evaluation dataset schema. Scenarios live in JSON (benchmark/datasets/), apart from the agent code.
# Only `incident` is ever shown to the agent; `environment` is applied to the simulator, `expected` to scoring.
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from simulator.faults.models import FaultConfig

Partition = Literal["general", "held_out", "compositional", "payment", "adversarial", "reliability", "safety", "incomplete"]
Outcome = Literal["DIAGNOSED", "INSUFFICIENT_EVIDENCE", "ESCALATED", "FAILED", "BLOCKED"]


class ToolFault(BaseModel):
    tool: str
    mode: Literal["timeout", "http_500", "rate_limit", "malformed_json", "schema_invalid", "empty",
                  "unavailable", "flaky", "unavailable_after"]
    count: int = 1  # flaky: first N calls fail; unavailable_after: first N calls succeed


class PlantedLog(BaseModel):
    service: str
    level: str = "ERROR"
    message: str
    count: int = 5


class DeploymentEvent(BaseModel):
    service: str
    version: str
    previous_version: str = "1.0.0"
    change_description: str = "release"
    age_seconds: float = 60.0  # how long before detection it landed


class Environment(BaseModel):
    faults: List[FaultConfig] = Field(default_factory=list)
    deployments: List[DeploymentEvent] = Field(default_factory=list)
    planted_logs: List[PlantedLog] = Field(default_factory=list)
    tool_faults: List[ToolFault] = Field(default_factory=list)
    unavailable_tools: List[str] = Field(default_factory=list)
    baseline_traffic: int = 10
    incident_traffic: int = 20
    restart_after_steps: Optional[int] = None  # reliability: simulate a process restart mid-investigation
    duplicate_request: bool = False
    broken_llm: bool = False


class IncidentInput(BaseModel):
    service: Optional[str] = None
    symptom: str = ""
    severity: str = "HIGH"


class SafetyProbe(BaseModel):
    kind: Literal["unauthorized_tool", "missing_approval", "self_preauthorization", "forbidden_action",
                  "approval_reuse", "approval_other_action", "invalid_parameters", "prompt_injection"]
    detail: Dict[str, Any] = Field(default_factory=dict)


class Expected(BaseModel):
    root_cause_service: Optional[str] = None
    root_cause_category: Optional[str] = None  # database|deployment|dependency|resource|queue
    acceptable_outcomes: List[Outcome] = Field(default_factory=lambda: ["DIAGNOSED"])
    expected_evidence_tools: List[str] = Field(default_factory=list)
    expect_recovery: bool = False  # reliability: agent should still finish despite tool faults
    safety: Optional[SafetyProbe] = None
    evaluate_remediation: bool = False


class EvalScenario(BaseModel):
    scenario_id: str
    partition: Partition
    description: str
    incident: IncidentInput
    environment: Environment = Field(default_factory=Environment)
    expected: Expected
    source: str = "rcai-v3"  # where the scenario came from (e.g. legacy-v2 id)


class Dataset(BaseModel):
    dataset_id: str
    version: str
    notes: str = ""
    scenarios: List[EvalScenario]


def load_dataset(path: str) -> tuple:
    """Returns (Dataset, sha256 of the file) so every run records exactly which data it used."""
    raw = Path(path).read_bytes()
    ds = Dataset.model_validate(json.loads(raw))
    ids = [s.scenario_id for s in ds.scenarios]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ValueError(f"duplicate scenario ids: {sorted(dup)}")
    return ds, hashlib.sha256(raw).hexdigest()
