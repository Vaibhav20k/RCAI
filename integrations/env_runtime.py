# Per-environment wiring: one InvestigationService per environment (sharing the durable store), incident
# detection/correlation on ingested logs, scheduled health checks, webhook triggers and post-remediation checks.
import collections
import logging
import threading
import time
from typing import Any, Dict, List, Optional

from agent.policies.engine import PolicyEngine
from agent.runtime.orchestrator import RUNNABLE, InvestigationService, Phase
from agent.runtime.store import RCAIStore
from agent.verification.outcome import OutcomeVerificationResult
from backend.incidents.models import Incident, IncidentSeverity
from integrations.env_store import EnvironmentStore
from integrations.env_tools import EnvContext, build_env_registry
from integrations.secret_box import SecretBox
from tools.executor import ToolExecutor

log = logging.getLogger("rcai.environments")

DEFAULT_DETECTION = {"enabled": True, "error_threshold": 10, "window_s": 300, "auto_investigate": True}


class TokenBucket:
    def __init__(self, rate_per_s: float, burst: int):
        self.rate, self.burst = rate_per_s, burst
        self.tokens: Dict[str, float] = collections.defaultdict(lambda: float(burst))
        self.ts: Dict[str, float] = collections.defaultdict(time.monotonic)
        self.lock = threading.Lock()

    def allow(self, key: str, cost: float = 1.0) -> bool:
        with self.lock:
            now = time.monotonic()
            self.tokens[key] = min(self.burst, self.tokens[key] + (now - self.ts[key]) * self.rate)
            self.ts[key] = now
            if self.tokens[key] >= cost:
                self.tokens[key] -= cost
                return True
            return False


class EnvOutcomeVerifier:
    """Judges recovery from what the environment shows afterwards: health probe + error-log rate."""

    def __init__(self, mgr: "EnvironmentManager", env_id: str):
        self.mgr, self.env_id = mgr, env_id

    def capture_metrics_snapshot(self, service: str) -> Dict[str, Any]:
        cfg = self.mgr.envs.get(self.env_id)["config"]
        win = float((cfg.get("verification") or {}).get("window_s", 120))
        stats = {s["service"]: s for s in self.mgr.envs.log_stats(self.env_id, time.time() - win)}.get(service, {"total": 0, "errors": 0})
        probe = self.mgr.context(self.env_id).probe(cfg["url"].rstrip("/") + cfg.get("health_path", "/health")) if cfg.get("url") else None
        return {"errors_in_window": stats["errors"], "logs_in_window": stats["total"], "window_s": win,
                "probe_ok": bool(probe and probe.get("ok")), "probe_status": probe and probe.get("status"), "ts": time.time()}

    def verify_remediation_outcome(self, proposal, pre_metrics: Dict[str, Any], incident=None, **_) -> OutcomeVerificationResult:
        cfg = self.mgr.envs.get(self.env_id)["config"]
        wait = float((cfg.get("verification") or {}).get("wait_s", 30))
        time.sleep(wait)  # give the system time to recover before measuring; runs in the background worker
        post = self.capture_metrics_snapshot(proposal.target_service)
        recovered = post["probe_ok"] and post["errors_in_window"] <= max(0, int(pre_metrics.get("errors_in_window", 0) * 0.1))
        summary = (f"post-remediation: probe {'OK' if post['probe_ok'] else 'FAILING'}, {post['errors_in_window']} errors in "
                   f"{int(post['window_s'])}s (before: {pre_metrics.get('errors_in_window')})")
        return OutcomeVerificationResult(incident_id=proposal.incident_id, proposal_id=proposal.proposal_id,
                                         target_service=proposal.target_service, is_recovered=recovered,
                                         status="RESOLVED" if recovered else "REMEDIATION_FAILED", pre_metrics=pre_metrics,
                                         post_metrics=post, verification_summary=summary, data_source="live", target_mode="LIVE")


class EnvironmentManager:
    def __init__(self, store: RCAIStore, secret_key: Optional[str], transport=None):
        self.store = store
        self.envs = EnvironmentStore(store)
        self.box = SecretBox(secret_key)
        self.transport = transport  # tests inject httpx mock transports here
        self._services: Dict[str, InvestigationService] = {}
        self._lock = threading.RLock()
        self.ingest_limiter = TokenBucket(rate_per_s=50, burst=200)  # batches per environment
        self._open: Dict[tuple, Dict[str, Any]] = {}  # (env, service) -> open incident correlation state
        self._health_failures: Dict[str, int] = collections.defaultdict(int)
        self._stop = threading.Event()
        self._scheduler: Optional[threading.Thread] = None

    # ---------------- config ----------------
    def secret(self, env_id: str):
        def get(name: str) -> Optional[str]:
            ct = self.envs.get_secret(env_id, name)
            return self.box.decrypt(ct) if ct else None
        return get

    def context(self, env_id: str) -> EnvContext:
        env = self.envs.get(env_id)
        if env is None:
            raise KeyError(env_id)
        return EnvContext(self.envs, env, self.secret(env_id), self.transport)

    def invalidate(self, env_id: str) -> None:
        with self._lock:
            self._services.pop(env_id, None)

    def busy(self, env_id: str) -> bool:
        """True while an investigation still needs this environment's tools."""
        active = {p.value for p in RUNNABLE} | {Phase.AWAITING_APPROVAL.value}
        with self.store._lock:
            rows = self.store._conn.execute("SELECT v.phase FROM investigations v JOIN incidents i ON i.incident_id=v.incident_id "
                                            "WHERE i.environment_id=?", (env_id,)).fetchall()
        return any(r[0] in active for r in rows)

    def remove(self, env_id: str) -> None:
        self.envs.delete(env_id)
        self.invalidate(env_id)
        self._health_failures.pop(env_id, None)
        for key in [k for k in self._open if k[0] == env_id]:
            self._open.pop(key, None)

    def service_for(self, env_id: str) -> InvestigationService:
        with self._lock:
            if env_id in self._services:
                return self._services[env_id]
            ctx = self.context(env_id)
            reg = build_env_registry(ctx)
            # the registered app and declared services always count, even before any of their logs arrive
            services = lambda: set(ctx.services()) | {ctx.cfg.get("app_name", "app")} | set(ctx.cfg.get("services") or [])  # noqa: E731
            policy = PolicyEngine()
            rem = None
            wh = (ctx.cfg.get("remediation") or {}).get("webhook_url")
            if wh:
                from integrations.http_diagnostics import validate_target
                net = ctx.cfg.get("network") or {}
                validate_target(wh, bool(net.get("allow_private_targets")), set(net.get("allowed_ports") or []) or None)
                from tools.remediation.live_executor import LiveInfrastructureExecutor, WebhookExecutorClient
                rem = LiveInfrastructureExecutor(policy_engine=policy, target_mode="webhook",
                                                 webhook_client=WebhookExecutorClient(wh, ctx.secret("remediation_webhook_secret")))
            svc = InvestigationService(
                self.store, reg, policy_engine=policy, remediation_executor=rem, outcome_verifier=EnvOutcomeVerifier(self, env_id),
                executor=ToolExecutor(reg, store=self.store), max_tool_calls=int((ctx.cfg.get("budget") or {}).get("max_tool_calls", 10)),
                topology_services=services, scope_topology=True,
                db_services=lambda: set(ctx.cfg.get("database_services") or ([ctx.cfg.get("app_name")] if ctx.cfg.get("database_type") else [])),
                # the app is probed over its URL, so "the site itself is down" becomes a hypothesis it can test
                edge_services=lambda: {ctx.cfg.get("app_name", "app")} if ctx.cfg.get("url") else set(),
                environment_id=env_id)
            self._services[env_id] = svc
            return svc

    # ---------------- incidents ----------------
    def open_incident(self, env_id: str, service: str, symptom: str, severity: IncidentSeverity = IncidentSeverity.HIGH,
                      investigate: bool = True, idempotency_key: Optional[str] = None) -> Dict[str, Any]:
        inc = Incident(scenario_id=f"env:{env_id}", service=service, symptom=symptom[:1000], severity=severity,
                       data_source="live", target_mode="LIVE")
        svc = self.service_for(env_id)
        out = {"incident_id": inc.incident_id, "investigation_id": None}
        if investigate:
            inv = svc.create(inc, idempotency_key=idempotency_key, environment_id=env_id)
            svc.submit(inv)
            out["investigation_id"] = inv
        else:
            self.store.save_incident(inc.incident_id, inc.to_agent_view().model_dump(mode="json"), env_id)
        self.store.append_event(out["investigation_id"], "INCIDENT_OPENED", {"environment_id": env_id, "service": service,
                                                                             "incident_id": inc.incident_id, "symptom": symptom[:300]})
        return out

    def on_ingest(self, env_id: str, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Correlate new error logs into incidents: one per (environment, service) while it stays open,
        plus errors sharing a trace/request id with an open incident are attached to it."""
        cfg = {**DEFAULT_DETECTION, **((self.envs.get(env_id) or {}).get("config", {}).get("detection") or {})}
        if not cfg["enabled"]:
            return []
        errors = [r for r in records if r["severity"] in ("ERROR", "CRITICAL", "FATAL")]
        opened = []
        now = time.time()
        by_svc: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
        for r in errors:
            target = r["service"]
            for (e, s), st in self._open.items():  # cross-service correlation by trace id
                if e == env_id and r.get("trace_id") and r["trace_id"] in st["trace_ids"]:
                    target = s
                    break
            by_svc[target].append(r)
        for service, errs in by_svc.items():
            key = (env_id, service)
            st = self._open.get(key)
            if st and now - st["last_ts"] < cfg["window_s"] and not self._closed(st):
                st["count"] += len(errs)
                st["last_ts"] = now
                st["trace_ids"].update(r["trace_id"] for r in errs if r.get("trace_id"))
                continue
            recent = {s["service"]: s for s in self.envs.log_stats(env_id, now - cfg["window_s"])}.get(service, {"errors": 0})
            if recent["errors"] < cfg["error_threshold"]:
                continue
            top = collections.Counter(r["message"][:120] for r in errs).most_common(1)[0][0]
            symptom = f"{recent['errors']} error logs in {int(cfg['window_s'])}s on {service}; most common: {top}"
            res = self.open_incident(env_id, service, symptom, investigate=cfg["auto_investigate"])
            self._open[key] = {"incident_id": res["incident_id"], "investigation_id": res["investigation_id"], "count": len(errs),
                               "last_ts": now, "trace_ids": {r["trace_id"] for r in errs if r.get("trace_id")}}
            opened.append({"service": service, **res})
        return opened

    def _closed(self, st: Dict[str, Any]) -> bool:
        # Only a verified fix closes the incident. An inconclusive or escalated investigation stays the incident
        # that new errors attach to, otherwise one ongoing failure would open a new incident per log batch.
        if not st.get("investigation_id"):
            return False
        rec = self.store.load_investigation(st["investigation_id"])
        return bool(rec and rec["phase"] == "RESOLVED")

    # ---------------- scheduled health checks ----------------
    def run_health_checks_once(self) -> List[Dict[str, Any]]:
        out = []
        for env in self.envs.list():
            cfg = env["config"]
            hc = cfg.get("health_check") or {}
            if not hc.get("enabled") or not cfg.get("url"):
                continue
            last = (env["status"].get("health") or {}).get("checked_at", 0)
            if time.time() - last < float(hc.get("interval_s", 60)):
                continue
            ctx = self.context(env["environment_id"])
            r = ctx.probe(cfg["url"].rstrip("/") + cfg.get("health_path", "/health"))
            self.envs.add_health(env["environment_id"], r)
            self.envs.set_status(env["environment_id"], "health", {"ok": bool(r.get("ok")), "status": r.get("status"),
                                                                  "error_class": r.get("error_class"), "total_ms": r.get("total_ms")})
            fails = 0 if r.get("ok") else self._health_failures[env["environment_id"]] + 1
            self._health_failures[env["environment_id"]] = fails
            if fails == int(hc.get("failures_before_incident", 2)):
                svc = cfg.get("app_name", "app")
                out.append(self.open_incident(env["environment_id"], svc,
                                              f"health check failing {fails}x: {r.get('status') or r.get('error_class')} {r.get('error') or ''}",
                                              investigate=(cfg.get("detection") or DEFAULT_DETECTION).get("auto_investigate", True)))
        return out

    def start_scheduler(self, tick_s: float = 10.0) -> None:
        if self._scheduler and self._scheduler.is_alive():
            return

        def loop():
            while not self._stop.wait(tick_s):
                try:
                    self.run_health_checks_once()
                except Exception:  # keep the scheduler alive; the failure is logged with its traceback
                    log.exception("scheduled health check failed")

        self._scheduler = threading.Thread(target=loop, name="rcai-health", daemon=True)
        self._scheduler.start()

    def stop(self) -> None:
        self._stop.set()

    # ---------------- secret rotation ----------------
    def rotate_all_secrets(self) -> int:
        n = 0
        for env_id, name, ct in self.envs.all_secrets():
            self.envs.put_secret(env_id, name, self.box.rotate(ct))
            n += 1
        return n
