# Failure recovery

| Failure | Detection | Response | Tested in |
|---|---|---|---|
| Tool timeout | executor future timeout -> `TIMEOUT` | retry with backoff (read-only); then fallback tool; then continue with other evidence or report insufficiency | `test_tool_executor.py::test_timeout_is_classified_and_retried`, eval `rel_db_metrics_timeout` |
| Connection refused / outage | `CONNECTION_REFUSED` | retry, breaker opens after 3 failures, fallback | `rel_deploy_store_outage` |
| HTTP 429 | `RATE_LIMITED` | retry honouring `Retry-After` (capped) | `rel_logs_rate_limited` |
| HTTP 5xx | `UPSTREAM_5XX` | retry; transient ones recover | `test_transient_failure_recovers_with_backoff`, `rel_logs_flaky_then_ok` |
| Malformed JSON | `INVALID_RESPONSE` | retry once more, then fallback | `rel_deploy_history_malformed` |
| Schema-invalid output | `SCHEMA_INVALID` | no retry; fallback | `rel_schema_invalid_health` |
| Empty result | `EMPTY_RESULT` | treated as information; not retried | `rel_metrics_empty` |
| Tampered evidence | hash recompute fails -> `INTEGRITY_FAILED` | evidence discarded; verifier never counts it | `test_runtime_store.py::test_evidence_hash_is_canonical_and_verifiable` |
| Contradictory evidence | two hypotheses within 0.20 | keep investigating; final `AMBIGUOUS_EVIDENCE` -> INSUFFICIENT_EVIDENCE | adversarial partition |
| Repeated tool failure | circuit breaker | later calls short-circuit `CIRCUIT_OPEN` | `test_open_circuit_short_circuits_calls` |
| LLM invalid output | schema validation fails | deterministic hypotheses; source recorded | `rel_llm_invalid_output` |
| LLM provider down | exception in backend | same fallback; eval marks provider `NOT_EVALUATED` | `test_unavailable_provider_is_reported_not_evaluated` |
| Process crash mid-investigation | lease expires; phase non-terminal | `resume_all()` on startup; completed tool results replayed | `test_crash_and_resume_does_not_repeat_completed_tools`, `rel_restart_mid_investigation` |
| Crash during remediation | execution row RUNNING without end | ESCALATED, never retried | `test_inflight_remediation_after_crash_is_escalated_not_retried` |
| Concurrent runs | lease held | second worker gets `ConcurrencyError` | `test_concurrent_runs_cannot_both_hold_the_investigation` |
| Stale writer | version mismatch | `ConcurrencyError`, no overwrite | `test_optimistic_locking_rejects_stale_writer` |
| Duplicate request | `Idempotency-Key` unique | same investigation id returned | `test_idempotency_key_returns_existing_investigation`, `rel_duplicate_request` |
| Remediation does not fix it | post-remediation telemetry still bad | reversal attempted, ROLLED_BACK, escalated | simulator: wrong playbook leaves fault active |
| Database unavailable | `RCAIStore.ping` fails | `/api/v1/health/ready` returns 503 | readiness endpoint |

```mermaid
sequenceDiagram
    participant Inv as Investigator step
    participant Ex as ToolExecutor
    participant T as Tool
    participant FB as Fallback tool
    Inv->>Ex: execute(query_db_metrics)
    loop up to 3 attempts (read-only)
        Ex->>T: call (timeout)
        T-->>Ex: timeout / 5xx
        Ex->>Ex: classify, backoff + jitter, breaker.on_failure
    end
    Ex-->>Inv: failure record (TIMEOUT, retries=2)
    Inv->>Ex: execute(query_traces) [fallback_for=query_db_metrics]
    Ex->>FB: call
    FB-->>Ex: evidence
    Ex-->>Inv: success record
    Inv->>Inv: update hypotheses, persist step
```
