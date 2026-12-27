# Environment registry, encrypted secrets, normalized logs and change events. Shares the RCAIStore connection
# so everything (incl. the audit chain) lives in one transactional database. Every query is scoped by environment_id.
import hashlib
import json
import secrets as pysecrets
import time
import uuid
from typing import Any, Dict, List, Optional

from agent.runtime.store import RCAIStore

SCHEMA = """
CREATE TABLE IF NOT EXISTS environments (
    environment_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    config_json TEXT NOT NULL,
    ingest_token_hash TEXT NOT NULL,
    status_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS env_secrets (
    environment_id TEXT NOT NULL,
    name TEXT NOT NULL,
    ciphertext TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (environment_id, name)
);
CREATE TABLE IF NOT EXISTS env_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    environment_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    ts REAL NOT NULL,
    severity TEXT NOT NULL,
    service TEXT NOT NULL,
    message TEXT NOT NULL,
    exception TEXT,
    stack_trace TEXT,
    request_id TEXT,
    trace_id TEXT,
    user_id TEXT,
    source TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    ingested_at REAL NOT NULL,
    UNIQUE (environment_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS ix_envlogs_ts ON env_logs(environment_id, ts);
CREATE INDEX IF NOT EXISTS ix_envlogs_svc ON env_logs(environment_id, service, severity, ts);
CREATE INDEX IF NOT EXISTS ix_envlogs_trace ON env_logs(environment_id, trace_id);
CREATE TABLE IF NOT EXISTS env_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    environment_id TEXT NOT NULL,
    service TEXT NOT NULL,
    kind TEXT NOT NULL,
    version TEXT,
    description TEXT,
    ts REAL NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_envchanges ON env_changes(environment_id, service, ts);
CREATE TABLE IF NOT EXISTS env_health (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    environment_id TEXT NOT NULL,
    ts REAL NOT NULL,
    result_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_envhealth ON env_health(environment_id, ts);
"""

SEVERITY_RANK = {"DEBUG": 10, "INFO": 20, "WARN": 30, "WARNING": 30, "ERROR": 40, "CRITICAL": 50, "FATAL": 50}


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class EnvironmentStore:
    def __init__(self, store: RCAIStore):
        self.s = store
        with store._lock:
            store._conn.executescript(SCHEMA)

    # ---------------- environments ----------------
    def create(self, config: Dict[str, Any]) -> Dict[str, Any]:
        env_id = f"env_{uuid.uuid4().hex[:10]}"
        token = f"rcai_ing_{pysecrets.token_urlsafe(24)}"
        now = time.time()
        with self.s.tx() as c:
            c.execute("INSERT INTO environments(environment_id, name, config_json, ingest_token_hash, created_at, updated_at) "
                      "VALUES(?,?,?,?,?,?)", (env_id, config["name"], json.dumps(config), hash_token(token), now, now))
            self.s._append_event(c, None, "ENVIRONMENT_CREATED", {"environment_id": env_id, "name": config["name"]})
        return {"environment_id": env_id, "ingest_token": token}  # token shown once, only its hash is stored

    def update(self, env_id: str, config: Dict[str, Any]) -> None:
        with self.s.tx() as c:
            cur = c.execute("UPDATE environments SET config_json=?, name=?, updated_at=? WHERE environment_id=?",
                            (json.dumps(config), config["name"], time.time(), env_id))
            if cur.rowcount != 1:
                raise KeyError(env_id)
            self.s._append_event(c, None, "ENVIRONMENT_UPDATED", {"environment_id": env_id})

    def delete(self, env_id: str) -> None:
        """Removes the website and its own data. Past incidents and the audit log stay: the log is one hash chain."""
        with self.s.tx() as c:
            for t in ("env_secrets", "env_logs", "env_changes", "env_health"):
                c.execute(f"DELETE FROM {t} WHERE environment_id=?", (env_id,))
            if c.execute("DELETE FROM environments WHERE environment_id=?", (env_id,)).rowcount != 1:
                raise KeyError(env_id)
            self.s._append_event(c, None, "ENVIRONMENT_DELETED", {"environment_id": env_id})

    def rotate_ingest_token(self, env_id: str) -> str:
        token = f"rcai_ing_{pysecrets.token_urlsafe(24)}"
        with self.s.tx() as c:
            cur = c.execute("UPDATE environments SET ingest_token_hash=?, updated_at=? WHERE environment_id=?",
                            (hash_token(token), time.time(), env_id))
            if cur.rowcount != 1:
                raise KeyError(env_id)
            self.s._append_event(c, None, "INGEST_TOKEN_ROTATED", {"environment_id": env_id})
        return token

    def get(self, env_id: str) -> Optional[Dict[str, Any]]:
        with self.s._lock:
            r = self.s._conn.execute("SELECT environment_id, config_json, status_json, created_at, updated_at FROM environments "
                                     "WHERE environment_id=?", (env_id,)).fetchone()
        return self._row(r) if r else None

    def list(self) -> List[Dict[str, Any]]:
        with self.s._lock:
            rows = self.s._conn.execute("SELECT environment_id, config_json, status_json, created_at, updated_at FROM environments "
                                        "ORDER BY created_at").fetchall()
        return [self._row(r) for r in rows]

    def env_for_token(self, token: str) -> Optional[str]:
        with self.s._lock:
            r = self.s._conn.execute("SELECT environment_id FROM environments WHERE ingest_token_hash=?", (hash_token(token),)).fetchone()
        return r[0] if r else None

    def set_status(self, env_id: str, key: str, value: Dict[str, Any]) -> None:
        with self.s.tx() as c:
            row = c.execute("SELECT status_json FROM environments WHERE environment_id=?", (env_id,)).fetchone()
            if not row:
                raise KeyError(env_id)
            st = json.loads(row[0])
            st[key] = {**value, "checked_at": time.time()}
            c.execute("UPDATE environments SET status_json=? WHERE environment_id=?", (json.dumps(st), env_id))

    @staticmethod
    def _row(r) -> Dict[str, Any]:
        return {"environment_id": r[0], "config": json.loads(r[1]), "status": json.loads(r[2]), "created_at": r[3], "updated_at": r[4]}

    # ---------------- secrets (ciphertext only) ----------------
    def put_secret(self, env_id: str, name: str, ciphertext: str) -> None:
        with self.s.tx() as c:
            c.execute("INSERT INTO env_secrets(environment_id, name, ciphertext, updated_at) VALUES(?,?,?,?) "
                      "ON CONFLICT(environment_id, name) DO UPDATE SET ciphertext=excluded.ciphertext, updated_at=excluded.updated_at",
                      (env_id, name, ciphertext, time.time()))
            self.s._append_event(c, None, "SECRET_UPDATED", {"environment_id": env_id, "name": name})  # name only, never value

    def get_secret(self, env_id: str, name: str) -> Optional[str]:
        with self.s._lock:
            r = self.s._conn.execute("SELECT ciphertext FROM env_secrets WHERE environment_id=? AND name=?", (env_id, name)).fetchone()
        return r[0] if r else None

    def secret_names(self, env_id: str) -> List[str]:
        with self.s._lock:
            return [r[0] for r in self.s._conn.execute("SELECT name FROM env_secrets WHERE environment_id=? ORDER BY name", (env_id,))]

    def all_secrets(self) -> List[tuple]:
        with self.s._lock:
            return list(self.s._conn.execute("SELECT environment_id, name, ciphertext FROM env_secrets"))

    # ---------------- logs ----------------
    def insert_logs(self, env_id: str, records: List[Dict[str, Any]]) -> Dict[str, int]:
        inserted = dup = 0
        now = time.time()
        with self.s.tx() as c:
            for r in records:
                cur = c.execute(
                    "INSERT OR IGNORE INTO env_logs(environment_id, fingerprint, ts, severity, service, message, exception, stack_trace, "
                    "request_id, trace_id, user_id, source, metadata_json, ingested_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (env_id, r["fingerprint"], r["ts"], r["severity"], r["service"], r["message"], r.get("exception"),
                     r.get("stack_trace"), r.get("request_id"), r.get("trace_id"), r.get("user_id"), r["source"],
                     json.dumps(r.get("metadata", {}), default=str), now))
                if cur.rowcount == 1:
                    inserted += 1
                else:
                    dup += 1
        return {"inserted": inserted, "duplicates": dup}

    def search_logs(self, env_id: str, service: Optional[str] = None, min_severity: Optional[str] = None,
                    text: Optional[str] = None, start_ts: Optional[float] = None, end_ts: Optional[float] = None,
                    trace_id: Optional[str] = None, limit: int = 200, offset: int = 0) -> List[Dict[str, Any]]:
        q = ["SELECT id, ts, severity, service, message, exception, stack_trace, request_id, trace_id, source, metadata_json "
             "FROM env_logs WHERE environment_id=?"]
        a: List[Any] = [env_id]
        if service:
            q.append("AND service=?"); a.append(service)
        if min_severity:
            sev = [k for k, v in SEVERITY_RANK.items() if v >= SEVERITY_RANK.get(min_severity.upper(), 0)]
            q.append(f"AND severity IN ({','.join('?' * len(sev))})"); a.extend(sev)
        if text:
            q.append("AND (message LIKE ? OR exception LIKE ?)"); a.extend([f"%{text}%", f"%{text}%"])
        if start_ts is not None:
            q.append("AND ts >= ?"); a.append(start_ts)
        if end_ts is not None:
            q.append("AND ts <= ?"); a.append(end_ts)
        if trace_id:
            q.append("AND trace_id=?"); a.append(trace_id)
        q.append("ORDER BY ts DESC LIMIT ? OFFSET ?"); a.extend([limit, offset])
        with self.s._lock:
            rows = self.s._conn.execute(" ".join(q), a).fetchall()
        cols = ["id", "ts", "severity", "service", "message", "exception", "stack_trace", "request_id", "trace_id", "source", "metadata"]
        out = []
        for r in rows:
            d = dict(zip(cols, r))
            d["metadata"] = json.loads(d["metadata"])
            out.append(d)
        return out

    def services(self, env_id: str) -> List[str]:
        with self.s._lock:
            # jumps from one name to the next in ix_envlogs_svc; DISTINCT reads every log, on every investigation step
            return [r[0] for r in self.s._conn.execute(
                "WITH RECURSIVE s(name) AS (SELECT MIN(service) FROM env_logs WHERE environment_id=:e UNION ALL "
                "SELECT (SELECT MIN(service) FROM env_logs WHERE environment_id=:e AND service > s.name) FROM s WHERE s.name IS NOT NULL) "
                "SELECT name FROM s WHERE name IS NOT NULL", {"e": env_id})]

    def log_stats(self, env_id: str, since: float) -> List[Dict[str, Any]]:
        with self.s._lock:
            rows = self.s._conn.execute(
                "SELECT service, COUNT(*), SUM(severity IN ('ERROR','CRITICAL','FATAL')) FROM env_logs "
                "WHERE environment_id=? AND ts>=? GROUP BY +service", (env_id, since)).fetchall()  # the + makes SQLite use the time index
        return [{"service": r[0], "total": r[1], "errors": r[2] or 0} for r in rows]

    # ---------------- changes (deploys, config, migrations, dependency updates) ----------------
    def add_change(self, env_id: str, service: str, kind: str, version: Optional[str], description: str,
                   ts: Optional[float] = None, metadata: Optional[Dict[str, Any]] = None) -> None:
        with self.s.tx() as c:
            c.execute("INSERT INTO env_changes(environment_id, service, kind, version, description, ts, metadata_json) VALUES(?,?,?,?,?,?,?)",
                      (env_id, service, kind, version, description, ts or time.time(), json.dumps(metadata or {})))

    def changes(self, env_id: str, service: Optional[str] = None, since: Optional[float] = None) -> List[Dict[str, Any]]:
        q, a = "SELECT service, kind, version, description, ts, metadata_json FROM env_changes WHERE environment_id=?", [env_id]
        if service:
            q += " AND service=?"; a.append(service)
        if since:
            q += " AND ts>=?"; a.append(since)
        with self.s._lock:
            rows = self.s._conn.execute(q + " ORDER BY ts", a).fetchall()
        return [{"service": r[0], "kind": r[1], "version": r[2], "description": r[3], "ts": r[4], "metadata": json.loads(r[5])} for r in rows]

    # ---------------- health checks ----------------
    def add_health(self, env_id: str, result: Dict[str, Any]) -> None:
        with self.s.tx() as c:
            c.execute("INSERT INTO env_health(environment_id, ts, result_json) VALUES(?,?,?)", (env_id, time.time(), json.dumps(result, default=str)))

    def health_history(self, env_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        with self.s._lock:
            rows = self.s._conn.execute("SELECT ts, result_json FROM env_health WHERE environment_id=? ORDER BY ts DESC LIMIT ?",
                                        (env_id, limit)).fetchall()
        return [{"ts": r[0], **json.loads(r[1])} for r in rows]
