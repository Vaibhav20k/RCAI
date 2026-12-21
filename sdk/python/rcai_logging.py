"""Minimal RCAI log shipper for Python apps (stdlib only).

    import logging
    from rcai_logging import RCAIHandler
    logging.getLogger().addHandler(RCAIHandler("http://rcai:8000", token=os.environ["RCAI_INGEST_TOKEN"], service="shop-api"))

Records are batched and posted to POST /api/v1/ingest/logs from a background thread. If RCAI is unreachable the
batch is dropped after a few retries and counted (never blocks or crashes the application).
Pass trace/request ids with `logger.error("...", extra={"trace_id": tid, "request_id": rid})`.
"""
import json
import logging
import queue
import threading
import time
import traceback
import urllib.error
import urllib.request
from typing import Optional


class RCAIHandler(logging.Handler):
    def __init__(self, base_url: str, token: str, service: str, version: Optional[str] = None,
                 batch_size: int = 100, flush_interval: float = 2.0, max_queue: int = 10000):
        super().__init__()
        self.url = base_url.rstrip("/") + "/api/v1/ingest/logs"
        self.token, self.service, self.version = token, service, version
        self.batch_size, self.flush_interval = batch_size, flush_interval
        self.q: "queue.Queue[dict]" = queue.Queue(maxsize=max_queue)
        self.dropped = 0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, name="rcai-log-shipper", daemon=True)
        self._t.start()

    def emit(self, record: logging.LogRecord) -> None:
        doc = {"timestamp": record.created, "level": record.levelname, "service": self.service,
               "message": record.getMessage(), "logger": record.name}
        if self.version:
            doc["version"] = self.version
        for k in ("trace_id", "request_id", "route", "status_code", "duration_ms"):
            if hasattr(record, k):
                doc[k] = getattr(record, k)
        if record.exc_info:
            doc["exception"] = f"{record.exc_info[0].__name__}: {record.exc_info[1]}"
            doc["stack_trace"] = "".join(traceback.format_exception(*record.exc_info))
        try:
            self.q.put_nowait(doc)
        except queue.Full:
            self.dropped += 1

    def _post(self, batch) -> None:
        body = json.dumps({"logs": batch}).encode()
        req = urllib.request.Request(self.url, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "X-RCAI-Ingest-Token": self.token})
        for attempt in range(3):
            try:
                urllib.request.urlopen(req, timeout=5).read()
                return
            except (urllib.error.URLError, OSError):
                time.sleep(0.5 * (2 ** attempt))
        self.dropped += len(batch)

    def _run(self) -> None:
        while not self._stop.is_set():
            batch, deadline = [], time.time() + self.flush_interval
            while len(batch) < self.batch_size and time.time() < deadline:
                try:
                    batch.append(self.q.get(timeout=max(0.05, deadline - time.time())))
                except queue.Empty:
                    pass
            if batch:
                self._post(batch)

    def close(self) -> None:
        self._stop.set()
        rest = []
        while not self.q.empty():
            rest.append(self.q.get_nowait())
        if rest:
            self._post(rest)
        super().close()
