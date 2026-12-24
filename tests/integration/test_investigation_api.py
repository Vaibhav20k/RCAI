# Integration Tests for Investigation Console REST API
import pytest
from starlette.testclient import TestClient
from backend.api.app import app

@pytest.fixture
def client():
    return TestClient(app)

def test_api_health_endpoint(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "UP"

def test_api_list_incidents(client):
    client.post("/api/scenarios/inject/scenario_db_regression_order")
    resp = client.get("/api/incidents")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) > 0
    assert "incident_id" in data[0]

def test_api_trigger_investigation_flow(client):
    inc_id = client.post("/api/scenarios/inject/scenario_db_regression_order").json()["incident"]["incident_id"]
    
    resp = client.post(f"/api/investigate/{inc_id}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["is_completed"] is True
    assert "top_hypothesis" in data
    assert "report" in data
    assert len(data["action_history"]) > 0

def test_api_remediation_flow(client):
    """v3: remediation needs the pending approval (id + action hash) produced by the investigation."""
    # inject our own scenario: global telemetry may have been reset by earlier tests in the same process
    inc_id = client.post("/api/scenarios/inject/scenario_bad_deploy_payment").json()["incident"]["incident_id"]
    blocked = client.post("/api/remediate", json={"incident_id": inc_id, "action_type": "optimize_db_index",
                                                  "target_service": "order-service"})
    assert blocked.status_code in (403, 409)
    inv = client.post(f"/api/investigate/{inc_id}").json()
    assert inv["phase"] == "AWAITING_APPROVAL", inv["phase"]
    resp = client.post("/api/remediate", json={"incident_id": inc_id, **inv["approval"], "approver": "test"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "SUCCESS" and "outcome" in data

def test_api_benchmark_summary(client):
    resp = client.get("/api/benchmark/summary")
    assert resp.status_code == 200
    data = resp.json()
    assert "benchmarks" in data
    assert "ablations" in data
