import sqlite3

import pytest

from agent.runtime.store import ConcurrencyError, RCAIStore
from observability.models import EvidenceSource, EvidenceType, NormalizedEvidence


def test_hash_chain_detects_out_of_band_tampering(tmp_path):
    db = str(tmp_path / "s.db")
    s = RCAIStore(db)
    for i in range(5):
        s.append_event("inv1", "E", {"i": i})
    assert s.verify_chain()["valid"] is True
    # in-app modification is blocked by triggers
    with pytest.raises(sqlite3.DatabaseError):
        s._conn.execute("UPDATE events SET payload_json='{}' WHERE seq=2")
    # an attacker with raw file access drops the trigger and edits a row: verification catches it
    raw = sqlite3.connect(db)
    raw.execute("DROP TRIGGER events_no_update")
    raw.execute("UPDATE events SET payload_json='{\"i\":99}' WHERE seq=3")
    raw.commit()
    raw.close()
    res = RCAIStore(db).verify_chain()
    assert res["valid"] is False and res["broken_at_seq"] == 3


def test_optimistic_locking_rejects_stale_writer():
    s = RCAIStore(":memory:")
    s.create_investigation("inv1", "inc1", "RECEIVED", {"x": 1})
    s.save_investigation("inv1", 0, "VALIDATING", {"x": 2})
    with pytest.raises(ConcurrencyError):
        s.save_investigation("inv1", 0, "VALIDATING", {"x": 3})  # second writer based on old version


def test_idempotency_key_returns_existing_investigation():
    s = RCAIStore(":memory:")
    a = s.create_investigation("inv_a", "inc1", "RECEIVED", {}, idempotency_key="k1")
    b = s.create_investigation("inv_b", "inc1", "RECEIVED", {}, idempotency_key="k1")
    assert a == b == "inv_a"


def test_approval_is_single_use_and_hash_bound():
    s = RCAIStore(":memory:")
    aid = s.create_approval("inv1", "h" * 64, {"action": "rollback"})
    assert s.decide_approval(aid, "x" * 64, True, "op") is False  # wrong hash
    assert s.decide_approval(aid, "h" * 64, True, "op") is True
    assert s.decide_approval(aid, "h" * 64, True, "op") is False  # already decided
    assert s.consume_approval(aid, "h" * 64) is True
    assert s.consume_approval(aid, "h" * 64) is False
    assert s.mark_approval_executed(aid, "h" * 64) is True
    assert s.mark_approval_executed(aid, "h" * 64) is False


def test_lease_prevents_two_workers():
    s = RCAIStore(":memory:")
    s.create_investigation("inv1", "inc1", "RECEIVED", {})
    assert s.acquire_lease("inv1", "w1") is True
    assert s.acquire_lease("inv1", "w2") is False
    s.release_lease("inv1", "w1")
    assert s.acquire_lease("inv1", "w2") is True


def test_evidence_hash_is_canonical_and_verifiable():
    ev = NormalizedEvidence.create(EvidenceSource.METRICS, EvidenceType.METRIC_SERIES, "cpu", {"b": 1, "a": 2}, "q", "c")
    assert len(ev.provenance.hash_signature) == 64 and ev.verify_integrity()
    ev.data["a"] = 3  # tamper after collection
    assert ev.verify_integrity() is False
