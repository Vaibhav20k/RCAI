# Interview preparation (answers point at real code)

## RCAI in one paragraph
An incident arrives. RCAI writes it to a durable store, checks what is missing, generates competing explanations
(database, deployment, dependency, resource, queue), and then repeatedly picks the diagnostic tool that can best
separate the explanations it is still unsure about. Every tool call goes through one executor that enforces
permissions, timeouts, retries and circuit breakers. Each observation becomes hashed evidence that raises or lowers
hypotheses. It stops when one explanation clearly wins or the budget runs out, and says "insufficient evidence" when
nothing wins. It then proposes one catalogue action; a human approves that exact action (bound by hash); the server
executes it once and checks recovery from fresh telemetry, rolling back and escalating if it did not work.

## Why this architecture
See `ENGINEERING_DECISIONS.md`. Short version: a phase machine with a checkpoint per step gives resumability and an
audit trail; the reasoning core is deterministic so it is testable; the LLM is optional and cannot change permissions.
LangGraph was considered and not used: the workflow is linear with one loop and one pause, and the hard parts
(approval binding, crash-safe side effects, leases) are custom either way.

## How state is maintained
`InvestigationRecord` (pydantic) is saved as JSON in SQLite after every step together with its events, in one
transaction with a version check (`agent/runtime/store.py::save_investigation`). Budget uses `active_seconds` so a
restart does not expire it. On startup `resume_all()` picks up non-terminal investigations whose lease expired.

## How tools are selected
`agent/routing/selector.py`: for each unused tool, sum `1 - |confidence - 0.5| * 2` over the open hypotheses it can
inform (`TOOL_INFORMS`), divide by tool cost, take the best. Logs inform everything, so they usually go first.

## How confidence is updated
`agent/investigator/evidence_rules.py` turns observations into support/contradict with fixed weights (e.g. high DB
latency +0.35, DB error logs +0.25, deploy within 15 min +0.25, healthy dependency probe -0.25). Same fact from two
tools counts once (`fact_key`). It is additive scoring, not Bayesian probability. Stop rule: top >= 0.70 and at least
0.20 above the runner-up.

## Retries and circuit breakers
`tools/executor.py`. Read-only tools: up to 3 attempts, `min(2 s, 0.2 * 2^(n-1))` +/- 50 % jitter, `Retry-After`
honoured. Non-retryable classes (schema invalid, integrity failed, permission, empty) stop immediately. Breaker per
tool opens after 3 consecutive failures, half-opens after 30 s. Side-effecting calls get one attempt.

## Hallucinations / invalid outputs
LLM output must parse into a pydantic schema; otherwise the deterministic path runs and the record says
`deterministic_fallback(...)`. The LLM can only pick catalogue playbooks with bounded parameters. A diagnosis needs
evidence whose hash recomputes; the verifier refuses close calls (`AMBIGUOUS_EVIDENCE`).

## Permissions
Investigations may call only READ_ONLY tools (`ToolExecutor.authorize`). Remediations pass `PolicyEngine`, which needs
a verified approval: the approval checker atomically flips CONSUMED -> EXECUTED and compares the action hash.
Pre-authorization is decided by server config, never by the proposal. FORBIDDEN is rejected before anything runs.

## Evidence provenance
SHA-256 over canonical JSON, recomputed on read; hashes are also in the hash-chained event log. It proves records were
not modified after collection. It does not prove the source was right. Tail truncation needs an external anchor.

## How accuracy is calculated
`benchmark/eval/metrics.py`: accuracy = correct / scenarios with a known root cause (abstain = not correct); precision
= correct / diagnoses made. Diagnosis, tool reliability and remediation success are separate numbers.

## How benchmark leakage is prevented
Agent gets an opaque incident id; tools read only telemetry (test fails if a tool references the fault injector);
agent code may not contain any scenario id or deployed version string (AST test); memory seeded with scenario ids is
disabled. Honest limit: rules were tuned on the general partition and the same person wrote the simulator signals.

## Incomplete inputs
Validation records missing service/symptom/window. If the service is missing or unknown, the agent sweeps error rates
across the topology and treats the result as an inference. If nothing is anomalous it stops with INSUFFICIENT_EVIDENCE.

## When the LLM goes down
Default backend is deterministic, so nothing changes. With Ollama/hosted configured, a failed call falls back to the
deterministic hypotheses and playbook selection; the eval marks an unreachable provider NOT_EVALUATED.

## When remediation fails
Execution failure -> ESCALATED. Executed but telemetry not recovered -> reversal attempted, ROLLED_BACK, escalated.
Crash between "started" and "finished" -> ESCALATED as "outcome unknown", never retried.

## Trade-offs and limitations
- Simulator signals and rules share an author; held-out partition is single-fault variants (weak generalization evidence).
- Additive scoring with hand-set weights; no learned calibration.
- Timed-out tool threads keep running in the background.
- SQLite: one API replica per database.
- No OpenTelemetry export; tracing is via correlated ids in events/logs.
- LLM backends were not evaluated in this environment.

## Hard follow-up questions
**"Your 100 % on the general partition is meaningless, isn't it?"** Yes as a generalization claim: it is the development
set. The defensible numbers are precision (no confidently wrong answer across 74 scenarios), the safety partition, and
the adversarial/compositional results, which were not used for tuning before their first run. I also show a bug the
demos found after that run and how it was fixed with a regression scenario.

**"What stops the agent from retrying a restart three times?"** Only READ_ONLY tools are retried; remediation is one
attempt, guarded by a single-use approval and an execution row; a crash mid-call escalates.

**"How do you know the approval the human saw is the action that ran?"** The hash covers investigation, incident,
action, target and parameters; it is computed server-side at proposal time; deciding, consuming and executing all
compare it; a different parameter set has a different hash.

**"What if two workers pick up the same investigation?"** Lease with expiry, plus optimistic locking on every save;
tested in `test_concurrent_runs_cannot_both_hold_the_investigation` and `test_optimistic_locking_rejects_stale_writer`.

**"Why should I trust that tool selection is dynamic?"** Each `TOOL_SELECTED` event carries the computed score and the
hypotheses it was meant to separate; demo 4 shows the order changing because evidence changed.

**"Is SHA-256 here security theatre?"** Partly, if presented as truth. It is an integrity check plus a tamper-evident log
(tested by editing a row out of band). It is not a signature: anyone with write access can rebuild the chain, which is
why the head hash should be anchored externally.

**"What does an LLM add then?"** Today, little: hypothesis wording and playbook choice under schema constraints. The
architecture is built so a model can be added to propose hypotheses or summarize evidence without ever touching
permissions or the stop rule. I have not measured an LLM in this version.
