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
