# Tool execution

Code: `tools/executor.py`. Every agent tool call goes through `ToolExecutor.execute`; tools are never called directly.

## Contract per tool
`BaseTool` fields: `name` (unique id), `description`, `permission_level`, `timeout_seconds`, `cost_estimate`.
Input schema = the `execute(...)` signature; output schema = `ToolResult` (validated with pydantic, evidence items are
`NormalizedEvidence` whose hash is recomputed). Retry policy and breaker are per executor / per tool.

## Flow
```mermaid
flowchart TD
    A[execute tool, args, idempotency key] --> B{completed result stored for key?}
    B -- yes --> R[replay stored result, reused=true]
    B -- no --> C{tool exists?}
    C -- no --> X[NOT_FOUND]
    C -- yes --> D{permission allowed for caller?}
    D -- no --> P[PERMISSION_DENIED, tool never runs]
    D -- yes --> E{circuit open?}
    E -- yes --> O[CIRCUIT_OPEN]
    E -- no --> F[run in worker thread with timeout]
    F --> G{classify}
    G -- success + valid + hashes ok --> S[SUCCESS]
    G -- EMPTY_RESULT --> N[NO_EVIDENCE_FOUND, not retried]
    G -- retryable and READ_ONLY and attempts left --> H[sleep backoff+jitter] --> E
    G -- otherwise --> U[failure recorded]
```

## Error classes
| Class | Typical cause | Retried |
|---|---|---|
| TIMEOUT | tool exceeded `timeout_seconds`, httpx timeouts | yes |
| CONNECTION_REFUSED | connect error | yes |
| RATE_LIMITED | HTTP 429 (honours `Retry-After`, capped) | yes |
| UPSTREAM_5XX | HTTP 5xx | yes |
| INVALID_RESPONSE | malformed JSON / decode error | yes |
| SOURCE_UNAVAILABLE | tool reported its source down | yes |
| SCHEMA_INVALID | output failed pydantic validation | no |
| INTEGRITY_FAILED | evidence hash does not match content | no |
| EMPTY_RESULT | success with no evidence / no data | no (it is an answer) |
| PERMISSION_DENIED, NOT_FOUND, UPSTREAM_4XX, INTERNAL | | no |
| CIRCUIT_OPEN | breaker open | no |

Backoff: `min(max_delay, base * 2^(attempt-1)) * (1 ± jitter)`. Defaults: 3 attempts, 0.2 s base, 2 s cap, ±50 %.
Breaker: opens after 3 consecutive failures, half-opens after 30 s, one probe decides.
Only `READ_ONLY` tools are retried; side-effecting tools get exactly one attempt.

## Execution record (persisted in `tool_executions`, emitted as `TOOL_EXECUTED`)
execution id, investigation id, tool, redacted input summary (keys matching pass/secret/token/key/auth/cookie are
masked, long values truncated), start/end, duration, success, status, error class + message, retry count, each attempt,
output summary, reused flag, fallback-for.

## Fallbacks (`FALLBACK_TOOLS`)
query_metrics -> inspect_service_health, query_logs; query_db_metrics -> query_traces, query_logs;
inspect_deployment_history -> compare_versions; inspect_dependency_health -> query_traces; query_traces -> query_logs.
The investigator runs the first available fallback in the same step and records `fallback_for`.

## Known limit
A timed-out call's thread keeps running until the tool returns (Python cannot kill threads). Real I/O tools should use
client-side timeouts (httpx does) so this stays bounded.
