# Agent lifecycle

Code: `agent/runtime/orchestrator.py` (phases), `agent/investigator/loop.py` (one investigation step),
`agent/runtime/store.py` (persistence).

```mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> VALIDATING
    VALIDATING --> HYPOTHESIZING: incident usable (service known or inferred)
    VALIDATING --> INSUFFICIENT_EVIDENCE: no service and no anomalous telemetry
    HYPOTHESIZING --> INVESTIGATING
    INVESTIGATING --> INVESTIGATING: one tool call per step
    INVESTIGATING --> DIAGNOSING: conclusive / budget / no useful tool left
    DIAGNOSING --> INSUFFICIENT_EVIDENCE: unknown or ambiguous
    DIAGNOSING --> ESCALATED: no playbook or policy rejects it
    DIAGNOSING --> AWAITING_APPROVAL: human approval needed (default)
    DIAGNOSING --> EXECUTING: pre-authorized by server config (non-destructive only)
    AWAITING_APPROVAL --> EXECUTING: approved (hash matches)
    AWAITING_APPROVAL --> REJECTED
    EXECUTING --> VERIFYING
    EXECUTING --> ESCALATED: execution failed / unknown after crash
    VERIFYING --> RESOLVED: telemetry recovered
    VERIFYING --> ROLLED_BACK: not recovered, reversal attempted, escalated
```

Any phase can go to `FAILED` on an internal error (the exception text is stored, nothing is swallowed).

## The 18 required steps and where they happen
| # | Step | Where |
|---|---|---|
| 1-2 | receive, validate, normalize | `_do_received`, `_do_validating` (window default, symptom length, service in topology) |
| 3 | identify missing info | `missing_information`, `assumptions`, `inferences` on the record |
| 4 | discover tools/capabilities | registry + `TOOL_INFORMS`; topology for valid services; service sweep when missing |
| 5-6 | competing hypotheses + priors | `HypothesisGenerator` (LLM optional, deterministic fallback) |
| 7 | choose most useful tool | `EvidenceSelector` information-gain score |
| 8-9 | execute + validate | `ToolExecutor` (auth, timeout, retries, schema + hash check) |
| 10 | store evidence + provenance | evidence in state; `EVIDENCE_RECORDED` event with hash in the chained log |
| 11 | update hypotheses | `evidence_rules.assess` -> support / contradict, emergent hypotheses |
| 12 | continue? | `is_conclusive` (>=0.70 and 0.20 margin) or budget |
| 13 | diagnose or report insufficiency | `RootCauseVerifier` (threshold, ambiguity, recomputed hashes) |
| 14 | recommend remediation | `PlaybookSelector` (catalogue only, bounded params) |
| 15 | approval | `approvals` table, hash-bound, single use |
| 16 | execute | remediation executor behind `PolicyEngine` |
| 17 | verify independently | `RemediationOutcomeVerifier` from fresh telemetry |
| 18 | rollback / escalate | `ROLLED_BACK` / `ESCALATED` with reason |

## Persisted state
`InvestigationRecord` (JSON in `investigations.state_json`): incident view, phase, hypothesis set, evidence store, every
action (tool, args, reason, execution id, error class, retries, attempts, assessments), budget incl. `active_seconds`,
confidence history per step, report, proposal, approval id + action hash, outcome, phase history, escalation reason.

## Resume
On startup (`RCAI_RESUME_ON_STARTUP=true`) every investigation in a runnable phase whose lease expired is resubmitted.
A tool call with a recorded successful result is replayed from the store by idempotency key; an unfinished read-only
call is re-run; an unfinished remediation is escalated.
