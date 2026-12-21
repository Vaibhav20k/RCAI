"""Tiny downstream 'payment gateway' for the demo shop. Sleeps when asked to (dependency-timeout fault)."""
import time

from fastapi import FastAPI

app = FastAPI(title="demo-payment-gateway")


@app.post("/charge")
def charge(body: dict):
    time.sleep(min(float(body.get("delay", 0)), 5.0))
    return {"status": "APPROVED", "order": body.get("order")}


@app.get("/health")
def health():
    return {"status": "UP"}
