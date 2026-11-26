"""E-CORE-05: research -> serving FEATURE + PREDICTION parity of the snapshot-based kernel path (CONFIDENTIAL).

For F4 days: snapshot_for_day(as_of = end of day + 6 h, all observed, retrospective tails) -> history stats ->
NetworkState -> Prepared (static D3c design matrix + D1 H0) ; dynamic H1 columns filled from the OBSERVED incoming
leg exactly as research did; compare every model feature and the D3c-hybrid / D1 predictions with
data/features/delay_v1.parquet + runs/J-W2-ml/units/F4_*.parquet by record_id.
Writes experiments/CORE_05_parity/summary.json.  Run under research/core/watchdog.py.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = __import__("pathlib").Path(__import__("os").environ.get("AERONEXUS_CONFIDENTIAL_ROOT") or __import__("pathlib").Path.home() / "AeroNexus-Confidential")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "packages" / "core"))
from aeronexus_core.adapters.canonical import history_for_day, snapshot_for_day  # noqa: E402
from aeronexus_core.forecast.features import FEATURE_SETS, build_history_stats, model_frame  # noqa: E402
from aeronexus_core.forecast.registry import ModelRegistry  # noqa: E402
from aeronexus_core.network.propagate import PhysParams, Prepared  # noqa: E402
from aeronexus_core.network.state import e0_utc, state_from_snapshot  # noqa: E402

OUT = ROOT / "experiments/CORE_05_parity"
OUT.mkdir(parents=True, exist_ok=True)
DAYS = [date(2026, 1, 7), date(2026, 1, 21), date(2026, 2, 11), date(2026, 3, 4), date(2026, 3, 25)]


def main():
    reg = ModelRegistry()
    cur = reg.current()
    d3 = reg.load("d3c_hybrid")
    d1 = reg.load("d1_lgb_l1")
    ph = PhysParams(**{k: cur["phys"][k] for k in ("m", "a", "c")})
    num3, cat3 = FEATURE_SETS["d3c_hybrid"]
    num1, _ = FEATURE_SETS["d1_lgb_l1"]
    cols = list(dict.fromkeys(["record_id", "date", "ts_bad", "has_prev", "prev_record_id", "dep_delay_min"] + num3 + num1
                              + ["dep", "arr", "ac_type_assigned", "prev_origin"]))
    R = pd.read_parquet(ROOT / "data/features/delay_v1.parquet", columns=cols,
                        filters=[("date", "in", [pd.Timestamp(d) for d in DAYS])]).set_index("record_id")
    U3 = pd.read_parquet(ROOT / "runs/J-W2-ml/units/F4_D3c.parquet", columns=["record_id", "hybrid"]).set_index("record_id").hybrid
    U1 = pd.read_parquet(ROOT / "runs/J-W2-ml/units/F4_D1.parquet", columns=["record_id", "lgb_l1"]).set_index("record_id").lgb_l1
    out = {"days": [d.isoformat() for d in DAYS], "per_day": {}}
    feat_mis = {}
    agg = {"d1_maxabs": 0.0, "d1_n": 0, "d3_n": 0, "d3_maxabs": 0.0, "d3_exact_frac": [], "d1_exact_frac": []}
    for d in DAYS:
        t0 = time.time()
        s = snapshot_for_day(d, e0_utc(d) + timedelta(hours=30), cancel_reveal="all", retrospective_tail=True)
        hist = build_history_stats(history_for_day(d), d)
        st = state_from_snapshot(s, hist)
        prep = Prepared.build(st, ph, d3, d1)
        L = st.L
        day = L[~L.is_context & ~L.cancelled_snapshot].copy()
        ids = day.leg_id.to_numpy()
        inR = np.array([i in R.index for i in ids])
        day, ids = day[inR], ids[inR]
        Rd = R.loc[ids]
        # ---- H0 features + D1 prediction
        for c in num1:
            a, b = day[c].to_numpy(float), Rd[c].to_numpy(float)
            bad = ~((np.isnan(a) & np.isnan(b)) | (np.abs(a - b) <= 1e-6))
            feat_mis.setdefault(c, [0, 0])
            feat_mis[c][0] += int(bad.sum())
            feat_mis[c][1] += len(a)
        idx = day.index.to_numpy()
        p1 = prep.base_h0[idx]
        r1 = U1.reindex(ids).to_numpy()
        ok1 = np.isfinite(r1)
        diff1 = np.abs(p1[ok1] - r1[ok1])
        agg["d1_n"] += int(ok1.sum())
        agg["d1_maxabs"] = max(agg["d1_maxabs"], float(diff1.max()) if len(diff1) else 0.0)
        agg["d1_exact_frac"].append(float((diff1 <= 1e-6).mean()) if len(diff1) else None)
        # ---- H1: legs with a linked observed incoming leg (research has_prev)
        prev = L.prev.to_numpy()
        lk = day.linked.to_numpy() & (prev[idx] >= 0)
        i3 = idx[lk]
        j3 = prev[i3]
        X = prep.X[i3].copy()
        inc_arr = L.obs_arr_delay.to_numpy(float)[j3]
        inc_dep = L.obs_dep_delay.to_numpy(float)[j3]
        turn = L.std_m.to_numpy(float)[i3] - L.sta_m.to_numpy(float)[j3]
        seq = L.leg_seq_static.to_numpy(float)[i3]
        X[:, prep.dyn_cols["inc_arr_delay"]] = inc_arr
        X[:, prep.dyn_cols["inc_dep_delay"]] = inc_dep
        X[:, prep.dyn_cols["sched_turn"]] = turn
        X[:, prep.dyn_cols["leg_seq"]] = seq
        R3 = R.loc[ids[lk]]
        for c, v in (("inc_arr_delay", inc_arr), ("inc_dep_delay", inc_dep), ("sched_turn", turn), ("leg_seq", seq)):
            b = R3[c].to_numpy(float)
            bad = ~((np.isnan(v) & np.isnan(b)) | (np.abs(v - b) <= 1e-6))
            feat_mis.setdefault(c, [0, 0])
            feat_mis[c][0] += int(bad.sum())
            feat_mis[c][1] += len(v)
        pred3 = ph.inherited(inc_arr, turn) + ph.c + d3.booster.predict(X, num_threads=4)
        # pandas-path prediction from the research row (categoricals by name) as a second reference
        r3 = U3.reindex(ids[lk]).to_numpy()
        ok3 = np.isfinite(r3)
        diff3 = np.abs(pred3[ok3] - r3[ok3])
        agg["d3_n"] += int(ok3.sum())
        agg["d3_maxabs"] = max(agg["d3_maxabs"], float(diff3.max()) if len(diff3) else 0.0)
        agg["d3_exact_frac"].append(float((diff3 <= 1e-6).mean()) if len(diff3) else None)
        out["per_day"][d.isoformat()] = {"legs": len(day), "h1_legs": int(lk.sum()), "h1_with_research_pred": int(ok3.sum()),
                                        "research_rows_day": int((R.date == pd.Timestamp(d)).sum()),
                                        "d3_p99_absdiff": float(np.quantile(diff3, 0.99)) if len(diff3) else None,
                                        "d1_p99_absdiff": float(np.quantile(diff1, 0.99)) if len(diff1) else None,
                                        "wall_s": round(time.time() - t0, 1)}
        print(d, out["per_day"][d.isoformat()], flush=True)
    out["feature_mismatch"] = {c: {"n_mismatch": v[0], "n": v[1], "frac": v[0] / max(v[1], 1)} for c, v in feat_mis.items()}
    out["prediction"] = agg
    (OUT / "summary.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    print(json.dumps(out, indent=1, default=str)[:6000])


if __name__ == "__main__":
    main()
