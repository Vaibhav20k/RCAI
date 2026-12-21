# Phase 2: real-world application integration (plan, written before implementation)

## What v3 already gives us (reused unchanged)
- `InvestigationService` works with any tool registry and any topology function. A real environment is "a registry
  whose tools read real data" plus "the services that environment has". No second agent.
- Evidence rules and tool selection key on tool *names* and evidence *shapes*. Environment tools reuse the same names
  (`query_logs`, `query_metrics`, `inspect_deployment_history`, `query_db_metrics`, `inspect_service_health`,
  `query_traces`), so the simulator and real environments expose the same interface.
- Store, approvals, hash chain, executor (retries, breakers), API envelope, SSE, eval harness.

## New pieces
| Piece | Choice | Why |
|---|---|---|
| Environment registry | `environments` table in the same SQLite DB | per-environment config, status, history; isolation by `environment_id` on every query |
| Secrets | Fernet (AES-128-CBC + HMAC) from `cryptography`, key in `RCAI_SECRET_KEY`, `MultiFernet` rotation | authenticated encryption; never roll our own. New dependency, justified. Without the key, saving secrets is refused |
| Log storage | `env_logs` table + indexes, dedupe by fingerprint | enough for search/filter at demo scale; no Elasticsearch requirement |
| Parsing | stdlib `json`, `csv`, `gzip`, regex for text; ISO-8601/epoch -> UTC | no dependency |
| Ingestion API | per-environment ingest token (sha256 stored), token-bucket rate limit, batch <= 5000 | apps push without the admin key |
| Live log providers | Loki (`/loki/api/v1/query_range`), Elasticsearch/OpenSearch (`_search`), Datadog Logs v2 (`/api/v2/logs/events/search`) via httpx | official HTTP APIs; tested with mocked transports only (no accounts here) |
| Metrics | existing Prometheus client per environment (URL + optional bearer) | real API; Datadog metrics, CloudWatch, Grafana: not implemented (documented) |
| HTTP diagnostics | stdlib `socket`/`ssl`/`http.client` with pre-resolved, validated, pinned IP | lets us block private/metadata targets *and* prevent DNS rebinding; httpx cannot pin an IP while keeping SNI without a custom transport |
| Detection/correlation | error logs grouped by (environment, service) in a window, joined by trace/request id; thresholds per environment | avoid one incident per log line |
| Scheduled checks | one daemon thread, per-environment interval | no scheduler dependency |
| Reports | facts / inferences / hypotheses / assumptions, remediation with impact, side effects, risk, rollback, verification | requirement: never present speculation as fact |
| Remediation | read-only by default; optional per-environment remediation webhook through the existing approval flow | no shell, SQL or deploys from model output |
| SDKs | Python `logging.Handler`; Node module | apps send structured errors + trace ids |
| Demo app | FastAPI shop + Postgres + structured logs + `/metrics` + `/health`, faults behind a flag and admin token, Docker Compose | real logs and telemetry, isolated faults |

## Security risks and mitigations
| Risk | Mitigation |
|---|---|
| SSRF via user URLs | scheme http/https only; ports 80/443/8080/8443 unless allowed; resolve, reject non-global IPs and metadata ranges; connect to the validated IP; revalidate every redirect hop; per-environment admin opt-in for private targets |
| Credential leakage | encrypted at rest; never returned by the API (only "configured: yes/no"); redacted from logs and LLM prompts |
| PII / secrets inside logs | redaction at ingest (bearer tokens, API keys, passwords, emails, card-like numbers); user/session ids kept only when the environment allows it |
| Prompt injection in logs | logs feed regex rules, not instructions; any LLM prompt marks them untrusted and length-caps them; tool choice and permissions never depend on log text |
| Cross-environment leakage | every query filters by `environment_id`; ingest tokens are per environment; tests check isolation |
| Ingestion abuse | token auth, per-environment rate limit, batch and field size caps |
| Unauthorized actions | existing approval binding; environments without a remediation integration are read-only |

## Phases
1. Environment registry + secrets + audit events.
2. Log normalization, upload, authenticated ingest, dedupe, redaction; log search API.
3. SSRF-safe HTTP diagnostics; Prometheus per environment; Loki/ES/Datadog connectors.
4. Environment tool registry + per-environment investigation service; facts/inferences report; missing-data reporting.
5. Detection: thresholds, correlation, webhook trigger, scheduled health checks.
6. Remediation recommendations; optional webhook remediation + verification.
7. Frontend: environments, log explorer, health, reports.
8. Demo app + SDKs + compose; end-to-end run.
9. Tests (marked mock vs real), docs, commit.
