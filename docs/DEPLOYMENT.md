# Deployment and developer setup

## Local development (simulated environment)
```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                 # defaults work as-is; no API keys needed
uvicorn backend.api.app:app --host 127.0.0.1 --port 8000
# open http://127.0.0.1:8000  (console),  http://127.0.0.1:8000/docs  (API)
```
The SQLite file is created at `RCAI_DB_PATH` (default `data/rcai.db`, relative to the working directory). The schema is
created on first start (`CREATE TABLE IF NOT EXISTS`); there are no separate migrations yet.
Investigations left running when the process stopped are resumed on startup (`RCAI_RESUME_ON_STARTUP=true`).

## Tests and evaluation
```bash
pytest tests -q                                   # ~11 min; 3 tests need Linux (unix socket, bash installer)
python scripts/run_eval.py                        # full v3 dataset, deterministic backend
python scripts/run_eval.py --partitions safety reliability
python scripts/run_eval.py --backend ollama --model phi4-mini   # NOT_EVALUATED if Ollama is not reachable
python scripts/run_eval.py --db data/rcai.db      # also show the run in the console's Evaluation tab
```

## Modes
| Mode | Settings | Notes |
|---|---|---|
| Local dev / simulated | defaults (`DATA_SOURCE=simulator`, `REMEDIATION_EXECUTION_TARGET=simulated`) | in-process services, safe |
| Simulated evaluation | `scripts/run_eval.py` | fresh cluster + store per scenario |
| Real telemetry | `DATA_SOURCE=live`, `PROMETHEUS_URL`, optional `PROMETHEUS_BEARER_TOKEN` | read-only diagnosis against Prometheus |
| Production-like | `RCAI_API_KEY` set, `ALLOWED_ORIGINS` set, persistent volume for `/app/data`, remediation target configured explicitly | see below |

## Docker
```bash
docker build -t rcai-agent .
docker run -p 8000:8000 -e RCAI_API_KEY=change-me -v rcai_data:/app/data rcai-agent
```
The image runs as a non-root user, stores state in the `/app/data` volume and health-checks `/api/v1/health/ready`.
`docker-compose.snippet.yml` attaches RCAI to an existing compose project (read its socket warning first).

## Production checklist
- Set `RCAI_API_KEY`; without it mutations are refused for non-loopback clients.
- Set `ALLOWED_ORIGINS` to the console's origin(s).
- Keep `AUTO_EXECUTE_ENABLED=false` unless you have reviewed `AUTO_EXECUTE_PLAYBOOKS`.
- `REMEDIATION_EXECUTION_TARGET=kubernetes|docker|webhook` performs real actions after approval; test in staging first.
- One API replica per SQLite file. Multiple replicas need Postgres (not implemented).
- Back up `/app/data/rcai.db`; verify the audit chain with `GET /api/v1/audit/verify`.

## Failing safely on missing configuration
- Missing `RCAI_API_KEY`: loopback-only mutations, warning at startup.
- `DATA_SOURCE=live` with Prometheus unreachable: tools return `SOURCE_UNAVAILABLE`, retries then breaker; the agent
  reports insufficient evidence rather than guessing.
- Ollama/hosted LLM unreachable: deterministic hypotheses, recorded as a fallback.
