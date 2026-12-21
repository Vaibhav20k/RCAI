"""Demo shop used to show RCAI diagnosing a real running application.

A small FastAPI shop: HTML page, product/order API, a SQL database (Postgres via DATABASE_URL, else SQLite),
a downstream payment gateway, Prometheus metrics, a health endpoint and structured logs shipped to RCAI.

Faults are for this isolated demo only: they exist only when DEMO_FAULTS_ENABLED=true and require
DEMO_ADMIN_TOKEN. They change this process's behaviour; nothing touches the host.
"""
import json
import logging
import os
import random
import sqlite3
import sys
import time
import uuid
from pathlib import Path

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk" / "python"))
from rcai_logging import RCAIHandler  # noqa: E402

SERVICE = os.getenv("SERVICE_NAME", "shop-api")
VERSION = os.getenv("APP_VERSION", "1.0.0")
GATEWAY_URL = os.getenv("PAYMENT_GATEWAY_URL", "http://127.0.0.1:8092")
DB_URL = os.getenv("DATABASE_URL", "")
FAULTS_ENABLED = os.getenv("DEMO_FAULTS_ENABLED", "false").lower() == "true"
ADMIN_TOKEN = os.getenv("DEMO_ADMIN_TOKEN", "")
MAX_MEMORY_MB = 256

log = logging.getLogger("shop")
log.setLevel(logging.INFO)
_h = logging.StreamHandler()
_h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s shop: %(message)s"))
log.addHandler(_h)
if os.getenv("RCAI_INGEST_TOKEN"):
    log.addHandler(RCAIHandler(os.getenv("RCAI_URL", "http://127.0.0.1:8000"), os.environ["RCAI_INGEST_TOKEN"], SERVICE, VERSION,
                               flush_interval=1.0))

REQS = Counter("http_requests_total", "requests", ["service", "status"])
LAT = Histogram("http_request_duration_seconds", "latency", ["service"])
DBQ = Histogram("db_query_duration_seconds", "db query latency", ["service"])

faults = {"db_down": False, "slow_ms": 0, "error_rate": 0.0, "memory_mb": 0, "invalid_json": False, "dependency_timeout": False}
_ballast: list = []

app = FastAPI(title="demo-shop")


def db():
    if faults["db_down"]:
        if DB_URL:
            import psycopg  # real connection attempt to a port nothing listens on
            return psycopg.connect(DB_URL.replace(":5432", ":5999"), connect_timeout=2)
        raise sqlite3.OperationalError("unable to open database file: connection to database refused")
    if DB_URL:
        import psycopg
        return psycopg.connect(DB_URL, connect_timeout=3)
    conn = sqlite3.connect(os.getenv("SQLITE_PATH", "demo_shop.db"))
    conn.execute("CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY, name TEXT, price REAL)")
    conn.execute("CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, product_id INTEGER, created REAL)")
    if conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
        conn.executemany("INSERT INTO products(name, price) VALUES(?,?)", [("tea", 3.5), ("coffee", 4.0), ("cake", 6.0)])
        conn.commit()
    return conn


def query(sql, args=()):
    t0 = time.perf_counter()
    conn = db()
    try:
        cur = conn.execute(sql, args) if not DB_URL else conn.cursor().execute(sql.replace("?", "%s"), args)
        rows = cur.fetchall() if sql.lstrip().upper().startswith("SELECT") else []
        conn.commit()
        return rows
    finally:
        conn.close()
        dur = time.perf_counter() - t0
        DBQ.labels(SERVICE).observe(dur)
        if dur > 0.25:
            log.warning("slow query: statement duration %.0f ms (database)", dur * 1000)


@app.middleware("http")
async def observe(request: Request, call_next):
    tid = request.headers.get("traceparent") or uuid.uuid4().hex
    t0 = time.perf_counter()
    status = 500
    try:
        if request.url.path.startswith("/api/"):
            if faults["slow_ms"]:
                time.sleep(faults["slow_ms"] / 1000)
            if faults["error_rate"] and random.random() < faults["error_rate"]:
                raise RuntimeError(f"Unhandled exception in request handler: TypeError: 'NoneType' object is not subscriptable (build {VERSION})")
        resp = await call_next(request)
        status = resp.status_code
        return resp
    except Exception as e:
        log.error("%s %s failed: %s", request.method, request.url.path, e, exc_info=True, extra={"trace_id": tid})
        return JSONResponse({"error": "internal error"}, status_code=500)
    finally:
        if request.url.path != "/metrics":
            REQS.labels(SERVICE, str(status)).inc()
            LAT.labels(SERVICE).observe(time.perf_counter() - t0)


@app.get("/", response_class=HTMLResponse)
def page():
    return """<!doctype html><title>Demo shop</title><h1>Demo shop</h1><ul id=p></ul>
<script>fetch('/api/products').then(r=>r.json()).then(ps=>ps.forEach(p=>{const li=document.createElement('li');
li.textContent=p.name+' '+p.price;document.getElementById('p').appendChild(li)}))</script>"""


@app.get("/api/products")
def products():
    if faults["invalid_json"]:
        return Response(b'{"products": [ {"id": 1, "name": "tea"', media_type="application/json")  # truncated body
    return [{"id": r[0], "name": r[1], "price": r[2]} for r in query("SELECT id, name, price FROM products")]


@app.post("/api/orders")
def order(product_id: int = 1):
    oid = uuid.uuid4().hex[:12]
    timeout = 2.0
    try:
        r = httpx.post(f"{GATEWAY_URL}/charge", json={"order": oid, "delay": 3.0 if faults["dependency_timeout"] else 0}, timeout=timeout)
        r.raise_for_status()
    except httpx.ReadTimeout:
        log.error("httpx.ReadTimeout: upstream payment gateway did not respond within %.0fms", timeout * 1000)
        raise HTTPException(502, "payment gateway timeout")
    query("INSERT INTO orders(id, product_id, created) VALUES(?,?,?)", (oid, product_id, time.time()))
    return {"order_id": oid}


@app.get("/health")
def health():
    try:
        query("SELECT 1 FROM products LIMIT 1")
        return {"status": "UP", "version": VERSION}
    except Exception as e:
        log.error("health check: database unavailable: OperationalError: %s", e)
        return JSONResponse({"status": "DOWN", "reason": "database unavailable"}, status_code=503)


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/admin/faults")
def set_faults(body: dict, x_admin_token: str = Header("")):
    if not FAULTS_ENABLED or not ADMIN_TOKEN or x_admin_token != ADMIN_TOKEN:
        raise HTTPException(403, "fault injection disabled")
    for k, v in body.items():
        if k not in faults:
            raise HTTPException(422, f"unknown fault {k}")
        faults[k] = v
    _ballast.clear()
    for _ in range(min(int(faults["memory_mb"]), MAX_MEMORY_MB)):  # bounded memory pressure inside this process only
        _ballast.append(bytearray(1024 * 1024))
    log.info("demo faults set: %s", json.dumps(faults))
    return faults
