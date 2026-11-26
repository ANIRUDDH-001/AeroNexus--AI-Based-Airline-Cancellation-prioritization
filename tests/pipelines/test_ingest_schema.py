"""Ingestion schema map: fail-closed loading and header mapping (generic fixture names only)."""
import json

import pandas as pd
import pytest

from pipelines import ingest


def full_schema() -> dict:
    return {
        "files": {k: "x" for k in ingest.FILE_KEYS},
        "legs": {k: f"RAW_{k}" for k in ingest.LEG_KEYS},
        "crew": {k: f"RAW_{k}" for k in ingest.CREW_KEYS},
        "curfew": {k: f"RAW_{k}" for k in ingest.CURFEW_KEYS},
        "tokens": {k: "x" for k in ingest.TOKEN_KEYS},
        "delay_slots": [{"code": "c1", "minutes": "m1", "sub": "s1", "remark": "r1"}],
    }


def test_missing_schema_fails_closed(tmp_path):
    with pytest.raises(ingest.SchemaUnavailable):
        ingest.load_schema(tmp_path / "absent.json")


def test_complete_schema_loads_and_incomplete_is_rejected(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps(full_schema()), encoding="utf-8")
    assert ingest.load_schema(p)["legs"]["std"] == "RAW_std"
    s = full_schema()
    del s["legs"]["std"]
    p.write_text(json.dumps(s), encoding="utf-8")
    with pytest.raises(ingest.SchemaUnavailable, match="std"):
        ingest.load_schema(p)


def test_rename_uses_first_present_alias_and_keeps_order():
    df = pd.DataFrame(columns=["A", "Total B", "C"])
    out, used = ingest.rename_to_keys(df, {"a": "A", "b": ["B", "Total B"]}, "t")
    assert list(out.columns) == ["a", "b", "C"] and used == {"a": "A", "b": "Total B"}


def test_rename_rejects_missing_column_and_key_collision():
    with pytest.raises(ingest.SchemaUnavailable):
        ingest.rename_to_keys(pd.DataFrame(columns=["A"]), {"a": "Z"}, "t")
    with pytest.raises(ingest.SchemaUnavailable, match="collide"):
        ingest.rename_to_keys(pd.DataFrame(columns=["A", "a"]), {"a": "A"}, "t")


def test_hm_parses_signed_clock_minutes():
    assert ingest.hm(pd.Series(["1:05", "-0:30", "bad", None])).tolist()[:2] == [65.0, -30.0]
