# RCAI v3 hardening: progress log

Working branch: `rcai-v3-hardening` (cloned from github.com/Vaibhav20k/RCAI @ 11b6b30). Nothing pushed.

## Baseline (before any change, 2026-12-21)
- `pytest tests/` per file, 90 s cap per file: **179 passed, 3 failed, 1 file not finished**.
  - Failed (Windows host only): `test_live_toy_services_e2e_with_real_unix_socket` (needs a unix socket),
    `test_install_script_dry_run_execution`, `test_install_script_auto_confirm_flag` (run `install.sh` with bash).
  - `tests/unit/test_research_artifacts.py` ran longer than 90 s (it executes the whole legacy benchmark).

## Done
- Phase 1 audit: see `docs/ENGINEERING_AUDIT.md`.
- Agent foundation: `agent/runtime/` (SQLite store, hash-chained append-only events, optimistic locking, leases,
  idempotency keys, approvals), `agent/runtime/orchestrator.py` (explicit phase machine, checkpoint per step, resume).
- Tool reliability: `tools/executor.py` (authorization, timeouts, classified errors, bounded retries with backoff and
  jitter, circuit breakers, fallbacks, output/integrity validation, redacted execution records).
- De-leaking: tools no longer read simulator fault state; agent rules (`agent/investigator/evidence_rules.py`) contain
  no scenario ids or version strings (enforced by `tests/integration/test_eval_framework.py`).
- Simulator realism: realistic error text per fault, CPU counter, slow-query logs, per-scenario telemetry reset,
  remediation only cures matching fault types, metrics parser bug (last labelset only) fixed.
- Evaluation: `benchmark/datasets/rcai_eval_v3.json` (73 scenarios, 8 partitions), `benchmark/eval/` runner + metrics,
  `scripts/run_eval.py`. Results go to `benchmark/results/` and the store.
- Security: approvals bound to an action hash, single-use (APPROVED -> CONSUMED -> EXECUTED), self-declared
  pre-authorization rejected, destructive actions never auto-run, catalogue parameter bounds, API key on mutations.
- API: `/api/v1` (envelope, async investigations, SSE from persisted events, evidence, executions, approvals, resume,
  evaluations, overview, config, audit verify), legacy routes adapted, `/metrics`.
- Frontend: live SSE event feed, backend-driven remediation panel, evaluation dashboard from recorded runs.

## Known gaps / decisions
- Rules were tuned while looking at the `general` partition; its score is development-set accuracy.
- A timed-out tool call's thread keeps running (Python cannot kill threads); recorded as a shortcut.
- The legacy v2 benchmark modules (`benchmark/evaluators/*`) are kept for their tests but are no longer the source of any
  displayed number.

## Phase 1 status (committed cbbf032)
- Full suite 220 passed / 1 order-dependent failure (fixed in cbbf032) / 3 deselected (Linux-only).
- Eval runs recorded: run_20261221_130743_270f60 (be857f8), run_20261221_131455_783dcf (8087e35).
- Bug found after first run via demo 4 (double-counted deployment) -> fixed + regression scenario (dataset 3.1.0).

## Phase 2 (real-world integration)
- Done: environment registry, Fernet secrets, log upload/ingest/normalization/redaction/dedupe, SSRF-safe HTTP
  diagnostics, Loki/ES/Datadog/Prometheus connectors (mock-tested), env tool registry, per-env investigation service,
  detection/correlation, scheduled checks, webhook trigger, facts/inferences report, Environments tab, Python/Node SDKs,
  demo shop + compose, real local E2E (3 faults), docs/INTEGRATIONS.md.
- Not done: Docker Compose demo not executed (daemon not running); provider connectors not verified against real
  accounts; Datadog metrics / CloudWatch / Grafana API / OTLP receiver not implemented.
- Flaky under full-suite load (once): `test_auto_execution_end_to_end_alert_webhook_flow`. Passes alone and in the
  integration-only run. Suspected cause: fixed 150 ms p95 bound in simulated outcome verification; raised to 200 ms.
  Not proven to be the cause.
