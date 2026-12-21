# Canonical serialization + hashing shared by evidence provenance, the audit chain and approvals.
import hashlib
import json
from typing import Any


def canonical_json(obj: Any) -> str:
    # sort_keys + compact separators => same logical object always hashes the same
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_hash(obj: Any) -> str:
    return sha256_hex(canonical_json(obj))
