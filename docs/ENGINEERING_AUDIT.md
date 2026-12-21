# RCAI engineering audit (Phase 1, before changes)

Audited commit: `11b6b30` (github.com/Vaibhav20k/RCAI). Every finding below was checked in code, not taken from the README.

## 1. Implemented vs documented

| Claim (README / docs) | What the code actually did |
|---|---|
| "Active epistemic investigation", "Bayesian-style updates" | Additive keyword scoring in `ActiveInvestigator._process_tool_evidence` (fixed +0.60 / -0.30 weights). |
| LLM-driven diagnosis | LLM only proposed initial hypotheses (and was off by default). All scoring and the stop decision were deterministic string matching. |
| Tools query telemetry | `query_db_metrics` and `query_metrics` read the simulator's `fault_injector.get_active_faults()`: the tool looked up the injected answer. |
| Held-out generalization | Deployment rule hardcoded `"2.4.1","2.5.0","1.8.0","3.1.0","canary"`, the bad versions used by scenarios, including held-out ones. |
| 47-scenario benchmark | Saved `benchmark_comparison.json` covered 5 scenarios; the "held-out compositional" scenarios each injected a single fault. |
| Model comparison table | `llm_benchmark.py` ran the one-shot baseline, not the RCAI loop, and named different models (llama3/mixtral) than the published JSON (phi4-mini/qwen3). |
| Provenance rate 100%, unsupported claims 0% | Hardcoded constants in `BenchmarkRunner` (`evidence_provenance_rate=1.0`, `unsupported_claim_rate=0.0`, baselines 0.5). |
| SHA-256 provenance verified | `sha256(str(data))[:16]`, non-canonical; "verification" checked only that the field was non-empty. |
| Human approval required | Server allowed LOW/MEDIUM-risk actions with no approval; the approval was only a frontend modal. Any caller could set `authorization_mode=PRE_AUTHORIZED_AUTO`. |
| External validation on Google Online Boutique | `ExternalEnvironmentAdapter` is an in-memory dict of hardcoded metrics. |
| Incident detection | `IncidentDetector` flagged services with `active_faults > 0` (simulator ground truth). |
| Outcome verification | Simulated verification required `active_faults == 0` (ground truth), not recovered telemetry. |
| `/api/benchmark/summary` | Served precomputed JSON as `VALIDATED`, with a literal `"test_suite_status": "95/95 PASSING"`. |
| Adversarial scenarios | Parameters like `spurious_network_warning`, `conflicting_timestamp` had no effect in the simulator. |

## 2. Deterministic vs LLM
Everything that decides is deterministic: scoring, tool choice, stop rule, verification, policy. LLMs (Ollama/hosted) can
generate the initial hypotheses and pick a playbook from the catalogue; both outputs are schema-validated and filtered.

## 3. Hardcoded benchmarks / expected outcomes
See table rows above (version list, evaluator constants, precomputed JSON, frontend literals `47`, `VALIDATED`, `95/95 PASS`,
`ENGINE: OLLAMA (phi4-mini)`).

## 4. Tool selection
Static map category -> one tool, ordered by distance from 0.5, plus a memory store seeded with benchmark scenario ids.

## 5. State between steps
In-memory dicts in `backend/api/app.py`. Lost on restart; budget used wall-clock time; no resume; no locking.

## 6. Tool failure handling
Tools caught their own exceptions and returned `EVIDENCE_SOURCE_UNAVAILABLE`. No retries, timeouts, breakers or fallbacks;
the loop treated a failure as "no evidence" and moved on. The Prometheus client turned connection errors into empty
results, and the live adapter filled missing metrics with defaults (`p95=15ms`).

## 7. Provenance
Truncated, non-canonical hash, never recomputed. It proved nothing about tampering.

## 8. Permission enforcement at the tool boundary
`ToolPermission` existed on tools but nothing checked it before `tool.execute`.

## 9. Frontend state
Investigation results were real backend responses, but the remediation panel derived the action client-side and showed
a hardcoded "PASS / APPROVED" policy table; benchmark KPIs were literals; SSE endpoint existed but was unused.

## 10. Complexity / fragility
- `MetricsCollector` kept only the last labelset per metric name, so error rates were computed from one label combo.
- Investigations were synchronous inside HTTP handlers.
- Metrics/logs/versions were never reset between scenarios.
- Frontend API base hardcoded to port 8000.

## Prioritized roadmap (as executed)
**Critical architecture**: persistent state + explicit lifecycle + resume; tool execution layer; remove ground-truth access.
**Reliability**: retries/backoff/jitter, breakers, timeouts, fallbacks, classified errors, idempotent replay.
**Security**: server-side approval bound to action hash, single use; reject self-declared pre-authorization; API key;
canonical evidence hashing + hash-chained append-only audit log; catalogue parameter bounds; CORS without wildcard.
**Evaluation**: JSON dataset with partitions incl. reliability/safety/incomplete; metrics from records; NOT_EVALUATED when absent.
**Product/UX**: live SSE feed of persisted events; backend-driven remediation; evaluation dashboard from runs.
**Optional / not done**: LangGraph migration (rejected, see ENGINEERING_DECISIONS.md), OpenTelemetry tracing export,
Postgres, multi-tenant auth.
