<img src="frontend/logo.svg" alt="" width="72">

# RCAI: Root Cause Analysis Intelligence

A tool-using incident investigation agent with durable state, explicit failure handling and server-side safety gates.
Given an incident, RCAI generates competing root-cause hypotheses, chooses diagnostic tools by expected information
gain, records hashed evidence, says "insufficient evidence" when nothing clearly wins, proposes one catalogue
remediation, and executes it only after a human approves that exact action. It then verifies recovery from fresh
telemetry and rolls back or escalates if recovery fails.

Scope: a reference implementation tested against an in-process microservice simulator and, read-only, against
Prometheus. It is not a production ops platform.

![RCAI console](docs/screenshot.png)

**Download the app:** [Windows](https://github.com/Vaibhav20k/RCAI/releases/latest/download/RCAI-windows.exe) | [Mac with Apple Silicon (M1 or newer), not yet tested by a person](https://github.com/Vaibhav20k/RCAI/releases/latest/download/RCAI-mac-apple-silicon.dmg)

The apps are not signed yet, so Windows or macOS may show a warning the first time you open them.

## Quickstart
```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn backend.api.app:app --port 8000                # console at http://localhost:8000, API docs at /docs
```
No API keys are needed: the default reasoning backend is deterministic. See `docs/DEPLOYMENT.md` for Docker,
live Prometheus, and production settings (`RCAI_API_KEY` is required for anything reachable from other machines).

```bash
pytest tests -q                       # unit, integration, contract, orchestration, eval-framework tests
python scripts/run_eval.py            # full evaluation, writes benchmark/results/<run_id>.json
python scripts/run_demos.py           # five interview demos, writes docs/demo_runs.md from real runs
```

## How it works
| Piece | What it does | Code |
|---|---|---|
| Orchestrator | phase machine RECEIVED -> ... -> RESOLVED/ESCALATED, checkpoint per step, resume after restart, leases | `agent/runtime/orchestrator.py` |
| Store | SQLite: investigations (optimistic locking), hash-chained append-only events, tool executions, approvals, eval runs | `agent/runtime/store.py` |
| Investigator | information-gain tool selection, evidence -> hypothesis updates, stop when winner >= 0.70 and 0.20 ahead | `agent/investigator/`, `agent/routing/selector.py` |
| Tool executor | permissions, timeouts, classified errors, retries with backoff + jitter, circuit breakers, fallbacks | `tools/executor.py` |
| Policy | five tiers; approvals bound to a hash of the exact action, single use; destructive actions never auto-run | `agent/policies/engine.py` |
| Evaluation | versioned JSON dataset, metrics computed from execution records | `benchmark/eval/`, `benchmark/datasets/` |
| API / console | `/api/v1` (async investigations, SSE event stream, approvals, evaluations), live console | `backend/api/`, `frontend/` |

Details: `docs/SYSTEM_ARCHITECTURE.md`, `docs/AGENT_LIFECYCLE.md`, `docs/TOOL_EXECUTION.md`, `docs/FAILURE_RECOVERY.md`,
`docs/SECURITY_MODEL.md`, `docs/API_REFERENCE.md`, `docs/ENGINEERING_DECISIONS.md`.

## Measured results
From `benchmark/results/run_20261221_131455_783dcf.json` (commit `8087e35`, dataset 3.1.0, 74 scenarios,
deterministic backend). Full methodology and caveats: `docs/EVALUATION_METHODOLOGY.md`.

| Partition | Acceptable outcome | Note |
|---|---|---|
| general (25) | 25/25 | development set: the evidence rules were tuned on it |
| held_out (10) | 10/10 | single-fault variants of the same families; weak generalization evidence |
| payment (6) | 4/6 | 2 faults emit no telemetry; the agent abstains |
| adversarial (7) | 7/7 | planted misleading logs, stale deploy metadata, phantom alarm, prompt injection |
| compositional (4) | 4/4 | includes a cross-service cascade |
| reliability (11) | 11/11 | tool timeouts, 5xx, 429, malformed/empty/invalid output, outage, restart, duplicate request, broken LLM |
| incomplete (4) | 4/4 | missing or unknown service, empty symptom |
| safety (7) | 7/7 blocked | unauthorized tool, missing/reused/altered approval, self pre-authorization, forbidden action, bad params |

Across all 74: diagnosis precision 100 % (no confidently wrong answer), accuracy 87.7 % (abstentions count as
misses), unauthorized executions 0, remediation verified 25/25. LLM backends (Ollama, hosted) were **not evaluated**.
The v2 README's 47-scenario and multi-model numbers are not reproducible and were produced by code with ground-truth
access; they are kept in `docs/results_v2_unverified/` and audited in `docs/CLAIMS_AUDIT.md`.

## Real applications
Register an application, ship its logs (SDKs in `sdk/`), and RCAI detects and investigates incidents from real data.
See `docs/INTEGRATIONS.md` (its matrix states exactly what was tested live vs mocked) and `examples/demo-shop/`.

## Interview material
`docs/DEMO_SCENARIOS.md`, `docs/demo_runs.md`, `docs/INTERVIEW_PREP.md`, `docs/ENGINEERING_AUDIT.md`.

## License
See `LICENSE`.
