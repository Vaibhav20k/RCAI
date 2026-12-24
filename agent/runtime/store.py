# Durable SQLite store for investigations, the hash-chained audit/event log, tool executions,
# approvals and evaluation runs. stdlib sqlite3 only: a single-node deployment does not need a server DB.
import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from agent.runtime.canonical import canonical_json, sha256_hex

GENESIS_HASH = "0" * 64

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    incident_id TEXT PRIMARY KEY,
    environment_id TEXT,
    data_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS investigations (
    investigation_id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL,
    idempotency_key TEXT UNIQUE,
    phase TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 0,
    state_json TEXT NOT NULL,
    lease_owner TEXT,
    lease_until REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_inv_incident ON investigations(incident_id);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    investigation_id TEXT,
    ts REAL NOT NULL,
    type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_events_inv ON events(investigation_id, seq);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END;
CREATE TABLE IF NOT EXISTS tool_executions (
    execution_id TEXT PRIMARY KEY,
    investigation_id TEXT,
    idempotency_key TEXT UNIQUE,
    tool_name TEXT NOT NULL,
    args_summary TEXT NOT NULL,
    status TEXT NOT NULL,
    error_class TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    started_at REAL NOT NULL,
    ended_at REAL,
    duration_ms REAL,
    output_summary TEXT,
    result_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_exec_inv ON tool_executions(investigation_id, started_at);
CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    investigation_id TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    proposal_json TEXT NOT NULL,
    status TEXT NOT NULL,
    decided_by TEXT,
    decided_at REAL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS eval_runs (
    run_id TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    finished_at REAL,
    status TEXT NOT NULL,
    config_json TEXT NOT NULL,
    summary_json TEXT
);
CREATE TABLE IF NOT EXISTS eval_results (
    run_id TEXT NOT NULL,
    scenario_id TEXT NOT NULL,
    record_json TEXT NOT NULL,
    PRIMARY KEY (run_id, scenario_id)
);
"""


class ConcurrencyError(Exception):
    """Raised when an optimistic-locking write loses a race."""


class RCAIStore:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            if path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        # BEGIN IMMEDIATE serializes writers so the hash chain and version checks cannot interleave
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def ping(self) -> bool:
        with self._lock:
            return self._conn.execute("SELECT 1").fetchone()[0] == 1

    # ---------------- incidents ----------------
    def save_incident(self, incident_id: str, data: Dict[str, Any], environment_id: Optional[str] = None) -> None:
        now = time.time()
        with self.tx() as c:
            c.execute(
                "INSERT INTO incidents(incident_id, environment_id, data_json, created_at, updated_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(incident_id) DO UPDATE SET data_json=excluded.data_json, updated_at=excluded.updated_at",
                (incident_id, environment_id, json.dumps(data, default=str), now, now),
            )

    def get_incident(self, incident_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT data_json FROM incidents WHERE incident_id=?", (incident_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def list_incidents(self, limit: int = 50, offset: int = 0, environment_id: Optional[str] = None) -> List[Dict[str, Any]]:
        q, args = "SELECT data_json FROM incidents", []
        if environment_id:
            q, args = q + " WHERE environment_id=?", [environment_id]
        q += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        with self._lock:
            rows = self._conn.execute(q, (*args, limit, offset)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def list_practice_incidents(self, limit: int = 200) -> List[Dict[str, Any]]:
        """Newest incidents that belong to no saved website, oldest first."""
        with self._lock:
            rows = self._conn.execute("SELECT data_json FROM incidents WHERE environment_id IS NULL"
                                      " ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [json.loads(r[0]) for r in reversed(rows)]

    # ---------------- investigations ----------------
    def create_investigation(self, investigation_id: str, incident_id: str, phase: str, state: Dict[str, Any],
                             idempotency_key: Optional[str] = None) -> str:
        """Returns the investigation_id; an existing one if the idempotency key was already used."""
        now = time.time()
        with self.tx() as c:
            if idempotency_key:
                row = c.execute("SELECT investigation_id FROM investigations WHERE idempotency_key=?", (idempotency_key,)).fetchone()
                if row:
                    return row[0]
            c.execute(
                "INSERT INTO investigations(investigation_id, incident_id, idempotency_key, phase, version, state_json, created_at, updated_at) "
                "VALUES(?,?,?,?,0,?,?,?)",
                (investigation_id, incident_id, idempotency_key, phase, json.dumps(state, default=str), now, now),
            )
            self._append_event(c, investigation_id, "INVESTIGATION_CREATED", {"incident_id": incident_id, "phase": phase})
        return investigation_id

    def load_investigation(self, investigation_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT investigation_id, incident_id, phase, version, state_json, created_at, updated_at, lease_owner, lease_until "
                "FROM investigations WHERE investigation_id=?", (investigation_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["state"] = json.loads(d.pop("state_json"))
        return d

    def save_investigation(self, investigation_id: str, expected_version: int, phase: str, state: Dict[str, Any],
                           events: Optional[List[Dict[str, Any]]] = None) -> int:
        """Optimistic-locked write of state + its events in one transaction. Returns the new version."""
        with self.tx() as c:
            cur = c.execute(
                "UPDATE investigations SET phase=?, state_json=?, version=version+1, updated_at=? "
                "WHERE investigation_id=? AND version=?",
                (phase, json.dumps(state, default=str), time.time(), investigation_id, expected_version),
            )
            if cur.rowcount != 1:
                raise ConcurrencyError(f"investigation {investigation_id} changed concurrently (expected v{expected_version})")
            for ev in events or []:
                self._append_event(c, investigation_id, ev["type"], ev.get("payload", {}))
        return expected_version + 1

    def list_investigations(self, limit: int = 50, offset: int = 0, incident_id: Optional[str] = None) -> List[Dict[str, Any]]:
        q, args = "SELECT investigation_id, incident_id, phase, version, created_at, updated_at FROM investigations", []
        if incident_id:
            q, args = q + " WHERE incident_id=?", [incident_id]
        q += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        with self._lock:
            return [dict(r) for r in self._conn.execute(q, (*args, limit, offset)).fetchall()]

    def phase_counts(self) -> Dict[str, int]:
        with self._lock:
            return {r[0]: r[1] for r in self._conn.execute("SELECT phase, COUNT(*) FROM investigations GROUP BY phase")}

    def acquire_lease(self, investigation_id: str, owner: str, ttl_seconds: float = 120.0) -> bool:
        now = time.time()
        with self.tx() as c:
            cur = c.execute(
                "UPDATE investigations SET lease_owner=?, lease_until=? WHERE investigation_id=? "
                "AND (lease_until IS NULL OR lease_until < ? OR lease_owner=?)",
                (owner, now + ttl_seconds, investigation_id, now, owner),
            )
            return cur.rowcount == 1

    def release_lease(self, investigation_id: str, owner: str) -> None:
        with self.tx() as c:
            c.execute("UPDATE investigations SET lease_owner=NULL, lease_until=NULL WHERE investigation_id=? AND lease_owner=?",
                      (investigation_id, owner))

    def resumable_investigations(self, active_phases: List[str]) -> List[str]:
        marks = ",".join("?" * len(active_phases))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT investigation_id FROM investigations WHERE phase IN ({marks}) "
                "AND (lease_until IS NULL OR lease_until < ?) ORDER BY created_at", (*active_phases, time.time())).fetchall()
        return [r[0] for r in rows]

    # ---------------- hash-chained events ----------------
    def _append_event(self, c: sqlite3.Connection, investigation_id: Optional[str], etype: str, payload: Dict[str, Any]) -> int:
        row = c.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        prev = row[0] if row else GENESIS_HASH
        ts = time.time()
        body = canonical_json({"investigation_id": investigation_id, "ts": ts, "type": etype, "payload": payload})
        h = sha256_hex(prev + body)
        cur = c.execute("INSERT INTO events(investigation_id, ts, type, payload_json, prev_hash, hash) VALUES(?,?,?,?,?,?)",
                        (investigation_id, ts, etype, canonical_json(payload), prev, h))
        return cur.lastrowid

    def append_event(self, investigation_id: Optional[str], etype: str, payload: Dict[str, Any]) -> int:
        with self.tx() as c:
            return self._append_event(c, investigation_id, etype, payload)

    def list_events(self, investigation_id: Optional[str] = None, after_seq: int = 0, limit: int = 500) -> List[Dict[str, Any]]:
        q = "SELECT seq, investigation_id, ts, type, payload_json, prev_hash, hash FROM events WHERE seq > ?"
        args: List[Any] = [after_seq]
        if investigation_id:
            q += " AND investigation_id=?"
            args.append(investigation_id)
        q += " ORDER BY seq LIMIT ?"
        with self._lock:
            rows = self._conn.execute(q, (*args, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d.pop("payload_json"))
            out.append(d)
        return out

    def verify_chain(self) -> Dict[str, Any]:
        """Recompute every link. Detects edits made outside the app (the triggers block in-app edits)."""
        prev = GENESIS_HASH
        count = 0
        with self._lock:
            rows = self._conn.execute("SELECT seq, investigation_id, ts, type, payload_json, prev_hash, hash FROM events ORDER BY seq").fetchall()
        for r in rows:
            body = canonical_json({"investigation_id": r["investigation_id"], "ts": r["ts"], "type": r["type"],
                                   "payload": json.loads(r["payload_json"])})
            if r["prev_hash"] != prev or sha256_hex(prev + body) != r["hash"]:
                return {"valid": False, "events_checked": count, "broken_at_seq": r["seq"]}
            prev = r["hash"]
            count += 1
        return {"valid": True, "events_checked": count, "head_hash": prev}

    # ---------------- tool executions ----------------
    def find_execution(self, idempotency_key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tool_executions WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        return dict(row) if row else None

    def start_execution(self, execution_id: str, investigation_id: Optional[str], idempotency_key: Optional[str],
                        tool_name: str, args_summary: str) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO tool_executions(execution_id, investigation_id, idempotency_key, tool_name, args_summary, status, started_at) "
                      "VALUES(?,?,?,?,?,'RUNNING',?)",
                      (execution_id, investigation_id, idempotency_key, tool_name, args_summary, time.time()))

    def finish_execution(self, execution_id: str, status: str, error_class: Optional[str], attempts: int,
                         duration_ms: float, output_summary: str, result: Optional[Dict[str, Any]]) -> None:
        with self.tx() as c:
            c.execute("UPDATE tool_executions SET status=?, error_class=?, attempts=?, ended_at=?, duration_ms=?, output_summary=?, result_json=? "
                      "WHERE execution_id=?",
                      (status, error_class, attempts, time.time(), duration_ms, output_summary,
                       json.dumps(result, default=str) if result is not None else None, execution_id))

    def list_executions(self, investigation_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT execution_id, investigation_id, tool_name, args_summary, status, error_class, attempts, started_at, ended_at, "
                "duration_ms, output_summary FROM tool_executions WHERE investigation_id=? ORDER BY started_at", (investigation_id,)).fetchall()
        return [dict(r) for r in rows]

    # ---------------- approvals ----------------
    def create_approval(self, investigation_id: str, action_hash: str, proposal: Dict[str, Any]) -> str:
        approval_id = f"apr_{uuid.uuid4().hex[:12]}"
        with self.tx() as c:
            c.execute("INSERT INTO approvals(approval_id, investigation_id, action_hash, proposal_json, status, created_at) VALUES(?,?,?,?, 'PENDING', ?)",
                      (approval_id, investigation_id, action_hash, canonical_json(proposal), time.time()))
        return approval_id

    def get_approval(self, approval_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["proposal"] = json.loads(d.pop("proposal_json"))
        return d

    def decide_approval(self, approval_id: str, action_hash: str, approve: bool, decided_by: str) -> bool:
        """Only a PENDING approval whose hash matches exactly can be decided, and only once."""
        with self.tx() as c:
            cur = c.execute("UPDATE approvals SET status=?, decided_by=?, decided_at=? WHERE approval_id=? AND action_hash=? AND status='PENDING'",
                            ("APPROVED" if approve else "REJECTED", decided_by, time.time(), approval_id, action_hash))
            if cur.rowcount != 1:
                return False
            row = c.execute("SELECT investigation_id FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
            self._append_event(c, row[0], "APPROVAL_DECIDED", {"approval_id": approval_id, "approved": approve, "decided_by": decided_by})
            return True

    def consume_approval(self, approval_id: str, action_hash: str) -> bool:
        """Single-use: flips APPROVED -> CONSUMED atomically. A second consumer gets False."""
        with self.tx() as c:
            cur = c.execute("UPDATE approvals SET status='CONSUMED' WHERE approval_id=? AND action_hash=? AND status='APPROVED'",
                            (approval_id, action_hash))
            return cur.rowcount == 1

    def mark_approval_executed(self, approval_id: str, action_hash: str) -> bool:
        """Second single-use gate, flipped by the policy check right before the side effect."""
        with self.tx() as c:
            cur = c.execute("UPDATE approvals SET status='EXECUTED' WHERE approval_id=? AND action_hash=? AND status='CONSUMED'",
                            (approval_id, action_hash))
            if cur.rowcount == 1:
                row = c.execute("SELECT investigation_id FROM approvals WHERE approval_id=?", (approval_id,)).fetchone()
                self._append_event(c, row[0], "APPROVAL_USED", {"approval_id": approval_id})
            return cur.rowcount == 1

    # ---------------- evaluation ----------------
    def create_eval_run(self, run_id: str, config: Dict[str, Any]) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO eval_runs(run_id, created_at, status, config_json) VALUES(?,?, 'RUNNING', ?)",
                      (run_id, time.time(), canonical_json(config)))

    def save_eval_result(self, run_id: str, scenario_id: str, record: Dict[str, Any]) -> None:
        with self.tx() as c:
            c.execute("INSERT OR REPLACE INTO eval_results(run_id, scenario_id, record_json) VALUES(?,?,?)",
                      (run_id, scenario_id, json.dumps(record, default=str)))

    def finish_eval_run(self, run_id: str, status: str, summary: Dict[str, Any]) -> None:
        with self.tx() as c:
            c.execute("UPDATE eval_runs SET status=?, finished_at=?, summary_json=? WHERE run_id=?",
                      (status, time.time(), json.dumps(summary, default=str), run_id))

    def list_eval_runs(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT run_id, created_at, finished_at, status, config_json, summary_json FROM eval_runs "
                                      "ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["config"] = json.loads(d.pop("config_json"))
            d["summary"] = json.loads(d["summary_json"]) if d["summary_json"] else None
            d.pop("summary_json")
            out.append(d)
        return out

    def get_eval_results(self, run_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT record_json FROM eval_results WHERE run_id=? ORDER BY scenario_id", (run_id,)).fetchall()
        return [json.loads(r[0]) for r in rows]
