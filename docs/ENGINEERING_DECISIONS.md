# Engineering decisions

## Custom orchestrator instead of LangGraph
What the agent needs: explicit phases with validated transitions, a checkpoint after every step, resume after a crash,
human-in-the-loop pause, idempotent tool replay, and tests that drive one step at a time.

LangGraph provides checkpointing and interrupts, but here the "graph" is a linear phase machine with one loop
(INVESTIGATING) and one pause (AWAITING_APPROVAL). The hard parts are elsewhere: approval binding, single-use
consumption, knowing whether a side effect ran before a crash, leases between workers. Those would be custom code in
either case. A ~350-line orchestrator over SQLite keeps every transition visible in one file
(`agent/runtime/orchestrator.py`), adds no dependency, and keeps the eval harness and API on the exact same code path.
Revisit if the workflow becomes a real DAG (parallel branches, sub-agents).

## SQLite (stdlib) instead of Postgres
Single-node deployment, one writer at a time per investigation, modest write volume. WAL mode + `BEGIN IMMEDIATE`
gives serialized writers, which the hash chain needs anyway. No ORM: about 15 queries. Move to Postgres when running
more than one API replica (leases and optimistic locking already exist, so the logic carries over).

## Optimistic locking + leases
`save_investigation` updates `WHERE version = ?`; a stale writer gets `ConcurrencyError`. A lease (`lease_owner`,
`lease_until`) stops two workers running the same investigation; it expires so a crashed worker's investigation can be
resumed.

## Deterministic reasoning core, LLM at the edges
Evidence scoring, tool choice and the stop rule are deterministic and unit-testable. An LLM may propose hypotheses and
pick a playbook; its output must parse into a schema, is filtered by capability, and can never widen permissions.
If it fails, the deterministic path runs and the hypothesis set records `deterministic_fallback(<reason>)`.

## Additive confidence, not Bayesian
Updates are `confidence += weight` (clamped). It is simple to audit and to tune. It is not a probability, and the
docs no longer call it Bayesian. The stop rule needs a winner >= 0.70 *and* a 0.20 margin over the runner-up, which is
how contradictory evidence becomes "keep investigating" or "insufficient evidence" rather than a guess.

## Information-gain tool selection
Score(tool) = sum over unresolved hypotheses it can inform of (1 - |c - 0.5| * 2), divided by tool cost.
A log query informs every category, so it tends to run first, which matches SRE practice.

## Never retry side effects blindly
Read-only tools get bounded retries. Mutating calls get one attempt. A remediation whose start is recorded but whose
end is not (crash mid-call) is escalated, never retried, because we cannot know whether it took effect.

## Simulator realism
The simulator now emits what real systems emit (driver error strings, slow-query warnings, CPU counters, queue depth),
and remediations only cure the fault types they would cure in reality. Limitation: the same author wrote the
signals and the rules that read them; adversarial scenarios (planted misleading logs, stale deploy metadata) and the
leakage tests are the counterweight, not a proof of real-world accuracy.

## Kept legacy code
`benchmark/evaluators/*` (v2 harness) still runs for its tests. It no longer feeds any displayed number.
