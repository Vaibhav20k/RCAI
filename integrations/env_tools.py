# Tools that investigate a registered real environment. They use the same tool names and evidence shapes as
# the simulator tools, so the agent, evidence rules and tool selection run unchanged on real data.
# A tool is only registered when its data source is configured; the orchestrator reports the rest as missing.
import time
from typing import Any, Callable, Dict, List, Optional

from pydantic import PrivateAttr

from agent.hypothesis.models import HypothesisCategory
from agent.investigator.evidence_rules import classify_log_message
from integrations.connectors import build_log_connector, fetch_recent, key_for
from integrations.env_store import EnvironmentStore
from integrations.http_diagnostics import diagnose
from integrations.log_parsing import normalize, ParseReport
from observability.models import EvidenceSource, EvidenceType, NormalizedEvidence
from tools.base import BaseTool, ToolExecutionStatus, ToolPermission, ToolResult
from tools.registry import ToolRegistry

WINDOW_S = 1800.0


class EnvContext:
    def __init__(self, envs: EnvironmentStore, env: Dict[str, Any], secret: Callable[[str], Optional[str]],
                 transport=None):
        self.envs, self.env, self.secret, self.transport = envs, env, secret, transport
        self.env_id = env["environment_id"]
        self.cfg = env["config"]

    def services(self) -> set:
        needs = (self.cfg.get("monitoring") or {}).get("needs") or []
        return set(self.cfg.get("services") or []) | set(needs) | set(self.envs.services(self.env_id))

    def prometheus(self):
        m = self.cfg.get("monitoring") or {}
        if m.get("type") != "prometheus" or not m.get("url"):
            return None
        from observability.live.adapter import LivePrometheusAdapter
        from observability.live.client import PrometheusLiveClient
        return LivePrometheusAdapter(PrometheusLiveClient(
            base_url=m["url"], bearer_token=key_for(self.secret, "prometheus_token", m["url"]), use_global_credentials=False,
            service_label=m.get("service_label", "service"), status_label=m.get("status_label", "status"),
            transport=self.transport))

    def probe(self, url: str) -> Dict[str, Any]:
        net = self.cfg.get("network") or {}
        return diagnose(url, allow_private=bool(net.get("allow_private_targets")),
                        allowed_ports=set(net.get("allowed_ports") or []) or None, timeout=float(net.get("timeout_s", 8)))


def _ev(source, etype, summary, data, query, collector, reliability=0.95, ts=None) -> NormalizedEvidence:
    return NormalizedEvidence.create(source=source, evidence_type=etype, summary=summary, data=data, query=query,
                                     collector=collector, reliability=reliability, timestamp=ts)


class _EnvTool(BaseTool):
    _ctx: Any = PrivateAttr()

    def __init__(self, ctx: EnvContext, **kw):
        super().__init__(**kw)
        self._ctx = ctx


class EnvQueryLogsTool(_EnvTool):
    def __init__(self, ctx):
        super().__init__(ctx, name="query_logs", description="Search this environment's logs (pulls from the configured provider first)",
                         permission_level=ToolPermission.READ_ONLY, timeout_seconds=15.0, cost_estimate=1.0)

    def execute(self, service: Optional[str] = None, limit: int = 300, **kw) -> ToolResult:
        ctx = self._ctx
        conn = build_log_connector(ctx.cfg.get("log_source") or {}, ctx.secret, ctx.transport)
        pulled = 0
        if conn is not None:  # provider errors propagate as exceptions so the executor classifies and retries them
            raw = fetch_recent(conn, minutes=WINDOW_S / 60, service=service, limit=limit)
            rep = ParseReport()
            recs = [r for r in (normalize(x, conn.kind, service or ctx.cfg.get("app_name", "app"),
                                          bool(ctx.cfg.get("allow_user_ids")), rep, time.time()) for x in raw) if r]
            pulled = ctx.envs.insert_logs(ctx.env_id, recs)["inserted"]
        rows = ctx.envs.search_logs(ctx.env_id, service=service, start_ts=time.time() - WINDOW_S, limit=limit)
        if not rows:
            return ToolResult(tool_name=self.name, status=ToolExecutionStatus.NO_EVIDENCE_FOUND,
                              error_message=f"no logs for {service or 'any service'} in the last {int(WINDOW_S/60)} min")
        ev = [_ev(EvidenceSource.LOGS, EvidenceType.LOG_RECORD,
                  f"[{r['service']}] {r['severity']}: {r['message'][:160]}",
                  {"service": r["service"], "level": r["severity"], "message": r["message"], "error": r.get("exception") or "",
                   "trace_id": r.get("trace_id"), "request_id": r.get("request_id"),
                   "version": (r.get("metadata") or {}).get("version"), "log_id": r["id"]},
                  f"env_logs(env={ctx.env_id},service={service})", f"EnvLogs:{r['source']}", ts=r["ts"]) for r in rows]
        return ToolResult(tool_name=self.name, status=ToolExecutionStatus.SUCCESS, evidence=ev,
                          raw_output={"count": len(rows), "pulled_from_provider": pulled})


class EnvQueryMetricsTool(_EnvTool):
    def __init__(self, ctx):
        super().__init__(ctx, name="query_metrics", description="Service metrics from this environment's Prometheus",
                         permission_level=ToolPermission.READ_ONLY, timeout_seconds=15.0, cost_estimate=1.0)

    def execute(self, service: str, **kw) -> ToolResult:
        stats = self._ctx.prometheus().calculate_service_health_stats(service)
        units = {"error_rate": "ratio", "total_requests": "count", "p95_latency_ms": "ms", "cpu_ms_per_request": "ms"}
        ev = [_ev(EvidenceSource.METRICS, EvidenceType.METRIC_SERIES, f"{k} on {service}: {stats[k]} {u}",
                  {"service": service, "metric": k, "value": stats[k], "unit": u}, f"prometheus({service},{k})",
                  "PrometheusLiveCollector", 0.99) for k, u in units.items() if k in stats]
        if not ev:
            return ToolResult(tool_name=self.name, status=ToolExecutionStatus.NO_EVIDENCE_FOUND,
                              error_message=f"Prometheus returned no series for {service}")
        return ToolResult(tool_name=self.name, status=ToolExecutionStatus.SUCCESS, evidence=ev, raw_output=stats)


class EnvDBTool(_EnvTool):
    def __init__(self, ctx):
        super().__init__(ctx, name="query_db_metrics", description="DB latency (Prometheus, if configured) and DB error signatures in logs",
                         permission_level=ToolPermission.READ_ONLY, timeout_seconds=15.0, cost_estimate=1.0)

    def execute(self, service: str, **kw) -> ToolResult:
        ctx = self._ctx
        ev: List[NormalizedEvidence] = []
        prom = ctx.prometheus()
        if prom is not None:
            st = prom.calculate_service_health_stats(service)
            if st.get("db_query_count"):
                ev.append(_ev(EvidenceSource.DATABASE, EvidenceType.DATABASE_METRIC, f"DB mean query {st['db_query_mean_ms']} ms on {service}",
                              {"service": service, "metric": "db_query_mean_ms", "value": st["db_query_mean_ms"]},
                              f"prometheus_db({service})", "PrometheusLiveCollector", 0.99))
        rows = ctx.envs.search_logs(ctx.env_id, service=service, min_severity="WARN", start_ts=time.time() - WINDOW_S, limit=1000)
        db = [r for r in rows if HypothesisCategory.DATABASE in classify_log_message(f"{r['message']} {r.get('exception') or ''}")]
        if rows or ev:
            ev.append(_ev(EvidenceSource.LOGS, EvidenceType.LOG_RECORD, f"{len(db)} database-error log lines on {service}",
                          {"service": service, "metric": "db_error_log_count", "value": len(db),
                           "samples": [r["message"][:160] for r in db[:3]]}, f"env_logs_db({service})", "EnvLogs", 0.9))
        if not ev:
            return ToolResult(tool_name=self.name, status=ToolExecutionStatus.NO_EVIDENCE_FOUND,
                              error_message=f"no DB metrics source and no warning/error logs for {service}")
        return ToolResult(tool_name=self.name, status=ToolExecutionStatus.SUCCESS, evidence=ev)


class EnvChangesTool(_EnvTool):
    def __init__(self, ctx):
        super().__init__(ctx, name="inspect_deployment_history", description="Deploys, config changes, migrations, dependency updates",
                         permission_level=ToolPermission.READ_ONLY, timeout_seconds=5.0, cost_estimate=0.5)

    def execute(self, service: Optional[str] = None, **kw) -> ToolResult:
        ctx = self._ctx
        changes = ctx.envs.changes(ctx.env_id, service=service, since=time.time() - 7 * 86400)
        if not changes and not (ctx.cfg.get("change_tracking") or {}).get("enabled"):
            # no feed configured: "no records" is not evidence that nothing changed
            return ToolResult(tool_name=self.name, status=ToolExecutionStatus.NO_EVIDENCE_FOUND,
                              error_message="no change-event feed configured for this environment")
        if not changes:
            changes = []
        ev = [_ev(EvidenceSource.DEPLOYMENTS, EvidenceType.DEPLOYMENT_EVENT,
                  f"{c['kind']} on {c['service']}: {c.get('version') or ''} {c['description'][:100]}",
                  {"service": c["service"], "version": c.get("version"), "deployed_at": c["ts"], "status": "DEPLOYED",
                   "kind": c["kind"], "change_description": c["description"]}, f"env_changes({service})", "EnvChangeFeed", 1.0, ts=c["ts"])
              for c in changes]
        if not ev:  # feed configured and quiet: say so with a marker record (evidence of absence)
            ev = [_ev(EvidenceSource.DEPLOYMENTS, EvidenceType.DEPLOYMENT_EVENT, f"no change events for {service} in 7 days",
                      {"service": service, "deployed_at": None, "status": "NONE"}, f"env_changes({service})", "EnvChangeFeed", 1.0)]
        return ToolResult(tool_name=self.name, status=ToolExecutionStatus.SUCCESS, evidence=ev)


class EnvHealthTool(_EnvTool):
    def __init__(self, ctx):
        super().__init__(ctx, name="inspect_service_health", description="HTTP diagnostics of the application's health endpoint",
                         permission_level=ToolPermission.READ_ONLY, timeout_seconds=20.0, cost_estimate=0.5)

    def execute(self, service: Optional[str] = None, **kw) -> ToolResult:
        cfg = self._ctx.cfg
        url = (cfg.get("url") or "").rstrip("/") + (cfg.get("health_path") or "/health")
        r = self._ctx.probe(url)
        self._ctx.envs.add_health(self._ctx.env_id, r)
        hop = (r.get("hops") or [{}])[-1]
        data = {"service": service, "is_up": bool(r.get("ok")), "status_code": r.get("status"), "error_class": r.get("error_class"),
                "latency_ms": r.get("total_ms"), "tls": hop.get("tls"), "url": url}
        return ToolResult(tool_name=self.name, status=ToolExecutionStatus.SUCCESS, evidence=[_ev(
            EvidenceSource.METRICS, EvidenceType.METRIC_SERIES,
            f"HTTP probe {url}: {r.get('status') or r.get('error_class')} in {r.get('total_ms')} ms (a 200 does not prove the app is healthy)",
            data, f"http_diagnose({url})", "HttpDiagnostics", 0.95)])


class EnvDependencyTool(_EnvTool):
    def __init__(self, ctx):
        super().__init__(ctx, name="inspect_dependency_health", description="Are the programs this app needs running? (HTTP probes and Prometheus)",
                         permission_level=ToolPermission.READ_ONLY, timeout_seconds=30.0, cost_estimate=1.0)

    def _from_prometheus(self, service: str) -> List[NormalizedEvidence]:
        prom = self._ctx.prometheus()
        if prom is None:
            return []
        client, needs, ev = prom.client, (self._ctx.cfg.get("monitoring") or {}).get("needs") or [], []
        for name in needs:
            st = client.program_state(name)
            data = {"status": st["status"], "service": name, "source": "prometheus", "last_up": st["last_up"]}
            if st["last_up"]:
                data.update(site=service, site_failing=client.failure_ratio(service),
                            site_failing_before=client.failure_ratio(service, st["last_up"]))
            says = {"DOWN": "is not running", "DEGRADED": "runs only in part", "HEALTHY": "is running",
                    "UNKNOWN": "is not watched by Prometheus"}[st["status"]]
            ev.append(_ev(EvidenceSource.METRICS, EvidenceType.METRIC_SERIES, f"{name} {says}",
                          {"dependency_service": name, "data": data}, f"prometheus(up,{name})", "PrometheusLiveCollector", 0.95))
        for name in client.stopped_programs():
            if name not in needs and name != service:  # nobody said the site needs it, so it is a hint and never scored
                ev.append(_ev(EvidenceSource.METRICS, EvidenceType.METRIC_SERIES, f"{name} is not running. It may be related.",
                              {"dependency_service": name, "clue": True}, f"prometheus(up,{name})", "PrometheusLiveCollector", 0.95))
        return ev

    def execute(self, service: Optional[str] = None, **kw) -> ToolResult:
        ev = self._from_prometheus(service or self._ctx.cfg.get("app_name", "app"))
        for dep in self._ctx.cfg.get("dependencies") or []:
            r = self._ctx.probe(dep["url"])
            slow = (r.get("total_ms") or 0) > float(dep.get("latency_slo_ms", 2000))  # real network latency varies; judge against the declared SLO
            status = "DOWN" if not r.get("status") else ("DEGRADED" if (not r.get("ok") or slow) else "HEALTHY")
            ev.append(_ev(EvidenceSource.METRICS, EvidenceType.METRIC_SERIES,
                          f"dependency {dep['name']}: {r.get('status') or r.get('error_class')} in {r.get('total_ms')} ms",
                          {"status_code": r.get("status") or 599, "dependency_service": dep["name"],
                           "data": {"status": status, "service": dep["name"], "latency_ms": r.get("total_ms")}},
                          f"http_diagnose({dep['url']})", "HttpDiagnostics", 0.9))
        if not ev:
            return ToolResult(tool_name=self.name, status=ToolExecutionStatus.NO_EVIDENCE_FOUND, error_message="no other program is declared or known to be down")
        return ToolResult(tool_name=self.name, status=ToolExecutionStatus.SUCCESS, evidence=ev)


def build_env_registry(ctx: EnvContext) -> ToolRegistry:
    reg = ToolRegistry()
    reg.register_tool(EnvQueryLogsTool(ctx))
    reg.register_tool(EnvDBTool(ctx))
    reg.register_tool(EnvChangesTool(ctx))
    if ctx.prometheus() is not None:
        reg.register_tool(EnvQueryMetricsTool(ctx))
    if ctx.cfg.get("url"):
        reg.register_tool(EnvHealthTool(ctx))
    if ctx.cfg.get("dependencies") or ctx.prometheus() is not None:
        reg.register_tool(EnvDependencyTool(ctx))
    return reg
