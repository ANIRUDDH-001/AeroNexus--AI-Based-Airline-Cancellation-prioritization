"""Regression tests for the independent engineering review (findings B, C, D, E, F).

Hand-written fixtures only (tests/core/fixtures.py, core_fixtures.py); no operational data.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import pytest

from aeronexus_core.capability.registry import OPERATION_CAPABILITY
from aeronexus_core.contracts.types import (
    CapabilityStatus,
    CutAllocationRequest,
    RecoveryRequest,
    ResponseStatus,
)
from aeronexus_core.engine import BoundedCache, ServingModels
from aeronexus_core.forecast.bundle import MANIFEST, verify_bundle, write_manifest
from aeronexus_core.forecast.registry import ModelRegistry
from aeronexus_core.service import CTX_CACHE, DAY_CACHE, CoreService
from aeronexus_core.verification.allocation import verify_allocation

from .core_fixtures import models, noisy_models, registry, rotation

REPO = Path(__file__).resolve().parents[2]


def caps(svc) -> dict[str, CapabilityStatus]:
    return {c.capability_id: c.status for c in svc.capabilities()}


# ---------------------------------------------------------------- B: capability status reflects what can execute
def test_missing_costs_and_models_never_advertise_available():
    c = caps(CoreService(None, ServingModels(unavailable={"serving_bundle": "MANIFEST.json missing"}), None))
    assert c["cut_allocation"] == CapabilityStatus.UNAVAILABLE
    assert c["network_recovery"] == CapabilityStatus.UNAVAILABLE
    assert c["cost_semantics"] == CapabilityStatus.UNAVAILABLE
    assert c["network_simulation"] == CapabilityStatus.UNAVAILABLE
    assert c["delay_forecast"] == CapabilityStatus.PARTIAL  # documented H0 fallback still answers


def test_partial_models_report_fallback_not_available():
    svc = CoreService(None, models(), registry())  # physical rule only, no residual model, no history backend
    c = caps(svc)
    assert c["delay_forecast"] == CapabilityStatus.PARTIAL
    assert c["network_simulation"] == CapabilityStatus.PARTIAL
    assert c["cut_allocation"] == CapabilityStatus.AVAILABLE
    assert c["network_recovery"] == CapabilityStatus.PARTIAL
    reason = {x.capability_id: x.reason for x in svc.capabilities()}
    assert reason["delay_forecast"].startswith("FALLBACK")


def test_endpoint_behaviour_matches_advertised_status():
    s = rotation()
    req = CutAllocationRequest(request_id="c", snapshot=s, station="AAA", window_start_utc=s.as_of_utc,
                               window_end_utc=s.legs[-1].std_utc, cut_target=1)
    svc = CoreService(None, models(), None)
    assert caps(svc)["cut_allocation"] == CapabilityStatus.UNAVAILABLE
    r = svc.allocate_cuts(req)
    assert r.status == ResponseStatus.ERROR
    assert {x.capability_id: x.status for x in r.capabilities}["cut_allocation"] == CapabilityStatus.UNAVAILABLE
    ok = CoreService(None, models(), registry()).allocate_cuts(req)
    assert ok.status == ResponseStatus.OK
    assert {x.capability_id: x.status for x in ok.capabilities}["cut_allocation"] == CapabilityStatus.AVAILABLE


def test_api_adapter_refuses_unavailable_operations():
    from aeronexus_api.operations_core import CoreAdapter, CoreUnavailable

    adapter = CoreAdapter()
    adapter.service = CoreService(None, models(), None)
    adapter._shared_slot = Path("unused.lock")
    assert not adapter.connected("allocate_cuts") and adapter.operation_status("allocate_cuts") == "UNAVAILABLE"
    assert adapter.connected("forecast") and adapter.operation_status("forecast") == "DEGRADED"
    with pytest.raises(CoreUnavailable):
        adapter.execute("allocate_cuts", None)
    assert set(OPERATION_CAPABILITY) == {"forecast", "allocate_cuts", "simulate", "recommend_recovery", "reconstruct"}


def test_corrupted_bundle_from_env_degrades_with_reason(tmp_path, monkeypatch):
    d = tmp_path / "models" / "serving"
    d.mkdir(parents=True)
    (d / "CURRENT.json").write_text("[1, 2]", encoding="utf-8")
    monkeypatch.setenv("AERONEXUS_CONFIDENTIAL_ROOT", str(tmp_path))
    svc = CoreService.from_env()
    assert "serving_bundle" in svc.models.unavailable
    assert caps(svc)["delay_forecast"] == CapabilityStatus.PARTIAL
    assert caps(svc)["cut_allocation"] == CapabilityStatus.UNAVAILABLE


# ---------------------------------------------------------------- C: bounded caches
def test_bounded_cache_evicts_least_recent():
    c = BoundedCache(2)
    c["a"], c["b"] = 1, 2
    assert c["a"] == 1  # refresh a
    c["c"] = 3
    assert list(c) == ["a", "c"] and c.evictions == 1
    assert c.setdefault("d", {}) == {} and len(c) == 2
    with pytest.raises(ValueError):
        BoundedCache(0)


def test_service_day_caches_stay_bounded_across_many_dates():
    from datetime import date, timedelta

    svc = CoreService(None, models(), registry())
    assert isinstance(svc._hist, BoundedCache) and svc._hist.maxsize == DAY_CACHE
    for i in range(DAY_CACHE * 3):
        svc._priors_for(date(2025, 1, 1) + timedelta(days=i))
        svc._hist[date(2025, 1, 1) + timedelta(days=i)] = None
    st = svc.cache_stats()
    assert st["prior_days"] == DAY_CACHE and st["history_days"] == DAY_CACHE


def test_recovery_scenario_cache_bounded_across_seeds_and_snapshots():
    svc = CoreService(None, noisy_models(), registry())
    for k in range(CTX_CACHE + 2):
        s = rotation(sid=f"rot{k}")
        for seed in range(6):
            r = svc.recommend_recovery(RecoveryRequest(request_id=f"r{k}{seed}", snapshot=s, seed=seed, n_scenarios=2,
                                                       budget_ms=20000))
            assert r.status in (ResponseStatus.OK, ResponseStatus.ABSTAIN)
    assert svc.cache_stats()["contexts"] <= CTX_CACHE
    assert all(len(c.cache) <= c.cache.maxsize for c in svc._ctx.values())
    # results stay identical after eviction (recomputed, not stale)
    s = rotation(sid="rot0")
    a = svc.recommend_recovery(RecoveryRequest(request_id="x", snapshot=s, seed=0, n_scenarios=2, budget_ms=20000))
    b = CoreService(None, noisy_models(), registry()).recommend_recovery(
        RecoveryRequest(request_id="x", snapshot=s, seed=0, n_scenarios=2, budget_ms=20000))
    assert [[x.key() for x in p.actions] for p in a.plans] == [[x.key() for x in p.actions] for p in b.plans]


# ---------------------------------------------------------------- D: verifier never raises, never accepts malformed
def _req(unit_type="CYCLE"):
    s = rotation()
    return CutAllocationRequest(request_id="c", snapshot=s, station="AAA", window_start_utc=s.as_of_utc,
                                window_end_utc=s.legs[-1].std_utc, cut_target=1, unit_type=unit_type)


@pytest.mark.parametrize("unit_ids,unit_legs,objective,eligible", [
    (["C:x"], {"C:x": []}, 1.0, {"C:x"}),                 # empty legs for a unit (the reproduced IndexError)
    (["L:x"], {"L:x": []}, 1.0, {"L:x"}),
    (["C:x"], {}, 1.0, {"C:x"}),                          # empty mapping
    (["C:x"], {"C:x": [None]}, 1.0, {"C:x"}),             # non-string leg id
    (["C:x"], [("C:x", ["B"])], 1.0, {"C:x"}),            # not a mapping
    (["C:x"], {"C:x": ["B", "C"]}, math.nan, {"C:x"}),    # non-finite claimed objective
    (["C:x"], {"C:x": ["B", "C"]}, "12", {"C:x"}),        # string objective
    ([None], {"C:x": ["B", "C"]}, 1.0, {"C:x"}),          # malformed unit id
    (["C:x"], {"C:x": ["B", "C"]}, 1.0, None),            # eligible set missing
    (["C:x", "C:x"], {"C:x": ["B", "C"]}, 1.0, {"C:x"}),  # contradictory: duplicate unit
    (["C:x"], {"C:x": ["ZZZ"]}, 1.0, {"C:x"}),            # unknown leg
    ([], {}, 0.0, set()),                                  # nothing selected for a non-zero target
])
def test_verifier_structured_failure_on_adversarial_input(unit_ids, unit_legs, objective, eligible):
    for ut in ("CYCLE", "LEG"):
        rep = verify_allocation(_req(ut), unit_ids, unit_legs, objective, None, None, eligible)
        assert rep.passed is False
        assert any(not c.passed for c in rep.checks)


# ---------------------------------------------------------------- E: manifest / metadata validation fails closed
GOOD_CUR = {"m1": "v1", "calibration": {"m1": "m1__cal"}, "phys": {"m": 40, "a": 1.0, "c": -5.0},
            "set_version": "fixture-set"}


def _bundle(tmp_path, meta=None):
    d = tmp_path / "models" / "serving"
    (d / "m1" / "v1").mkdir(parents=True)
    (d / "calibration").mkdir()
    (d / "CURRENT.json").write_text(json.dumps(GOOD_CUR), encoding="utf-8")
    (d / "m1" / "v1" / "model.txt").write_text("not a lightgbm model", encoding="utf-8")
    (d / "m1" / "v1" / "meta.json").write_text(json.dumps(meta if meta is not None else {}), encoding="utf-8")
    (d / "calibration" / "m1__cal.json").write_text("{}", encoding="utf-8")
    return d


@pytest.mark.parametrize("cur,man", [
    (["x"], {"files": {}}),
    ("text", "text"),
    ({"set_version": "v", "calibration": ["a"]}, None),
    ({"set_version": 3}, None),
    ({"set_version": "v", "m1": 7}, None),
    ({"set_version": "v", "m1": "../../etc"}, None),
    ({"set_version": "v", "phys": {"m": "40"}}, None),
    (None, ["CURRENT.json"]),
    (None, {"set_version": "fixture-set", "algorithm": "sha256", "files": {"CURRENT.json": 5}}),
    (None, {"set_version": "fixture-set", "algorithm": "sha256", "files": {"CURRENT.json": "abc"}}),
    (None, {"set_version": "fixture-set", "algorithm": "md5", "files": {}}),
])
def test_malformed_current_or_manifest_fails_closed(tmp_path, cur, man):
    d = _bundle(tmp_path)
    write_manifest(d)
    if cur is not None:
        (d / "CURRENT.json").write_text(json.dumps(cur), encoding="utf-8")
    if man is not None:
        (d / MANIFEST).write_text(json.dumps(man), encoding="utf-8")
    rep = verify_bundle(d)
    assert not rep.ok and rep.errors and rep.summary()
    m = ServingModels.load(ModelRegistry(root=tmp_path))  # never raises
    assert "serving_bundle" in m.unavailable and m.d3 is None and m.phys is None


def test_invalid_json_files_fail_closed(tmp_path):
    d = _bundle(tmp_path)
    write_manifest(d)
    (d / MANIFEST).write_text("{not json", encoding="utf-8")
    assert not verify_bundle(d).ok
    (d / "CURRENT.json").write_text("{not json", encoding="utf-8")
    assert not verify_bundle(d).ok
    assert ModelRegistry(root=tmp_path).current() == {}


_META = {"model_id": "m1", "version": "v1", "task": "t", "objective": "o", "features_num": [], "features_cat": [],
         "categories": {}, "train_window": "w", "feature_schema_hash": "h", "lightgbm_version": "4.6.0",
         "fingerprint": "x"}


@pytest.mark.parametrize("meta", [
    [],                                         # not an object
    {"model_id": "m1"},                         # required fields missing
    {**_META, "model_id": "other"},             # inconsistent with CURRENT
    {**_META, "features_num": "a,b"},           # wrong type
    _META,                                      # well-formed but fingerprint does not match the model file
])
def test_inconsistent_model_metadata_is_unavailable_with_reason(tmp_path, meta):
    d = _bundle(tmp_path, meta=meta)
    write_manifest(d)  # digests pinned over the bad metadata: integrity passes, validation must still refuse
    assert verify_bundle(d).ok
    model, err = ModelRegistry(root=tmp_path).try_load("m1")
    assert model is None and err


def test_one_bad_artifact_does_not_crash_or_advertise(tmp_path, monkeypatch):
    d = _bundle(tmp_path)
    write_manifest(d)
    (d / "m1" / "v1" / "model.txt").write_text("tampered", encoding="utf-8")
    monkeypatch.setenv("AERONEXUS_CONFIDENTIAL_ROOT", str(tmp_path))
    svc = CoreService.from_env()
    assert caps(svc)["delay_forecast"] != CapabilityStatus.AVAILABLE
    assert any("serving bundle" in n or "MODEL_UNAVAILABLE" in n for n in svc.notes)


# ---------------------------------------------------------------- F: no machine-specific paths
MACHINE = re.compile(r"(?i)([a-z]:\\\\users\\\\|[a-z]:/users/|/home/[a-z]|\\\\downloads\\\\|/downloads/|google ?drive|"  # publication-scan: ignore
                     r"onedrive_\d|python3?\.exe)")  # publication-scan: ignore


def test_no_machine_specific_paths_in_active_code():
    hits = []
    for r in ("packages/core", "packages/data", "apps/api", "pipelines", "scripts", "research"):
        for p in (REPO / r).rglob("*.py"):
            if MACHINE.search(p.read_text(encoding="utf-8", errors="replace")):
                hits.append(str(p.relative_to(REPO)))
    assert not hits, hits


def test_default_root_is_home_relative(monkeypatch, tmp_path):
    from aeronexus_core.paths import confidential_root

    monkeypatch.delenv("AERONEXUS_CONFIDENTIAL_ROOT", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert confidential_root() == (tmp_path / "AeroNexus-Confidential").resolve()
    monkeypatch.setenv("AERONEXUS_CONFIDENTIAL_ROOT", str(tmp_path / "elsewhere"))
    assert confidential_root().name == "elsewhere"


def test_core_and_data_share_one_resolver(monkeypatch, tmp_path):
    from aeronexus_core.forecast.registry import confidential_root as core_root
    from aeronexus_data.store import confidential_root as data_root

    monkeypatch.setenv("AERONEXUS_CONFIDENTIAL_ROOT", str(tmp_path / "root"))
    assert core_root() == data_root() == (tmp_path / "root").resolve()
