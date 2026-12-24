# Environment registry, log ingestion, diagnostics and environment-scoped investigations.
# Admin endpoints need the API key; push endpoints (ingest, change events, webhook) need the environment's ingest token.
import hmac
import time
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from typing_extensions import Annotated
from pydantic import AfterValidator, BaseModel, Field

from backend.api.v1 import ok
from backend.incidents.models import IncidentSeverity
from backend.runtime import get_runtime
from backend.security import require_api_key
from integrations.log_parsing import detect_format, parse_logs
from integrations.secret_box import SecretsUnavailable

router = APIRouter(prefix="/api/v1")
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_BATCH = 5000


def _http_url(v: Optional[str]) -> Optional[str]:
    if v and not (v.startswith("http://") or v.startswith("https://")):
        raise ValueError("must be an http(s) URL")
    return v


HttpUrl = Annotated[Optional[str], AfterValidator(_http_url)]


class LogSource(BaseModel):
    type: Literal["push", "loki", "elasticsearch", "opensearch", "datadog"] = "push"
    url: HttpUrl = None
    index: Optional[str] = None
    org_id: Optional[str] = None
    selector: Optional[str] = None
    username: Optional[str] = None
    site: Optional[str] = None
    query: Optional[str] = None


class Monitoring(BaseModel):
    type: Literal["none", "prometheus"] = "none"
    url: HttpUrl = None
    service_label: str = "service"
    status_label: str = "status"
    needs: List[str] = Field(default_factory=list, max_length=50)  # programs in the same Prometheus this website cannot work without


class Dependency(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    url: Annotated[str, AfterValidator(_http_url)]
    latency_slo_ms: float = 2000


class EnvironmentConfig(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.\- ]+$")
    app_name: str = Field("app", min_length=1, max_length=64)
    url: HttpUrl = None
    env_type: Literal["local", "staging", "production"] = "staging"
    technology: Optional[str] = Field(None, max_length=64)
    platform: Optional[str] = Field(None, max_length=64)
    database_type: Optional[str] = Field(None, max_length=32)
    database_services: List[str] = Field(default_factory=list)
    services: List[str] = Field(default_factory=list)
    integration_methods: List[str] = Field(default_factory=list)
    health_path: str = "/health"
    log_source: LogSource = Field(default_factory=LogSource)
    monitoring: Monitoring = Field(default_factory=Monitoring)
    dependencies: List[Dependency] = Field(default_factory=list)
    change_tracking: Dict[str, Any] = Field(default_factory=lambda: {"enabled": False})
    detection: Dict[str, Any] = Field(default_factory=dict)
    health_check: Dict[str, Any] = Field(default_factory=lambda: {"enabled": False, "interval_s": 60})
    network: Dict[str, Any] = Field(default_factory=dict)  # allow_private_targets requires an admin to set it explicitly
    remediation: Dict[str, Any] = Field(default_factory=dict)
    verification: Dict[str, Any] = Field(default_factory=dict)
    allow_user_ids: bool = False
    budget: Dict[str, Any] = Field(default_factory=dict)


class EnvironmentCreate(EnvironmentConfig):
    secrets: Dict[str, str] = Field(default_factory=dict)  # write-only


class SecretPut(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9_]{1,64}$")
    value: str = Field(min_length=1, max_length=8192)
    url: Optional[Annotated[str, AfterValidator(_http_url)]] = None  # set: the key is used only for this address


class GrafanaAccess(BaseModel):
    url: Annotated[str, AfterValidator(_http_url)]
    key: str = Field(min_length=1, max_length=8192)


class IngestBatch(BaseModel):
    logs: List[Dict[str, Any]] = Field(max_length=MAX_BATCH)
    service: Optional[str] = None


class ChangeEvent(BaseModel):
    service: str = Field(min_length=1, max_length=128)
    kind: Literal["deployment", "config", "migration", "dependency_update", "infrastructure"] = "deployment"
    version: Optional[str] = Field(None, max_length=64)
    description: str = Field("", max_length=2000)
    ts: Optional[float] = None


class Trigger(BaseModel):
    service: Optional[str] = Field(None, max_length=128)
    symptom: str = Field(min_length=1, max_length=2000)
    severity: IncidentSeverity = IncidentSeverity.HIGH


class Diagnose(BaseModel):
    url: HttpUrl = None
    path: Optional[str] = None


def mgr():
    return get_runtime().environments


def _env_or_404(env_id: str) -> Dict[str, Any]:
    env = mgr().envs.get(env_id)
    if env is None:
        raise HTTPException(404, f"environment {env_id} not found")
    return env


def _public(env: Dict[str, Any]) -> Dict[str, Any]:
    return {**env, "secrets_configured": mgr().envs.secret_names(env["environment_id"])}


def ingest_env(token: Optional[str], env_id: Optional[str] = None) -> str:
    if not token:
        raise HTTPException(401, "missing X-RCAI-Ingest-Token")
    found = mgr().envs.env_for_token(token)
    if not found or (env_id and not hmac.compare_digest(found, env_id)):
        raise HTTPException(401, "invalid ingest token")
    if not mgr().ingest_limiter.allow(found):
        raise HTTPException(429, "ingest rate limit exceeded for this environment")
    return found


# ---------------- registry ----------------
@router.post("/environments", status_code=201)
def create_environment(body: EnvironmentCreate, who: str = Depends(require_api_key)):
    m = mgr()
    if body.secrets and not m.box.available:
        raise HTTPException(422, "RCAI_SECRET_KEY is not configured; refusing to store credentials")
    cfg = body.model_dump(exclude={"secrets"}, mode="json")
    try:
        res = m.envs.create(cfg)
    except Exception as e:
        if "UNIQUE" in str(e):
            raise HTTPException(409, f"environment name '{body.name}' already exists")
        raise
    for k, v in body.secrets.items():
        m.envs.put_secret(res["environment_id"], k, m.box.encrypt(v))
    return ok({"environment": _public(m.envs.get(res["environment_id"])), "ingest_token": res["ingest_token"],
               "note": "store the ingest token now; only its hash is kept"})


@router.get("/environments")
def list_environments(who: str = Depends(require_api_key)):
    return ok([_public(e) for e in mgr().envs.list()])


@router.get("/environments/{env_id}")
def get_environment(env_id: str, who: str = Depends(require_api_key)):
    return ok(_public(_env_or_404(env_id)))


@router.put("/environments/{env_id}")
def update_environment(env_id: str, body: EnvironmentConfig, who: str = Depends(require_api_key)):
    _env_or_404(env_id)
    mgr().envs.update(env_id, body.model_dump(mode="json"))
    mgr().invalidate(env_id)
    return ok(_public(mgr().envs.get(env_id)))


@router.delete("/environments/{env_id}")
def delete_environment(env_id: str, who: str = Depends(require_api_key)):
    _env_or_404(env_id)
    if mgr().busy(env_id):
        raise HTTPException(409, "An investigation of this website is still running or waiting for approval. Finish it, then try again.")
    mgr().remove(env_id)
    return ok({"environment_id": env_id, "deleted": True})


@router.post("/environments/{env_id}/secrets")
def put_secret(env_id: str, body: SecretPut, who: str = Depends(require_api_key)):
    _env_or_404(env_id)
    from integrations.connectors import key_name
    try:
        mgr().envs.put_secret(env_id, key_name(body.name, body.url) if body.url else body.name, mgr().box.encrypt(body.value))
    except SecretsUnavailable as e:
        raise HTTPException(422, str(e))
    mgr().invalidate(env_id)
    return ok({"name": body.name, "stored": True})


@router.post("/environments/{env_id}/ingest-token/rotate")
def rotate_token(env_id: str, who: str = Depends(require_api_key)):
    _env_or_404(env_id)
    return ok({"ingest_token": mgr().envs.rotate_ingest_token(env_id)})


@router.post("/environments/{env_id}/grafana/sources")
def list_grafana_sources(env_id: str, body: GrafanaAccess, who: str = Depends(require_api_key)):
    """Which Prometheus and Loki a Grafana has. Nothing is saved here."""
    _env_or_404(env_id)
    from integrations.connectors import grafana_sources
    try:
        return ok(grafana_sources(body.url, body.key, mgr().transport))
    except Exception as e:  # the reason goes to the person who typed the address
        raise HTTPException(422, f"{type(e).__name__}: {e}")


@router.post("/environments/{env_id}/test")
def test_connectivity(env_id: str, who: str = Depends(require_api_key)):
    """Checks each configured integration with a real call and records the result as the environment's status."""
    env = _env_or_404(env_id)
    m, cfg, out = mgr(), env["config"], {}
    ctx = m.context(env_id)
    if cfg.get("url"):
        r = ctx.probe(cfg["url"].rstrip("/") + cfg.get("health_path", "/health"))
        out["http"] = {"ok": bool(r.get("ok")), "status": r.get("status"), "error": r.get("error"), "total_ms": r.get("total_ms")}
    from integrations.connectors import build_log_connector
    try:
        conn = build_log_connector(cfg.get("log_source") or {}, ctx.secret, m.transport)
        out["log_source"] = conn.test() if conn else {"ok": True, "mode": "push (ingest API / upload)"}
    except Exception as e:
        out["log_source"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    prom = ctx.prometheus()
    if prom is not None:
        out["monitoring"] = prom.client.test()
    for k, v in out.items():
        m.envs.set_status(env_id, k, v)
    return ok(out)


@router.post("/environments/{env_id}/diagnostics/http")
def http_diagnostics(env_id: str, body: Diagnose, who: str = Depends(require_api_key)):
    env = _env_or_404(env_id)
    url = body.url or ((env["config"].get("url") or "").rstrip("/") + (body.path or env["config"].get("health_path", "/health")))
    if not url.startswith("http"):
        raise HTTPException(422, "no URL configured or given")
    r = mgr().context(env_id).probe(url)
    mgr().envs.add_health(env_id, r)
    return ok(r)


# ---------------- logs ----------------
@router.post("/environments/{env_id}/logs/upload")
async def upload_logs(env_id: str, request: Request, filename: str = Query("upload.log", max_length=200),
                      service: Optional[str] = Query(None, max_length=128), who: str = Depends(require_api_key)):
    env = _env_or_404(env_id)
    data = await request.body()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"upload larger than {MAX_UPLOAD_BYTES} bytes")
    try:
        fmt, data = detect_format(filename, data)
    except OSError as e:
        raise HTTPException(422, f"could not decompress: {e}")
    rep = parse_logs(data, fmt, f"upload:{filename}", service or env["config"].get("app_name", "app"),
                     bool(env["config"].get("allow_user_ids")))
    res = mgr().envs.insert_logs(env_id, rep.records)
    opened = mgr().on_ingest(env_id, rep.records)
    return ok({"format": fmt, "parsed": len(rep.records), **res, "rejected": rep.rejected[:50], "rejected_count": len(rep.rejected),
               "assumptions": sorted(rep.assumptions), "incidents_opened": opened})


@router.post("/ingest/logs", status_code=202)
def ingest_logs(body: IngestBatch, x_rcai_ingest_token: Optional[str] = Header(None, alias="X-RCAI-Ingest-Token")):
    env_id = ingest_env(x_rcai_ingest_token)
    env = mgr().envs.get(env_id)
    from integrations.log_parsing import ParseReport, normalize
    rep = ParseReport()
    now = time.time()
    records = [r for r in (normalize(x, "ingest-api", body.service or env["config"].get("app_name", "app"),
                                     bool(env["config"].get("allow_user_ids")), rep, now) for x in body.logs) if r]
    res = mgr().envs.insert_logs(env_id, records)
    opened = mgr().on_ingest(env_id, records)
    return ok({"environment_id": env_id, "accepted": len(records), **res, "rejected": rep.rejected[:50],
               "assumptions": sorted(rep.assumptions), "incidents_opened": opened})


@router.get("/environments/{env_id}/logs")
def search_logs(env_id: str, service: Optional[str] = None, severity: Optional[str] = None, q: Optional[str] = Query(None, max_length=200),
                start: Optional[float] = None, end: Optional[float] = None, trace_id: Optional[str] = None,
                limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0), who: str = Depends(require_api_key)):
    _env_or_404(env_id)
    rows = mgr().envs.search_logs(env_id, service, severity, q, start, end, trace_id, limit, offset)
    return ok(rows, limit=limit, offset=offset, services=mgr().envs.services(env_id))


# ---------------- changes, triggers, investigations ----------------
@router.post("/environments/{env_id}/changes", status_code=201)
def add_change(env_id: str, body: ChangeEvent, x_rcai_ingest_token: Optional[str] = Header(None, alias="X-RCAI-Ingest-Token")):
    ingest_env(x_rcai_ingest_token, env_id)
    mgr().envs.add_change(env_id, body.service, body.kind, body.version, body.description, body.ts)
    return ok({"recorded": True})


@router.post("/environments/{env_id}/webhook", status_code=202)
def webhook_trigger(env_id: str, body: Trigger, x_rcai_ingest_token: Optional[str] = Header(None, alias="X-RCAI-Ingest-Token"),
                    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    ingest_env(x_rcai_ingest_token, env_id)
    env = mgr().envs.get(env_id)
    return ok(mgr().open_incident(env_id, body.service or env["config"].get("app_name", "app"), body.symptom, body.severity,
                                  idempotency_key=idempotency_key))


@router.post("/environments/{env_id}/investigations", status_code=202)
def start_investigation(env_id: str, body: Trigger, who: str = Depends(require_api_key),
                        idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
    env = _env_or_404(env_id)
    return ok(mgr().open_incident(env_id, body.service or "", body.symptom, body.severity, idempotency_key=idempotency_key)
              if body.service is not None else
              mgr().open_incident(env_id, env["config"].get("app_name", "app"), body.symptom, body.severity, idempotency_key=idempotency_key))


@router.get("/environments/{env_id}/incidents")
def env_incidents(env_id: str, limit: int = Query(50, ge=1, le=200), who: str = Depends(require_api_key)):
    _env_or_404(env_id)
    store = get_runtime().store
    incs = store.list_incidents(limit, 0, env_id)
    out = []
    for i in incs:
        invs = store.list_investigations(5, 0, i["incident_id"])
        out.append({"incident": i, "investigations": invs})
    return ok(out)


@router.get("/environments/{env_id}/health")
def env_health(env_id: str, who: str = Depends(require_api_key)):
    env = _env_or_404(env_id)
    m = mgr()
    now = time.time()
    stats = m.envs.log_stats(env_id, now - 900)
    metrics = {}
    prom = m.context(env_id).prometheus()
    if prom is not None:
        for s in env["config"].get("services") or [env["config"].get("app_name", "app")]:
            try:
                metrics[s] = prom.calculate_service_health_stats(s)
            except Exception as e:  # shown to the user as an integration error, not hidden
                metrics[s] = {"error": f"{type(e).__name__}: {e}"}
    return ok({"status": env["status"], "probes": m.envs.health_history(env_id, 30),
               "log_error_rates_15m": [{**s, "error_ratio": round(s["errors"] / s["total"], 4) if s["total"] else None} for s in stats],
               "metrics": metrics or None, "metrics_note": None if metrics else "no metrics source configured"})


@router.post("/environments/{env_id}/health-check/run")
def run_health_check(env_id: str, who: str = Depends(require_api_key)):
    env = _env_or_404(env_id)
    if not env["config"].get("url"):
        raise HTTPException(422, "environment has no URL")
    r = mgr().context(env_id).probe(env["config"]["url"].rstrip("/") + env["config"].get("health_path", "/health"))
    mgr().envs.add_health(env_id, r)
    mgr().envs.set_status(env_id, "health", {"ok": bool(r.get("ok")), "status": r.get("status"), "error_class": r.get("error_class")})
    return ok(r)


@router.get("/investigations/{inv_id}/report")
def investigation_report(inv_id: str):
    from integrations.report import build_report
    rec = get_runtime().service.load(inv_id)
    if rec is None:
        raise HTTPException(404, f"investigation {inv_id} not found")
    return ok(build_report(rec))
