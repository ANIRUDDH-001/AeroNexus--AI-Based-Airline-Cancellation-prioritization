"""Append-only local research ledger (confidential; never synced or committed).

Six JSONL streams under ../ledger/: data, experiments, decisions, assumptions, failures, requirements.
Records are never rewritten; a correction is a new record with `supersedes` pointing at the old id.
`render()` writes a human-readable ledger/LEDGER.md summary from the JSONL files.
"""
from __future__ import annotations

import datetime as _dt
import json
import pathlib

from pipelines._root import ROOT_DIR

ROOT = ROOT_DIR
LEDGER = ROOT / "ledger"
STREAMS = {"data": "D", "experiments": "E", "decisions": "DEC", "assumptions": "A", "failures": "F", "requirements": "R"}
CATEGORIES = {"directly_observed", "experimentally_validated", "officially_specified", "inferred", "hypothesized",
              "unverified", "blocked", "user_decision", "mentor_guidance", "engineering_assumption", "recommendation"}


def _path(stream: str) -> pathlib.Path:
    if stream not in STREAMS:
        raise ValueError(f"unknown stream {stream}")
    LEDGER.mkdir(parents=True, exist_ok=True)
    return LEDGER / f"{stream}.jsonl"


def records(stream: str) -> list[dict]:
    """All records of a stream, in append order."""
    p = _path(stream)
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def append(stream: str, rec: dict, rec_id: str | None = None) -> str:
    """Append one record; assigns `<prefix>-NNN` id unless given; returns the id. Rejects duplicate ids."""
    existing = records(stream)
    ids = {r["id"] for r in existing}
    if rec_id is None:
        rec_id = f"{STREAMS[stream]}-{len(existing) + 1:03d}"
    if rec_id in ids:
        raise ValueError(f"id {rec_id} already in {stream}; append a superseding record instead")
    cat = rec.get("category")
    if cat is not None and cat not in CATEGORIES:
        raise ValueError(f"unknown category {cat}")
    full = {"id": rec_id, "recorded_at": _dt.datetime.now().isoformat(timespec="seconds"), **rec}
    with _path(stream).open("a", encoding="utf-8") as f:
        f.write(json.dumps(full, default=str, ensure_ascii=False) + "\n")
    return rec_id


def code_version() -> str:
    """sha256 of pipelines/*.py contents, so every record names the code that produced it."""
    import hashlib
    h = hashlib.sha256()
    for p in sorted(pathlib.Path(__file__).resolve().parent.glob("*.py")):
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


def render() -> pathlib.Path:
    """Write ledger/LEDGER.md: one table per stream with id, date, title/status, category."""
    out = ["# AeroNexus research ledger (CONFIDENTIAL — local only)", ""]
    for s in STREAMS:
        recs = records(s)
        out += [f"## {s} ({len(recs)})", "", "| id | when | title | status | category |", "|---|---|---|---|---|"]
        for r in recs:
            title = str(r.get("title") or r.get("question") or r.get("assumption") or r.get("decision") or "")[:110]
            out.append(f"| {r['id']} | {r['recorded_at'][:16]} | {title} | {r.get('status', '')} | {r.get('category', '')} |")
        out.append("")
    p = LEDGER / "LEDGER.md"
    p.write_text("\n".join(out), encoding="utf-8")
    return p
