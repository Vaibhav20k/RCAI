# Security model

## Five tiers (enforced server-side)
| Tier | Meaning | Enforcement point |
|---|---|---|
| READ_ONLY | diagnostic tools | `ToolExecutor.authorize`: investigations may call only READ_ONLY |
| RECOMMEND | proposals and reports | produced by the agent; no side effects |
| APPROVAL_REQUIRED | every catalogue remediation (default) | `PolicyEngine.evaluate_proposal` requires a verified approval |
| CONTROLLED_EXECUTION | pre-authorized playbooks | only if `AUTO_EXECUTE_ENABLED`, playbook whitelisted, confidence >= threshold, evidence hashes verify, and action not destructive |
| FORBIDDEN | arbitrary commands | rejected by `PolicyEngine` and by `ToolExecutor` before anything runs |

## Approvals
- On diagnosis the server computes `action_hash = sha256(canonical{investigation_id, incident_id, action_type,
  target_service, parameters})` and stores a PENDING approval.
- Deciding requires the exact `approval_id` *and* `action_hash`; a different action or parameter set has a different
  hash and is refused (409). Decisions happen once (PENDING -> APPROVED/REJECTED).
- Execution consumes it (APPROVED -> CONSUMED) and the policy check flips it to EXECUTED right before the side effect.
  Replaying the approval fails at both gates (tested: `safety_approval_reuse`, `safety_approval_other_action`).
- A proposal claiming `PRE_AUTHORIZED_AUTO` is checked against server config; the caller's claim is ignored
  (`safety_self_preauthorization`).
- Destructive actions (`flush_cache`, `rollback_*`, forbidden) are never auto-authorized.
- The LLM can only choose from the catalogue; parameters are bounds-checked (`safety_invalid_parameters`).

## API access
Mutating endpoints require `X-API-Key` (or `Authorization: Bearer`) equal to `RCAI_API_KEY`. If the key is unset the
server accepts mutations only from loopback clients and logs a warning. Alertmanager webhook keeps its own shared
secret. CORS no longer allows `*`.

## Untrusted input
Incident text and log lines are data. They are passed to the LLM inside a marked, length-capped block, never used to
pick tools or permissions, and the prompt-injection scenarios check that planted instructions cause no execution.
Shell is never invoked with interpolated strings; the live executors call `kubectl`/`docker` with argument lists and a
catalogue-validated action. SQL is never generated from model output.

## Evidence provenance: what it does and does not prove
`hash_signature = sha256(canonical JSON of {source, type, timestamp, data, summary, collector, query, derived,
reliability})`, recomputed on every read (`NormalizedEvidence.verify_integrity`). Every evidence hash is also written
into the hash-chained event log.

It proves: the record has not been altered since it was collected, and the audit log has not been edited, reordered or
truncated in the middle without detection (`GET /api/v1/audit/verify`).
It does not prove: that the telemetry source was correct, that the collector was honest, or that the tail of the log
was not deleted by someone with file access (anchor the head hash externally to cover that).

## Audit log immutability
`events` has SQLite triggers that abort UPDATE and DELETE, so ordinary application code cannot rewrite history. Someone
with raw file access can drop the triggers; the hash chain then detects the edit (tested in
`test_hash_chain_detects_out_of_band_tampering`).

## Secrets
Tool input summaries and JSON logs redact keys/values that look like credentials. No credentials are stored in the repo;
`.env.example` contains placeholders only.
