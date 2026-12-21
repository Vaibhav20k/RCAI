"""End-to-end demo without Docker: RCAI must already run at RCAI_URL (default http://127.0.0.1:8000).

  python examples/demo-shop/run_local_demo.py --fault http_500
  python examples/demo-shop/run_local_demo.py --fault db_down
  python examples/demo-shop/run_local_demo.py --fault dependency_timeout

It registers the shop as an environment through RCAI's public API, starts the shop and its payment gateway as
local processes with the RCAI log shipper, drives traffic, injects one fault through the shop's guarded admin
endpoint, and waits for RCAI to open an incident from the shipped logs and investigate it. RCAI is never told
which fault was injected. Output: the investigation report, also written to examples/demo-shop/last_report.json.
"""
import argparse
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
FAULTS = {"http_500": {"error_rate": 0.7}, "db_down": {"db_down": True}, "dependency_timeout": {"dependency_timeout": True},
          "slow": {"slow_ms": 800}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fault", choices=sorted(FAULTS), default="http_500")
    ap.add_argument("--rcai", default=os.getenv("RCAI_URL", "http://127.0.0.1:8000"))
    ap.add_argument("--api-key", default=os.getenv("RCAI_API_KEY"))
    ap.add_argument("--shop-port", type=int, default=8091)
    ap.add_argument("--gw-port", type=int, default=8092)
    a = ap.parse_args()
    H = {"X-API-Key": a.api_key} if a.api_key else {}
    rc = httpx.Client(base_url=a.rcai, headers=H, timeout=30)
    shop = f"http://127.0.0.1:{a.shop_port}"

    env = rc.post("/api/v1/environments", json={
        "name": f"demo-shop-{int(time.time())}", "app_name": "shop-api", "url": shop, "env_type": "local",
        "technology": "python/fastapi", "platform": "local process", "database_type": "sqlite",
        "database_services": ["shop-api"], "services": ["shop-api"], "integration_methods": ["ingest_api", "http_probe"],
        "dependencies": [{"name": "payment-gateway", "url": f"http://127.0.0.1:{a.gw_port}/health", "latency_slo_ms": 1000}],
        "change_tracking": {"enabled": True},
        "detection": {"error_threshold": 8, "window_s": 300, "auto_investigate": True},
        "network": {"allow_private_targets": True, "allowed_ports": [a.shop_port, a.gw_port]},
    }).json()
    if env.get("error"):
        print("registration failed:", env["error"])
        return 1
    env_id, token = env["data"]["environment"]["environment_id"], env["data"]["ingest_token"]
    print("registered environment", env_id)

    admin = secrets.token_hex(8)
    penv = {**os.environ, "RCAI_URL": a.rcai, "RCAI_INGEST_TOKEN": token, "DEMO_FAULTS_ENABLED": "true",
            "DEMO_ADMIN_TOKEN": admin, "PAYMENT_GATEWAY_URL": f"http://127.0.0.1:{a.gw_port}", "APP_VERSION": "1.4.0",
            "SQLITE_PATH": str(HERE / "demo_shop.db")}
    procs = [subprocess.Popen([sys.executable, "-m", "uvicorn", "gateway:app", "--port", str(a.gw_port)], cwd=HERE, env=penv,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
             subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--port", str(a.shop_port)], cwd=HERE, env=penv,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
    try:
        for _ in range(50):
            try:
                if httpx.get(f"{shop}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.3)
        print("connectivity:", rc.post(f"/api/v1/environments/{env_id}/test").json()["data"])
        rc.post(f"/api/v1/environments/{env_id}/changes", headers={"X-RCAI-Ingest-Token": token},
                json={"service": "shop-api", "kind": "deployment", "version": "1.4.0", "description": "release 1.4.0"})
        sc = httpx.Client(base_url=shop, timeout=10)

        def traffic(n):
            codes = {}
            for i in range(n):
                try:
                    r = sc.post("/api/orders") if i % 2 else sc.get("/api/products")
                    codes[r.status_code] = codes.get(r.status_code, 0) + 1
                except httpx.HTTPError as e:
                    codes[type(e).__name__] = codes.get(type(e).__name__, 0) + 1
            return codes

        print("baseline traffic:", traffic(20))
        print("injecting fault (RCAI is not told which):", sc.post("/admin/faults", json=FAULTS[a.fault], headers={"X-Admin-Token": admin}).json())
        print("incident traffic:", traffic(40))
        inv = None
        for _ in range(60):
            incs = rc.get(f"/api/v1/environments/{env_id}/incidents").json()["data"]
            invs = [i for x in incs for i in x["investigations"]]
            if invs:
                inv = invs[0]["investigation_id"]
                break
            if a.fault in ("db_down",) and _ % 10 == 9:
                traffic(10)
            time.sleep(1)
        if not inv:
            print("no incident opened (detection threshold not reached); triggering via webhook")
            inv = rc.post(f"/api/v1/environments/{env_id}/webhook", headers={"X-RCAI-Ingest-Token": token},
                          json={"symptom": "users report checkout failures"}).json()["data"]["investigation_id"]
        for _ in range(120):
            d = rc.get(f"/api/v1/investigations/{inv}").json()["data"]
            if d["is_terminal"] or d["awaiting_approval"]:
                break
            time.sleep(0.5)
        rep = rc.get(f"/api/v1/investigations/{inv}/report").json()["data"]
        (HERE / "last_report.json").write_text(json.dumps({"fault_injected": a.fault, "report": rep}, indent=1, default=str))
        print("\nphase:", rep["phase"])
        print("conclusion:", rep["conclusion"])
        print("tools:", [f["tool"] for f in rep["observed_facts"]])
        print("missing:", rep["assumptions_and_gaps"]["missing_information"])
        print("remediation:", (rep["recommended_remediation"] or {}).get("suggested_fix"))
        return 0
    finally:
        for p in procs:
            p.terminate()


if __name__ == "__main__":
    sys.exit(main())
