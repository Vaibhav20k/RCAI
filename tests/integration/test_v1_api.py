import time

import pytest
from starlette.testclient import TestClient

from backend.api.app import app
from backend.config import get_settings


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


def wait_phase(client, inv_id, phases, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = client.get(f"/api/v1/investigations/{inv_id}").json()["data"]
        if d["phase"] in phases:
            return d
        time.sleep(0.2)
    raise AssertionError(f"timed out; last phase {d['phase']}")


def test_envelope_and_readiness(client):
    r = client.get("/api/v1/health/ready").json()
    assert r["error"] is None and r["data"]["database"] is True and r["meta"]["request_id"]


def test_async_investigation_with_approval_flow(client):
    inj = client.post("/api/v1/simulator/scenarios/scenario_bad_deploy_payment/inject").json()["data"]
    inc_id = inj["incident"]["incident_id"]
    r = client.post("/api/v1/investigations", json={"incident_id": inc_id}, headers={"Idempotency-Key": f"k-{inc_id}"})
    assert r.status_code == 202
    inv = r.json()["data"]["investigation_id"]
    again = client.post("/api/v1/investigations", json={"incident_id": inc_id}, headers={"Idempotency-Key": f"k-{inc_id}"})
    assert again.json()["data"]["investigation_id"] == inv
    d = wait_phase(client, inv, {"AWAITING_APPROVAL", "INSUFFICIENT_EVIDENCE", "ESCALATED", "FAILED"})
    assert d["phase"] == "AWAITING_APPROVAL", d
    ev = client.get(f"/api/v1/investigations/{inv}/evidence").json()["data"]
    assert ev and all(e["integrity_verified"] for e in ev)
    bad = client.post(f"/api/v1/investigations/{inv}/approval",
                      json={"approval_id": d["approval"]["approval_id"], "action_hash": "0" * 64, "decision": "approve", "approver": "x"})
    assert bad.status_code == 409 and bad.json()["error"]["code"] == "HTTP_409"
    good = client.post(f"/api/v1/investigations/{inv}/approval",
                       json={**d["approval"], "decision": "approve", "approver": "tester"})
    assert good.status_code == 200
    d = wait_phase(client, inv, {"RESOLVED", "ROLLED_BACK", "ESCALATED", "FAILED"})
    assert d["phase"] == "RESOLVED"
    stream = client.get(f"/api/v1/investigations/{inv}/stream")
    assert "event: DIAGNOSIS" in stream.text and "event: END" in stream.text
    assert client.get("/api/v1/audit/verify").json()["data"]["valid"] is True


def test_mutations_require_api_key_when_configured(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "RCAI_API_KEY", "secret-key")
    r = client.post("/api/v1/incidents", json={"service": "order-service", "symptom": "slow orders"})
    assert r.status_code == 401
    r = client.post("/api/v1/incidents", json={"service": "order-service", "symptom": "slow orders"}, headers={"X-API-Key": "secret-key"})
    assert r.status_code == 201


def test_validation_errors_use_envelope(client):
    r = client.post("/api/v1/investigations", json={"incident": {"symptom": "x" * 5000}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_benchmark_summary_never_fabricates(client):
    r = client.get("/api/benchmark/summary").json()
    assert r["status"] in ("NOT_EVALUATED", "EVALUATED")
    if r["status"] == "NOT_EVALUATED":
        assert r["benchmarks"] == {}


def test_metrics_endpoint(client):
    assert "rcai_tool_executions_total" in client.get("/metrics").text


def test_console_opens_on_the_website_page_and_is_never_served_stale():
    r = TestClient(app).get("/")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    assert 'id="simple-home"' in r.text and 'class="tab-panel active">' in r.text.split('id="simple-home"')[0][-120:]
    assert TestClient(app).get("/simple.js").status_code == 200


def test_practice_history_survives_a_restart_and_old_faults_are_not_active():
    from backend.api.app import incidents_db
    client = TestClient(app)
    old, new = [client.post("/api/scenarios/inject/scenario_bad_deploy_payment").json()["incident"]["incident_id"] for _ in range(2)]
    assert not client.get(f"/api/incidents/{old}").json()["fault_active"]
    assert client.get(f"/api/incidents/{new}").json()["fault_active"]
    incidents_db.clear()
    with TestClient(app) as restarted:
        assert {old, new} <= {i["incident_id"] for i in restarted.get("/api/incidents").json()}


def test_every_script_is_served_and_only_uses_elements_that_exist():
    import re
    from pathlib import Path
    client, front = TestClient(app), Path(__file__).parents[2] / "frontend"
    page = client.get("/").text
    assert 'href="logo.svg"' in page and client.get("/logo.svg").headers["content-type"].startswith("image/svg")
    scripts = re.findall(r'<script src="([\w-]+\.js)', page)
    assert {"app.js", "lab.js", "lab-data.js", "lab-words.js"} <= set(scripts)
    code = {s: client.get(f"/{s}").text for s in scripts}
    made = set(re.findall(r'id="([\w-]+)"', page + "".join(code.values())))
    for name in ("app.js", "lab.js", "lab-data.js"):
        used = set(re.findall(r'(?:\$|getElementById|put)\("([\w-]+)"', code[name]))
        assert used <= made, (name, used - made)
    assert all(s["scenario_id"] in code["lab-words.js"] for s in client.get("/api/scenarios").json())  # every fault has a plain title


def test_policies_match_what_the_page_really_stores():
    import re
    from pathlib import Path
    front = Path(__file__).parents[2] / "frontend"
    page = (front / "index.html").read_text(encoding="utf-8")
    policies = page[page.index('<article id="policy-text">'):page.index("</article>")]
    code = page + "".join(f.read_text(encoding="utf-8") for f in front.glob("*.js"))
    stored = set(re.findall(r'localStorage\.(?:get|set|remove)Item\("(\w+)"', code))
    assert "rcai_terms" in stored and all(f"<code>{k}</code>" in policies for k in stored)
    assert "document.cookie" not in code and "sessionStorage" not in code  # the page says there are no cookies
    assert '<link href="https://' not in page and 'rel="preconnect"' not in page  # nothing outside loads before consent
    assert TestClient(app).get("/health").json()["version"] == app.version


def test_every_protected_call_can_show_the_key_box():
    import re
    from pathlib import Path
    front = Path(__file__).parents[2] / "frontend"
    page = (front / "index.html").read_text(encoding="utf-8")
    assert page.index("app.js?") < page.index("key.js?") < page.index("simple.js?") and 'id="key-bar"' in page
    for name in ("simple.js", "environments.js", "lab.js"):
        assert not re.search(r"[^\w]fetch\([^\n]*authHeaders", (front / name).read_text(encoding="utf-8")), name


def test_the_page_does_not_claim_to_be_an_ai():
    import re
    from pathlib import Path
    page = (Path(__file__).parents[2] / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "built-in rules, not an AI model" in page
    front = page.split('class="about-tech"')[0]  # what a first-time user reads without opening anything technical
    assert not re.search(r"telemetry|remediation|hypothes[ie]s|topology|deterministic\b(?!\")", re.sub(r"<[^>]*>|<!--.*?-->", " ", front), re.I)
    assert not re.search(r"autonomous|bayesian|\bthe AI\b|AI investigator", page, re.I)


def test_render_config_lets_the_hosted_console_call_the_api():
    import re
    from pathlib import Path
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware
    text = (Path(__file__).parents[2] / "render.yaml").read_text(encoding="utf-8")
    origin = re.search(r"ALLOWED_ORIGINS\s+value: (\S+)", text).group(1)
    assert origin.startswith("https://")  # the API drops "*", which would lock the hosted console out
    options = next(m.kwargs for m in app.user_middleware if m.cls is CORSMiddleware)
    hosted = FastAPI()
    hosted.add_middleware(CORSMiddleware, **{**options, "allow_origins": [origin]})
    for method in ("GET", "POST", "PUT", "DELETE"):
        r = TestClient(hosted).options("/", headers={"Origin": origin, "Access-Control-Request-Method": method,
                                                     "Access-Control-Request-Headers": "content-type,x-api-key"})
        assert r.status_code == 200, (method, r.text)
