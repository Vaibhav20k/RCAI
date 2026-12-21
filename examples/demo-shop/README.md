# Demo shop (isolated test application for RCAI)

FastAPI shop + payment gateway + SQL database, structured logs shipped with `sdk/python/rcai_logging.py`,
`/metrics`, `/health`. Faults (`error_rate`, `db_down`, `slow_ms`, `memory_mb` (capped 256 MB), `invalid_json`,
`dependency_timeout`) exist only with `DEMO_FAULTS_ENABLED=true` and need `DEMO_ADMIN_TOKEN`; they only change this
process's behaviour.

## Without Docker (verified)
```bash
uvicorn backend.api.app:app --port 8000
python examples/demo-shop/run_local_demo.py --fault http_500   # or db_down, dependency_timeout, slow
```

## With Docker Compose (written, not run on the authoring machine)
```bash
export RCAI_SECRET_KEY=$(python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())")
docker compose -f examples/demo-shop/docker-compose.yml up -d rcai postgres init-db gateway prometheus
# register the environment (url http://shop-api:8091, monitoring prometheus http://prometheus:9090 with service_label "job",
# network.allow_private_targets true, allowed_ports [8091, 8092]) via POST /api/v1/environments with X-API-Key: demo-admin-key
export RCAI_INGEST_TOKEN=<token from registration>
docker compose -f examples/demo-shop/docker-compose.yml up -d shop-api
```
