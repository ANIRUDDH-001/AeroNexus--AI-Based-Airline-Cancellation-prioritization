"""Provenance and audit helpers shared by every core operation (real-data core, contract >= 1.0)."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime

from aeronexus_core.contracts.types import AuditRecord, Provenance

CORE_VERSION = "2.0.0-dev"


def digest(obj) -> str:
    if hasattr(obj, "model_dump_json"):
        text = obj.model_dump_json()
    else:
        text = json.dumps(obj, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def now_utc() -> datetime:
    return datetime.now(UTC)


def provenance(**kw) -> Provenance:
    return Provenance(core_version=CORE_VERSION, generated_at_utc=now_utc(), **kw)


@contextmanager
def audited(operation: str, request, prov_kw: dict | None = None):
    """Yields a mutable dict; on exit builds box['audit'] (AuditRecord) with wall time and digests."""
    t0 = time.perf_counter()
    box: dict = {"notes": [], "prov": dict(prov_kw or {}), "outputs": None}
    yield box
    box["audit"] = AuditRecord(request_id=getattr(request, "request_id", None) or str(uuid.uuid4()), operation=operation,
                               provenance=provenance(**box["prov"]), inputs_digest=digest(request),
                               outputs_digest=digest(box["outputs"]) if box["outputs"] is not None else None,
                               wall_ms=round((time.perf_counter() - t0) * 1000, 2), notes=box["notes"])
