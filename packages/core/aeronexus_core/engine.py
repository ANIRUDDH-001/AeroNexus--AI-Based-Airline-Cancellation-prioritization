"""Serving engine: the loaded model set and the per-snapshot context shared by forecast, simulate and recovery.

ServingModels loads the CURRENT serving set once (fingerprint-checked by the registry). A missing artifact is recorded
in `unavailable` (MODEL_UNAVAILABLE) and the documented fallback chain is used; nothing crashes on a missing model:
    D3c hybrid residual missing  -> physical rule only (phys calibration table for intervals / noise)
    physical parameters missing  -> H0 for every leg
    D1 missing                   -> trailing history means (flight -> station-hour -> global median)
SnapshotContext = history statistics + NetworkState + Prepared arrays + the deterministic (no-noise) simulation of the
snapshot as given. It is immutable after construction and safe to share across read-only callers.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from aeronexus_core.contracts.types import NetworkSnapshot
from aeronexus_core.forecast.calibration import ResidualTable
from aeronexus_core.forecast.features import (
    FEATURE_SCHEMA_VERSION,
    HistoryStats,
    build_history_stats,
    feature_schema_hash,
)
from aeronexus_core.forecast.registry import LoadedModel, ModelRegistry
from aeronexus_core.network.propagate import ChainResult, Overlay, PhysParams, Prepared, simulate_overlay
from aeronexus_core.network.state import NetworkState, state_from_snapshot

HistoryProvider = Callable[[date], pd.DataFrame | None]


@dataclass
class ServingModels:
    d3: LoadedModel | None = None
    d1: LoadedModel | None = None
    c15: LoadedModel | None = None
    phys: PhysParams | None = None
    cal_d3: ResidualTable | None = None
    cal_d1: ResidualTable | None = None
    cal_phys: ResidualTable | None = None
    set_version: str | None = None
    unavailable: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, reg: ModelRegistry) -> ServingModels:
        m = cls()
        cur = reg.current()
        m.set_version = cur.get("set_version")
        rep = reg.bundle_report()
        if not rep.ok:  # ST-04 fail closed: no model, calibration table or physical parameter from an unverified set
            m.unavailable["serving_bundle"] = rep.summary()
            for k in ("d3c_hybrid", "d1_lgb_l1", "c15_h1", "phys",
                      "calibration:d3c_hybrid", "calibration:d1_lgb_l1", "calibration:phys"):
                m.unavailable[k] = "serving bundle integrity not verified"
            return m
        for mid, attr in (("d3c_hybrid", "d3"), ("d1_lgb_l1", "d1"), ("c15_h1", "c15")):
            mod, err = reg.try_load(mid)
            setattr(m, attr, mod)
            if mod is None:
                m.unavailable[mid] = err or "unavailable"
        ph = cur.get("phys")
        if ph and all(k in ph for k in ("m", "a", "c")):
            m.phys = PhysParams(float(ph["m"]), float(ph["a"]), float(ph["c"]))
        else:
            m.unavailable["phys"] = "physical-rule parameters missing from CURRENT.json"
        cal = cur.get("calibration", {})
        for mid, attr in (("d3c_hybrid", "cal_d3"), ("d1_lgb_l1", "cal_d1"), ("phys", "cal_phys")):
            try:
                t = reg.calibration(cal.get(mid), mid) if cal.get(mid) else None
            except (OSError, ValueError) as e:  # corrupt table -> unavailable, never a crash
                t = None
                m.unavailable[f"calibration:{mid}"] = str(e)
            setattr(m, attr, t)
            if t is None:
                m.unavailable.setdefault(f"calibration:{mid}", "calibration table missing")
        return m

    @property
    def hybrid(self) -> bool:
        return self.d3 is not None and self.phys is not None

    @property
    def chain_table(self) -> ResidualTable | None:
        """Residual table matching the tail-chain predictor actually in use."""
        return self.cal_d3 if self.hybrid else (self.cal_phys if self.phys is not None else None)

    @property
    def chain_model_id(self) -> str:
        return "d3c_hybrid" if self.hybrid else "phys_rule"

    def model_versions(self) -> dict[str, str]:
        out = {mm.model_id: f"{mm.version}:{mm.fingerprint}" for mm in (self.d3, self.d1, self.c15) if mm is not None}
        if self.phys is not None:
            out["phys_rule"] = f"m={self.phys.m:g},a={self.phys.a:g},c={self.phys.c:g}"
        return out

    def feature_schemas(self) -> dict[str, str]:
        return {mm.model_id: f"{FEATURE_SCHEMA_VERSION}:{feature_schema_hash(mm.model_id)}"
                for mm in (self.d3, self.d1, self.c15) if mm is not None}

    def calibration_version(self) -> str | None:
        ts = [t for t in (self.cal_d3, self.cal_d1, self.cal_phys) if t is not None]
        return ",".join(f"{t.model_id}:{t.version}" for t in ts) if ts else None


@dataclass
class SnapshotContext:
    snapshot: NetworkSnapshot
    hist: HistoryStats | None
    st: NetworkState
    prep: Prepared
    models: ServingModels
    det: dict[str, ChainResult]  # deterministic simulation of the snapshot as given (no actions, no noise)
    notes: list[str] = field(default_factory=list)
    cache: dict = field(default_factory=dict)  # derived, write-once results (e.g. do-nothing scenario simulations)

    @property
    def mode(self) -> str:
        return "hybrid" if self.models.hybrid else "phys"

    def provenance_kw(self) -> dict[str, Any]:
        return {"data_version": self.snapshot.data_version, "snapshot_id": self.snapshot.snapshot_id,
                "snapshot_hash": self.st.snapshot_hash, "model_versions": self.models.model_versions(),
                "feature_schema_versions": self.models.feature_schemas(),
                "calibration_version": self.models.calibration_version()}


def build_context(s: NetworkSnapshot, models: ServingModels, history: HistoryProvider | None, threads: int = 4,
                  hist_cache: dict | None = None) -> SnapshotContext:
    notes = []
    hist = None
    if hist_cache is not None and s.ops_date in hist_cache:
        hist = hist_cache[s.ops_date]
    elif history is not None:
        H = history(s.ops_date)
        if H is not None and len(H):
            hist = build_history_stats(H, s.ops_date)
        if hist_cache is not None:
            hist_cache[s.ops_date] = hist
    if hist is None:
        notes.append("NO_HISTORY: trailing 28-day statistics unavailable -> H0 features missing, confidence LOW")
    st = state_from_snapshot(s, hist)
    prep = Prepared.build(st, models.phys, models.d3 if models.hybrid else None, models.d1, noise=models.chain_table,
                          noise_h0=models.cal_d1, threads=threads,
                          global_median=hist.global_median_dep_delay if hist is not None else 0.0)
    det = simulate_overlay(prep, Overlay(), mode="hybrid" if models.hybrid else "phys")
    if s.attributes.get("retrospective_tail"):
        notes.append("RETROSPECTIVE_TAILS: as-operated tails supplied for future legs (replay only, not decision-time)")
    return SnapshotContext(s, hist, st, prep, models, det, notes)


def leg_positions(det: dict[str, ChainResult]) -> dict[int, tuple[str, int]]:
    """leg row index -> (tail, position in its effective chain)."""
    return {int(i): (t, p) for t, r in det.items() for p, i in enumerate(r.legs)}


def nan_to_none(x) -> float | None:
    if x is None:
        return None
    x = float(x)
    return None if np.isnan(x) else x
