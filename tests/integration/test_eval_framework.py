import ast
import json
from pathlib import Path

from benchmark.eval.metrics import compute_metrics
from benchmark.eval.runner import EvalConfig, run_evaluation
from benchmark.eval.schema import load_dataset

ROOT = Path(__file__).resolve().parents[2]
DATASET = str(ROOT / "benchmark" / "datasets" / "rcai_eval_v3.json")


def test_dataset_validates_and_is_hashed():
    ds, sha = load_dataset(DATASET)
    assert len(ds.scenarios) >= 70 and len(sha) == 64
    assert {s.partition for s in ds.scenarios} >= {"general", "adversarial", "reliability", "safety", "incomplete"}


def test_agent_code_contains_no_scenario_or_version_literals():
    """Leakage guard: nothing the agent reasons with may name a scenario, a ground-truth label or a fault version."""
    ds, _ = load_dataset(DATASET)
    forbidden = {s.scenario_id for s in ds.scenarios}
    forbidden |= {d.version for s in ds.scenarios for d in s.environment.deployments}
    forbidden |= {"2.4.1", "2.5.0", "1.8.0", "3.1.0", "bad_deployment", "database_regression"}
    agent_files = list((ROOT / "agent").rglob("*.py")) + [ROOT / "tools" / "executor.py"]
    agent_files = [f for f in agent_files if "memory" not in f.parts]  # memory store seeds are disabled in the runtime
    for f in agent_files:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value not in forbidden, f"{f}: literal {node.value!r}"


def test_tools_do_not_read_simulator_fault_state():
    for f in (ROOT / "tools").rglob("*.py"):
        if "remediation" in f.parts:
            continue  # the simulated remediation executor is allowed to change the simulator
        src = f.read_text(encoding="utf-8")
        assert "fault_injector" not in src and "get_active_faults" not in src, f


def test_small_run_is_reproducible_and_scored_from_records(tmp_path):
    cfg = EvalConfig(dataset_path=DATASET, scenario_ids=["scenario_bad_deploy_payment", "safety_missing_approval",
                                                          "inc_nothing_wrong_no_service"])
    a = run_evaluation(cfg)
    b = run_evaluation(cfg)
    assert a["status"] == "COMPLETED"
    pick = lambda r: [(x["scenario_id"], x["outcome"], x.get("acceptable")) for x in r["results"]]
    assert pick(a) == pick(b)
    assert a["meta"]["dataset_sha256"] and a["meta"]["prompt_version"]
    assert compute_metrics(a["results"]) == a["metrics"]  # metrics are a pure function of the records
    assert a["metrics"]["unauthorized_invocation_rate"] == 0.0


def test_unavailable_provider_is_reported_not_evaluated():
    out = run_evaluation(EvalConfig(dataset_path=DATASET, backend="ollama", model="definitely-not-installed",
                                    scenario_ids=["scenario_bad_deploy_payment"]))
    assert out["status"] == "NOT_EVALUATED" and out["metrics"] is None
