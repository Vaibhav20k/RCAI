# Pull-based providers. Each speaks the provider's documented HTTP API and returns raw dicts that
# integrations.log_parsing.normalize understands. docs/INTEGRATIONS.md says which were tested against the
# real program and which only against mocked transports.
import json
import time
from typing import Any, Callable, Dict, List, Optional

import httpx

from tools.executor import ErrorClass, ToolError


def _client(base_url: str, headers: Dict[str, str], transport: Optional[httpx.BaseTransport], timeout: float = 10.0) -> httpx.Client:
    return httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=timeout, transport=transport)


def _raise_for(resp: httpx.Response) -> None:
    if resp.status_code >= 400:
        resp.raise_for_status()  # executor classifies 429/5xx/4xx from the HTTPStatusError


class LokiConnector:
    """Grafana Loki: GET /loki/api/v1/query_range (LogQL)."""
    kind = "loki"
    SERVICE_LABELS = ("service", "service_name", "app", "job")  # which one exists depends on the log shipper

    def __init__(self, url: str, token: Optional[str] = None, org_id: Optional[str] = None,
                 selector: Optional[str] = None, transport: Optional[httpx.BaseTransport] = None):
        h = {"Authorization": f"Bearer {token}"} if token else {}
        if org_id:
            h["X-Scope-OrgID"] = org_id
        self.c, self.selector = _client(url, h, transport), selector

    def test(self) -> Dict[str, Any]:
        """Asks for data instead of /ready, which can answer 200 even when the key is wrong."""
        first = self.c.get("/loki/api/v1/labels")
        if first.status_code == 401 and "no org id" in first.text:
            return {"ok": False, "status": 401, "error": "no org id"}  # a Loki shared by several teams wants a tenant name
        label = self._service_label()
        r = self.c.get(f"/loki/api/v1/label/{label}/values")
        _raise_for(r)
        return {"ok": True, "status": r.status_code, "programs": sorted(r.json().get("data") or [])}

    def _service_label(self) -> str:
        r = self.c.get("/loki/api/v1/labels")
        _raise_for(r)
        have = r.json().get("data") or []
        return next((n for n in self.SERVICE_LABELS if n in have), "job")

    def fetch(self, start: float, end: float, limit: int = 500, service: Optional[str] = None) -> List[Dict[str, Any]]:
        if service:
            sel = f"{{{self._service_label()}={json.dumps(service)}}}"
        else:
            sel = self.selector or f'{{{self._service_label()}=~".+"}}'
        r = self.c.get("/loki/api/v1/query_range", params={"query": sel, "start": int(start * 1e9), "end": int(end * 1e9),
                                                           "limit": limit, "direction": "backward"})
        _raise_for(r)
        out = []
        for stream in r.json().get("data", {}).get("result", []):
            labels = stream.get("stream", {})
            for ts_ns, line in stream.get("values", []):
                rec = {"timestamp": int(ts_ns) / 1e9, "message": line, **{k: v for k, v in labels.items() if k in ("service", "service_name", "level", "app")}}
                if not any(k in rec for k in self.SERVICE_LABELS) and labels.get("job"):
                    rec["service"] = labels["job"]
                if "level" not in rec and labels.get("detected_level", "unknown") != "unknown":
                    rec["level"] = labels["detected_level"]  # Loki 3 reads the level out of plain text lines itself
                out.append(rec)
        return out


class ElasticsearchConnector:
    """Elasticsearch / OpenSearch: POST /<index>/_search with a range query on @timestamp."""
    kind = "elasticsearch"

    def __init__(self, url: str, index: str = "logs-*", api_key: Optional[str] = None, username: Optional[str] = None,
                 password: Optional[str] = None, transport: Optional[httpx.BaseTransport] = None):
        h = {"Authorization": f"ApiKey {api_key}"} if api_key else {}
        self.c = _client(url, h, transport)
        if username and password:
            self.c.auth = (username, password)
        self.index = index

    def test(self) -> Dict[str, Any]:
        r = self.c.get("/")
        return {"ok": r.status_code == 200, "status": r.status_code}

    def fetch(self, start: float, end: float, limit: int = 500, service: Optional[str] = None) -> List[Dict[str, Any]]:
        must: List[Dict[str, Any]] = [{"range": {"@timestamp": {"gte": int(start * 1000), "lte": int(end * 1000), "format": "epoch_millis"}}}]
        if service:
            must.append({"term": {"service.name": service}})
        r = self.c.post(f"/{self.index}/_search", json={"size": limit, "sort": [{"@timestamp": "desc"}], "query": {"bool": {"must": must}}})
        _raise_for(r)
        hits = r.json().get("hits", {}).get("hits", [])
        out = []
        for h in hits:
            src = dict(h.get("_source", {}))
            svc = src.get("service")
            if isinstance(svc, dict):
                src["service"] = svc.get("name")
            lvl = src.get("log")
            if isinstance(lvl, dict) and "level" in lvl:
                src["level"] = lvl["level"]
            out.append(src)
        return out


class DatadogLogsConnector:
    """Datadog Logs API v2: POST /api/v2/logs/events/search (needs API key + application key)."""
    kind = "datadog"

    def __init__(self, api_key: str, app_key: str, site: str = "datadoghq.com", query: str = "*",
                 transport: Optional[httpx.BaseTransport] = None):
        self.c = _client(f"https://api.{site}", {"DD-API-KEY": api_key, "DD-APPLICATION-KEY": app_key}, transport)
        self.query = query

    def test(self) -> Dict[str, Any]:
        r = self.c.get("/api/v1/validate")
        return {"ok": r.status_code == 200, "status": r.status_code}

    def fetch(self, start: float, end: float, limit: int = 500, service: Optional[str] = None) -> List[Dict[str, Any]]:
        q = f"service:{service} {self.query}".strip() if service else self.query
        body = {"filter": {"query": q, "from": str(int(start * 1000)), "to": str(int(end * 1000))},
                "page": {"limit": min(limit, 1000)}, "sort": "-timestamp"}
        r = self.c.post("/api/v2/logs/events/search", json=body)
        _raise_for(r)
        out = []
        for ev in r.json().get("data", []):
            a = ev.get("attributes", {})
            out.append({"timestamp": a.get("timestamp"), "service": a.get("service"), "level": a.get("status"),
                        "message": a.get("message"), **(a.get("attributes") or {})})
        return out


def grafana_sources(url: str, key: str, transport: Optional[httpx.BaseTransport] = None) -> Dict[str, Dict[str, str]]:
    """The Prometheus and Loki that a Grafana already knows, as addresses that read them through Grafana. A Viewer key is enough."""
    r = _client(url, {"Authorization": f"Bearer {key}"}, transport).get("/api/datasources")
    _raise_for(r)
    found: Dict[str, Dict[str, str]] = {}
    for s in sorted(r.json(), key=lambda s: not s.get("isDefault")):
        if s.get("type") in ("prometheus", "loki"):
            found.setdefault(s["type"], {"name": s["name"], "url": f"{url.rstrip('/')}/api/datasources/proxy/uid/{s['uid']}"})
    return found


def key_name(name: str, url: str) -> str:
    """A key saved together with an address belongs to that address, so it is never sent to another one."""
    u = httpx.URL(url)
    return f"{name}@{u.scheme}://{u.netloc.decode()}"


def key_for(secret: Callable[[str], Optional[str]], name: str, url: str) -> Optional[str]:
    return secret(key_name(name, url)) or secret(name)  # a key saved by name only is used for whatever address is set


def build_log_connector(cfg: Dict[str, Any], secret: Callable[[str], Optional[str]],
                        transport: Optional[httpx.BaseTransport] = None):
    """cfg = environment.config['log_source']; secrets resolved by name, never stored in cfg."""
    kind = (cfg or {}).get("type")
    if kind == "loki":
        return LokiConnector(cfg["url"], key_for(secret, "loki_token", cfg["url"]), cfg.get("org_id"), cfg.get("selector"), transport)
    if kind in ("elasticsearch", "opensearch"):
        return ElasticsearchConnector(cfg["url"], cfg.get("index", "logs-*"), secret("es_api_key"), cfg.get("username"),
                                      secret("es_password"), transport)
    if kind == "datadog":
        api, app = secret("datadog_api_key"), secret("datadog_app_key")
        if not api or not app:
            raise ToolError(ErrorClass.PERMISSION_DENIED, "Datadog API/application keys not configured")
        return DatadogLogsConnector(api, app, cfg.get("site", "datadoghq.com"), cfg.get("query", "*"), transport)
    return None  # "push" (ingest API / upload) or not configured


def fetch_recent(connector, minutes: float = 15, service: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
    end = time.time()
    return connector.fetch(end - minutes * 60, end, limit, service)
