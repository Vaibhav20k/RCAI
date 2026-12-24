# Integration Tests for Live Investigation Streaming API
import pytest
from starlette.testclient import TestClient
from backend.api.app import app

def test_investigation_stream_endpoint():
    client = TestClient(app)
    inc_id = client.post("/api/scenarios/inject/scenario_db_regression_order").json()["incident"]["incident_id"]
    resp = client.get(f"/api/investigate/stream/{inc_id}")
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]
    text = resp.text
    assert "data:" in text
    assert "START" in text
    assert "COMPLETE" in text
