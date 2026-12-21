# README claims audit (v2 README at 11b6b30 vs code)

| Original claim | Verdict | Evidence |
|---|---|---|
| "Evaluated against a 47-scenario benchmark across 4 partitions" | **Misleading.** 47 scenarios existed; the stored result file covered 5; the "compositional" held-out scenarios were single-fault. | `docs/results_v2_unverified/benchmark_comparison.json` (5 scenarios); `benchmark/scenarios/held_out.py` |
| Multi-model table: GPT-4o 86.7 %, phi4-mini 60 %, qwen3 25 %, rules 40 % on "15-scenario core suite" | **Not reproducible from code.** The harness evaluated the one-shot baseline (not the RCAI loop) and named llama3:8b / mixtral; the JSON values are round numbers with no run metadata. Treat as unverified. | `benchmark/evaluators/llm_benchmark.py`, `docs/results_v2_unverified/llm_benchmark_comparison.json` |
| "160 unit and integration tests passing in CI (100 %)" | **Inaccurate.** No CI workflow existed. Local baseline on Windows: 179 passed, 3 failed (platform), 1 file over 90 s. | baseline in `docs/PROGRESS.md` |
| "Isolates the verified root cause with cryptographic SHA-256 provenance" | **Overstated.** 16-hex truncated, non-canonical hash, never recomputed. | old `observability/models.py` |
| "Approval required for all catalogued playbooks" | **False server-side.** Only HIGH/CRITICAL needed a token; the console modal was the only gate. | old `agent/policies/engine.py` |
| "Arbitrary bash ... structurally blocked"; "No subprocess" | **Partly.** No arbitrary commands are accepted, but live executors call kubectl/docker via `subprocess.run` with argument lists. | `tools/remediation/live_executor.py` |
| "Independent live outcome verification" | **Partly.** Live path probes HTTP; simulated path required the simulator's fault count to be 0. | old `agent/verification/outcome.py` |
| "Zero manual topology configuration" drop-in | **Not verified here.** Docker discovery code exists; its real-socket test cannot run on Windows. | `tests/integration/test_docker_discovery_adapter.py` |
| External validation on Google Online Boutique | **False.** In-memory dict of metrics. | `simulator/external/adapter.py` |
| `:ro` docker socket "cryptographically prevents" container control | **False.** `:ro` does not restrict the Docker API. Comment corrected. | `docker-compose.snippet.yml` |
| "Compensating rollback" on failed verification | **Partly.** Implemented for live executors via `trigger_reversal`; the Docker reversal is a no-op. | `tools/remediation/live_executor.py` |

## What can be claimed now (measured)
All numbers come from `benchmark/results/` runs whose metadata pins commit, dataset hash and config.

- First v3 run (commit `be857f8`, dataset 3.0.0, 73 scenarios): 71/73 acceptable outcomes, 0 confident wrong
  diagnoses, 0 unauthorized executions, 25/25 general (development set), 10/10 held-out (single-fault variants).
- Second v3 run after the double-counting fix (dataset 3.1.0, 74 scenarios): see EVALUATION_METHODOLOGY.md.
- The 47-scenario v2 numbers and the multi-model table are **previously recorded, not reproduced**, and are not shown in
  the console.
- LLM backends: **not evaluated** in v3.

## Original vs improved, in one breath
The original showed perfect-looking scores because the agent's tools read the injected fault and its rules matched the
scenarios' version strings; state was in memory and approvals were a UI button. v3 removes every ground-truth path
(enforced by tests), persists and resumes investigations, handles tool failures explicitly, enforces approvals on the
server, and measures itself on a dataset that includes failing tools, incomplete input, adversarial evidence and safety
probes. The measured difference: honest accuracy is lower on hard partitions, but precision is 100 % with explicit
abstention, every safety probe is blocked, and every reliability scenario completes.
