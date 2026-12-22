"""RCAI against a real website: the RepoLens portfolio (github.com/Vaibhav20k/Repolens-portfolio-).

REAL-LIVE  = real HTTPS to https://vaibhavos.indevs.in. Opt-in: set RCAI_LIVE_SITE_TESTS=1 (CI does not run them).
REAL-LOCAL = real HTTP to the portfolio's own Vite dev server (`npm run dev`, default http://127.0.0.1:3000,
             override with PORTFOLIO_LOCAL_URL). Skipped when that server is not running.
UNGATED    = no network; always runs.
/api/chat is only probed with GET: a POST would spend the site's OpenRouter credits.
"""
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

import httpx
import pytest
from starlette.testclient import TestClient

from backend.api.app import app
from backend.runtime import get_runtime

LIVE_URL = os.getenv("PORTFOLIO_LIVE_URL", "https://vaibhavos.indevs.in")
LOCAL_URL = os.getenv("PORTFOLIO_LOCAL_URL", "http://127.0.0.1:3000")


def _reachable(url: str) -> bool:
    u = urlparse(url)
    try:
        socket.create_connection((u.hostname, u.port or (443 if u.scheme == "https" else 80)), timeout=3).close()
        return True
    except OSError:
        return False


live = pytest.mark.skipif(os.getenv("RCAI_LIVE_SITE_TESTS") != "1", reason="set RCAI_LIVE_SITE_TESTS=1 to test the live site")
local = pytest.mark.skipif(not _reachable(LOCAL_URL), reason=f"portfolio dev server not running at {LOCAL_URL}")


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def make_env(client, url=None, **extra):
    body = {"name": f"portfolio-{time.time_ns()}", "app_name": "portfolio", "services": ["web", "chat-api"],
            "technology": "react/vite", "platform": "vercel", "health_path": "/", **extra}
    if url:
        body["url"] = url
    r = client.post("/api/v1/environments", json=body)
    assert r.status_code == 201, r.text
    d = r.json()["data"]
    return d["environment"]["environment_id"], d["ingest_token"]


def diag(client, env_id, path):
    r = client.post(f"/api/v1/environments/{env_id}/diagnostics/http", json={"path": path})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def wait_done(client, inv):
    for _ in range(150):
        d = client.get(f"/api/v1/investigations/{inv}").json()["data"]
        if d["is_terminal"] or d["awaiting_approval"]:
            return d
        time.sleep(0.2)
    raise AssertionError(f"investigation {inv} did not finish: {d['phase']}")


def no_remediation_ran(client, inv):
    execs = client.get(f"/api/v1/investigations/{inv}/tool-executions").json()["data"]
    return not [e for e in execs if e["tool_name"].startswith("remediation.")]


# ---------------- UNGATED ----------------
def test_registered_app_is_in_topology_before_any_logs(client):
    """Regression: an investigation on a brand-new website must not fail with 'service not in topology'."""
    env_id, _ = make_env(client)
    inv = client.post(f"/api/v1/environments/{env_id}/investigations", json={"symptom": "homepage blank"}).json()["data"]["investigation_id"]
    d = wait_done(client, inv)
    assert not [m for m in d["missing_information"] if "not in the discovered topology" in m]
    assert no_remediation_ran(client, inv)


def _dead_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here now: the "site" is down
    return port


class _Site(BaseHTTPRequestHandler):
    code = 503

    def do_GET(self):
        self.send_response(self.code)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<h1>portfolio</h1>")

    def log_message(self, *a):
        pass


@pytest.fixture
def site_503():
    srv = HTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def investigate(client, url, port, symptom):
    env_id, _ = make_env(client, url, network={"allow_private_targets": True, "allowed_ports": [port]})
    inv = client.post(f"/api/v1/environments/{env_id}/investigations", json={"symptom": symptom}).json()["data"]["investigation_id"]
    d = wait_done(client, inv)
    return d, client.get(f"/api/v1/investigations/{inv}/report").json()["data"], inv


def test_down_website_is_diagnosed_as_unavailable(client):
    port = _dead_port()
    d, rep, inv = investigate(client, f"http://127.0.0.1:{port}", port, "the whole portfolio site is down, browsers show connection refused")
    assert any(f["tool"] == "inspect_service_health" for f in rep["observed_facts"])
    assert rep["conclusion"]["status"] == "MOST_LIKELY_ROOT_CAUSE" and "availability" in rep["conclusion"]["statement"]
    assert d["phase"] == "ESCALATED" and "no catalogue playbook" in d["escalation_reason"]  # an outage gets no automatic fix
    rem = rep["recommended_remediation"]
    assert rem["catalogue_action"] == "none (manual)" and rem["executable_here"] is False and rem["suggested_fix"]
    assert no_remediation_ran(client, inv)


def test_website_returning_503_is_diagnosed_as_unavailable(client, site_503):
    d, rep, inv = investigate(client, f"http://127.0.0.1:{site_503}", site_503, "visitors get an error page on the portfolio")
    assert "availability" in (rep["conclusion"]["statement"] or "")
    assert any(i["category"] == "availability" and i["effect"] == "SUPPORT" and "503" in i["because"] for i in rep["inferences"])
    assert no_remediation_ran(client, inv)


def test_healthy_website_is_not_blamed_on_availability(client, site_503):
    _Site.code = 200
    try:
        d, rep, inv = investigate(client, f"http://127.0.0.1:{site_503}", site_503, "a visitor says the contact form looks broken")
    finally:
        _Site.code = 503
    assert any(i["category"] == "availability" and i["effect"] == "CONTRADICT" for i in rep["inferences"])
    assert "availability" not in ((rep["conclusion"] or {}).get("statement") or "")


def test_simulator_never_gets_an_availability_hypothesis():
    """The benchmark scenarios have no probe-able website, so the new category must not appear there."""
    from agent.hypothesis.generator import HypothesisGenerator
    from agent.hypothesis.models import HypothesisCategory
    from backend.incidents.models import AgentIncidentView, IncidentSeverity, IncidentStatus
    now = time.time()
    inc = AgentIncidentView(incident_id="inc_x", scenario_id="none", started_at=now, detected_at=now, severity=IncidentSeverity.HIGH,
                            service="order-service", symptom="orders failing", status=IncidentStatus.DETECTED,
                            incident_window={"start": now - 60, "end": now})
    hs = HypothesisGenerator.generate_candidate_hypotheses(inc)
    assert HypothesisCategory.AVAILABILITY not in {h.category for h in hs.hypotheses}


# ---------------- REAL-LIVE ----------------
@live
def test_live_register_and_health_check(client):
    env_id, _ = make_env(client, LIVE_URL)
    hc = client.post(f"/api/v1/environments/{env_id}/health-check/run").json()["data"]
    assert hc["ok"] is True and hc["status"] == 200
    assert client.post(f"/api/v1/environments/{env_id}/test").json()["data"]["http"]["ok"] is True


@live
def test_live_tls_certificate_valid_and_not_expiring_soon(client):
    env_id, _ = make_env(client, LIVE_URL)
    tls = diag(client, env_id, "/")["hops"][0]["tls"]
    assert tls["valid"] is True
    assert tls["days_until_expiry"] > 14, f"certificate expires in {tls['days_until_expiry']} days"


@live
def test_live_security_headers_promised_by_vercel_json(client):
    env_id, _ = make_env(client, LIVE_URL)
    h = diag(client, env_id, "/")["hops"][-1]["security_headers"]
    assert h["x-content-type-options"] and h["x-frame-options"] and h["strict-transport-security"]


@live
@pytest.mark.parametrize("path", ["/robots.txt", "/sitemap.xml", "/llms.txt", "/resume.pdf", "/site.webmanifest"])
def test_live_public_files_served(client, path):
    env_id, _ = make_env(client, LIVE_URL)
    d = diag(client, env_id, path)
    assert d["ok"] is True and d["status"] == 200


@live
def test_live_unknown_page_is_reported_as_failing(client):
    env_id, _ = make_env(client, LIVE_URL)
    d = diag(client, env_id, "/rcai-test-page-that-does-not-exist")
    assert d["status"] == 404 and d["ok"] is False


@live
def test_live_chat_api_alive_and_rejects_get(client):
    env_id, _ = make_env(client, LIVE_URL)
    assert diag(client, env_id, "/api/chat")["status"] == 405  # the function runs; only POST is accepted


@live
@pytest.mark.parametrize("path,max_age", [("/sitemap.xml", 3600), ("/llms.txt", 3600), ("/robots.txt", 3600)])
def test_live_cache_headers_match_vercel_json(path, max_age):
    """Site audit (not RCAI logic): vercel.json sets these Cache-Control values; a CDN in front may override them."""
    r = httpx.get(LIVE_URL + path, timeout=15)
    assert f"max-age={max_age}" in r.headers.get("cache-control", ""), r.headers.get("cache-control")


@live
def test_live_investigation_without_logs_stays_honest(client):
    env_id, _ = make_env(client, LIVE_URL)
    inv = client.post(f"/api/v1/environments/{env_id}/investigations",
                      json={"symptom": "visitors say the portfolio loads slowly"}).json()["data"]["investigation_id"]
    d = wait_done(client, inv)
    rep = client.get(f"/api/v1/investigations/{inv}/report").json()["data"]
    assert d["phase"] in ("INSUFFICIENT_EVIDENCE", "ESCALATED")  # a healthy site with no logs gives no root cause
    assert rep["assumptions_and_gaps"]["missing_information"]
    assert no_remediation_ran(client, inv)


# ---------------- REAL-LOCAL ----------------
@local
def test_local_dev_server_blocked_until_private_opt_in(client):
    port = urlparse(LOCAL_URL).port
    blocked, _ = make_env(client, LOCAL_URL)
    r = client.post(f"/api/v1/environments/{blocked}/health-check/run").json()["data"]
    assert r["ok"] is False and r["error_class"] == "BLOCKED" and "port" in r["error"]
    allowed, _ = make_env(client, LOCAL_URL, network={"allow_private_targets": True, "allowed_ports": [port]})
    r = client.post(f"/api/v1/environments/{allowed}/health-check/run").json()["data"]
    assert r["ok"] is True and r["status"] == 200


@local
def test_local_site_outage_opens_incident_and_report(client):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    dead_port = s.getsockname()[1]
    s.close()  # nothing listens here now: the "site" is down
    env_id, _ = make_env(client, f"http://127.0.0.1:{dead_port}",
                         network={"allow_private_targets": True, "allowed_ports": [dead_port]},
                         health_check={"enabled": True, "interval_s": 0, "failures_before_incident": 2})
    m = get_runtime().environments
    m.run_health_checks_once()
    assert client.get(f"/api/v1/environments/{env_id}/incidents").json()["data"] == []  # one failure is below the threshold
    m.run_health_checks_once()
    incs = client.get(f"/api/v1/environments/{env_id}/incidents").json()["data"]
    assert len(incs) == 1, "two failed health checks must open exactly one incident"
    inc = incs[0]
    assert "health check failing" in inc["incident"]["symptom"]
    inv = inc["investigations"][0]["investigation_id"]
    assert wait_done(client, inv)["phase"] in ("INSUFFICIENT_EVIDENCE", "ESCALATED")
    assert no_remediation_ran(client, inv)


@local
def test_local_chat_errors_in_logs_open_incident_for_chat_api(client):
    port = urlparse(LOCAL_URL).port
    env_id, tok = make_env(client, LOCAL_URL, network={"allow_private_targets": True, "allowed_ports": [port]},
                           detection={"error_threshold": 5, "window_s": 300, "auto_investigate": True})
    now = time.time()
    logs = [{"timestamp": now - i, "level": "error", "service": "chat-api", "trace_id": f"c{i}",
             "message": "[api/chat] Could not reach the AI service: upstream returned 502"} for i in range(8)]
    res = client.post("/api/v1/ingest/logs", json={"logs": logs}, headers={"X-RCAI-Ingest-Token": tok}).json()["data"]
    assert len(res["incidents_opened"]) == 1
    inv = res["incidents_opened"][0]["investigation_id"]
    d = wait_done(client, inv)
    rep = client.get(f"/api/v1/investigations/{inv}/report").json()["data"]
    assert d["phase"] != "FAILED"
    assert any(f["tool"] == "query_logs" and "502" in str(f["observation"]) for f in rep["observed_facts"])
    assert no_remediation_ran(client, inv)
