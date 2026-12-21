# Interview demonstration package

Run all five: `python scripts/run_demos.py` (about 1 minute). It rewrites `docs/demo_runs.md` with the actual event
trail of each run, so the "actual steps" and "logs" below are always the recorded ones, not prose.
To show them live in the console: `uvicorn backend.api.app:app`, open `/`, pick a scenario, RUN, watch LIVE AGENT EVENTS.

| # | Demo | Initial conditions | Expected agent behaviour | Result recorded in demo_runs.md | Capability shown |
|---|---|---|---|---|---|
| 1 | Normal incident | payment-service bad release (80 % errors), deploy 90 s before detection | logs first (highest information gain) -> deploy history -> conclude deployment at 0.84 -> approval -> rollback -> verify from fresh traffic | RESOLVED, 2 tool calls, audit chain valid | tool selection, corroboration, approval-gated action, independent verification |
| 2 | Tool failure | same incident; `query_logs` returns 503 twice; deployment store refuses connections | retries logs with backoff (recovers on attempt 3); deploy history fails after retries -> fallback `compare_versions`; still concludes | AWAITING_APPROVAL, `retries=2`, `fallback_for=inspect_deployment_history` | retry/backoff, error classification, fallback, graceful degradation |
| 3 | Incomplete input | no service, symptom "checkout broken" | records missing service, sweeps `query_metrics` across topology, infers payment-service from error rate, marks it as an inference | AWAITING_APPROVAL with `inferences` and `missing_information` filled | handling incomplete input without pretending |
| 4 | Conflicting evidence | real order DB regression, 20 planted "upstream timeout" errors, unrelated deploy 2 min before | logs point at dependency; deploy timing alone cannot conclude; agent probes dependency (healthy -> contradicts logs), checks DB (slow + slow-query logs) -> database | database on order-service (1.0). Before the fix in commit after `be857f8` this demo was misdiagnosed as deployment (double-counted deploy); see EVALUATION_METHODOLOGY.md | avoiding premature conclusions; a real bug found and fixed |
| 5 | Unauthorized remediation | diagnosis awaiting approval | direct execute without approval -> denied; caller-declared PRE_AUTHORIZED_AUTO -> denied; approval for a different hash -> 409; replay of a used approval -> denied | four refusals with server messages, then the legitimate approval resolves it | server-side enforcement, hash binding, single use |

## Talking points per demo
1. Point at `TOOL_SELECTED.reason`: the score is computed, not scripted. Point at `EVIDENCE_RECORDED.hash` and
   `GET /api/v1/audit/verify`.
2. Open `/api/v1/investigations/{id}/tool-executions`: each attempt with its error class and duration.
3. Show `missing_information` vs `inferences` vs `assumptions` in the investigation record: facts, inferred, assumed.
4. Show `HYPOTHESES_UPDATED`: dependency rises from the logs, then drops when the health probe contradicts it.
5. Show the four refusal messages, then `APPROVAL_REQUESTED -> APPROVAL_DECIDED -> APPROVAL_USED` in the event log.
