# API reference

Interactive schema: `GET /docs` (FastAPI). All `/api/v1` responses use
`{"data": ..., "error": null | {"code", "message"}, "meta": {"request_id", ...}}`. Send `X-Request-ID` to correlate;
the server echoes it. Mutating calls need `X-API-Key` (see SECURITY_MODEL.md).

## Health
| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/health/live` | process up |
| GET | `/api/v1/health/ready` | DB reachable; includes breaker states; 503 when not ready |
| GET | `/metrics` | Prometheus text (RCAI registry only) |
| GET | `/health` | legacy summary |

## Incidents and investigations
| Method | Path | Body / query | Result |
|---|---|---|---|
| POST | `/api/v1/incidents` | `{service?, symptom, severity}` | 201 incident view |
| GET | `/api/v1/incidents` | `limit`, `offset` | list |
| POST | `/api/v1/investigations` | `{incident_id}` or `{incident:{...}}`; header `Idempotency-Key` | 202 `{investigation_id, status_url, stream_url}`; runs in background |
| GET | `/api/v1/investigations` | `limit`, `offset`, `incident_id` | list |
| GET | `/api/v1/investigations/{id}` | | phase, hypotheses, steps, budget, confidence history, diagnosis, proposal, approval, outcome, missing info |
| GET | `/api/v1/investigations/{id}/events` | `after_seq`, `limit` | persisted events (hash chained) |
| GET | `/api/v1/investigations/{id}/stream` | `after_seq` | SSE relay of the same events; ends with `END` at terminal/approval |
| GET | `/api/v1/investigations/{id}/evidence` | | evidence + `integrity_verified` + related hypotheses + tool |
| GET | `/api/v1/investigations/{id}/tool-executions` | | execution records |
| POST | `/api/v1/investigations/{id}/approval` | `{approval_id, action_hash, decision: approve|reject, approver}` | 200 new phase; 409 on mismatch/reuse |
| POST | `/api/v1/investigations/{id}/resume` | | resubmits a non-terminal investigation |
| GET | `/api/v1/audit/verify` | | `{valid, events_checked, head_hash | broken_at_seq}` |

## Overview / configuration
| GET | `/api/v1/overview` | counts by phase, avg time to diagnosis, tool success/retry rate, breakers, recent events |
|---|---|---|
| GET | `/api/v1/config` | read-only effective configuration (no secrets) |

## Evaluation
| Method | Path | Notes |
|---|---|---|
| POST | `/api/v1/evaluations` | `{partitions?, scenario_ids?, backend, model?}`; 202; one run at a time (409 otherwise) |
| GET | `/api/v1/evaluations` | runs, newest first; `meta.running` |
| GET | `/api/v1/evaluations/{run_id}` | run summary + every scenario record |

## Simulator (demo, labelled SIMULATED)
| GET | `/api/v1/simulator/scenarios` | injectable dataset scenarios (no ground truth) |
|---|---|---|
| POST | `/api/v1/simulator/scenarios/{id}/inject` | applies the scenario environment, creates an incident |

## Legacy routes (kept for the existing console)
`/api/scenarios`, `/api/scenarios/inject/{id}`, `/api/incidents`, `/api/incidents/{id}`, `/api/investigate/{id}`
(synchronous), `/api/investigate/stream/{id}`, `/api/remediate`, `/api/alerts/webhook`, `/api/escalations[/{id}]`,
`/api/topology`, `/api/topology/scrape-config`, `/api/topology/load-compose`, `/api/benchmark/*`.

Breaking changes vs v2 (consumers updated in this repo):
- `/api/remediate` now requires `approval_id` + `action_hash` of the pending proposal and executes that proposal only.
  Without them: 403 `APPROVAL_REQUIRED`; with no pending approval: 409.
- `/api/scenarios` no longer returns ground-truth fields.
- `/api/benchmark/summary` returns `NOT_EVALUATED` unless an evaluation run is recorded.
- Mutating legacy routes now require the API key (or loopback).
- Removed `/api/render-sync` (screenshot timing hack).

## Environments (Phase 2)
Admin endpoints need `X-API-Key`; push endpoints need the environment's `X-RCAI-Ingest-Token`.
| Method | Path | Auth | Notes |
|---|---|---|---|
| POST | `/api/v1/environments` | key | config + write-only `secrets`; returns ingest token once |
| GET | `/api/v1/environments`, `/api/v1/environments/{id}` | key | config, status, secret *names* |
| PUT | `/api/v1/environments/{id}` | key | replace config |
| POST | `/api/v1/environments/{id}/secrets` | key | `{name, value}` encrypted at rest; 422 without `RCAI_SECRET_KEY` |
| POST | `/api/v1/environments/{id}/ingest-token/rotate` | key | new token, old one stops working |
| POST | `/api/v1/environments/{id}/test` | key | real connectivity checks; stored as status |
| POST | `/api/v1/environments/{id}/diagnostics/http` | key | `{url?|path?}` SSRF-safe probe |
| POST | `/api/v1/environments/{id}/logs/upload?filename=&service=` | key | raw body: json, jsonl, csv, text, .gz (<= 20 MB) |
| POST | `/api/v1/ingest/logs` | token | `{logs:[...], service?}`, <= 5000 per batch, 429 when rate limited |
| GET | `/api/v1/environments/{id}/logs` | key | `service, severity (min), q, start, end, trace_id, limit, offset` |
| POST | `/api/v1/environments/{id}/changes` | token | `{service, kind, version, description, ts?}` |
| POST | `/api/v1/environments/{id}/webhook` | token | `{service?, symptom, severity}` -> incident + investigation |
| POST | `/api/v1/environments/{id}/investigations` | key | manual investigation |
| GET | `/api/v1/environments/{id}/incidents` | key | incidents with their investigations |
| GET | `/api/v1/environments/{id}/health` | key | probes, error-log rates (15 min), metrics if configured |
| POST | `/api/v1/environments/{id}/health-check/run` | key | one probe now |
| GET | `/api/v1/investigations/{id}/report` | - | facts / inferences / hypotheses / gaps / remediation |
