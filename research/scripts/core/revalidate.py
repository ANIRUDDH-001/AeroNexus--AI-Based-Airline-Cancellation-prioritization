"""E-CORE-04: post-reboot revalidation of the serving set (CONFIDENTIAL, local, read-only on artifacts).

Checks: registry load (fingerprint, meta, feature-schema hash) | research->serving parity D3c hybrid & lgb_l1 & D1 on
fold F4 | H1 classifier metrics vs build summary | calibration tables (load, monotone quantile rows, depth-0 F4
coverage) | interrupted jobs / partial files.  Writes experiments/CORE_04_revalidate/summary.json.
Run: python research/core/watchdog.py --job-id E-CORE-04 --mem-mb 2500 ... -- python research/core/revalidate.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = __import__("pathlib").Path(__import__("os").environ.get("AERONEXUS_CONFIDENTIAL_ROOT") or __import__("pathlib").Path.home() / "AeroNexus-Confidential")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "packages" / "core"))
from aeronexus_core.forecast.features import FEATURE_SETS  # noqa: E402
from aeronexus_core.forecast.registry import ModelRegistry  # noqa: E402

UNITS = ROOT / "runs/J-W2-ml/units"
OUT = ROOT / "experiments/CORE_04_revalidate"
OUT.mkdir(parents=True, exist_ok=True)
F4 = (pd.Timestamp("2026-01-01"), pd.Timestamp("2026-04-01"))
CAT_ALL = ["dep", "arr", "ac_type_assigned", "prev_origin"]


def main():
    import lightgbm as lgb
    res = {"python": sys.version.split()[0], "lightgbm": lgb.__version__, "checks": {}}
    ck = res["checks"]
    reg = ModelRegistry()
    cur = reg.current()
    models = {}
    for mid in ("d3c_hybrid", "d3c_lgb_l1", "d1_lgb_l1", "c15_h1"):
        m, err = reg.try_load(mid)
        ck[f"load_{mid}"] = {"ok": m is not None, "error": err, "fingerprint": m.fingerprint if m else None,
                             "trained_lightgbm": m.meta.get("lightgbm_version") if m else None}
        models[mid] = m
    num = sorted({c for v in FEATURE_SETS.values() for c in v[0]})
    cols = list(dict.fromkeys(["record_id", "date", "ts_bad", "has_prev", "dep_delay_min"] + num + CAT_ALL))
    D = pd.read_parquet(ROOT / "data/features/delay_v1.parquet", columns=cols,
                        filters=[("date", ">=", F4[0]), ("date", "<", F4[1])])
    D = D[~D.ts_bad].copy()
    for c in CAT_ALL:
        D[c] = pd.Categorical(D[c].astype("object"))
    ph = cur["phys"]

    def phys(T):
        return ph["a"] * np.maximum(0.0, T.inc_arr_delay.to_numpy(float) - (T.sched_turn.to_numpy(float) - ph["m"])) + ph["c"]

    u = pd.read_parquet(UNITS / "F4_D3c.parquet", columns=["record_id", "hybrid", "lgb_l1", "phys_fit"]).set_index("record_id")
    T = D[D.record_id.isin(u.index)]
    nm, ct = FEATURE_SETS["d3c_hybrid"]
    X = T[nm + ct]
    ref = u.reindex(T.record_id)
    if models["d3c_hybrid"]:
        p_phys = phys(T)
        hyb = p_phys + models["d3c_hybrid"].predict(X)
        ck["parity_d3c_hybrid_F4"] = {"n": len(T), "maxabs_vs_research": float(np.nanmax(np.abs(hyb - ref.hybrid.to_numpy()))),
                                      "maxabs_phys_vs_research_phys_fit": float(np.nanmax(np.abs(p_phys - ref.phys_fit.to_numpy())))}
    if models["d3c_lgb_l1"]:
        p = models["d3c_lgb_l1"].predict(X)
        ck["parity_d3c_lgb_l1_F4"] = {"n": len(T), "maxabs_vs_research": float(np.nanmax(np.abs(p - ref.lgb_l1.to_numpy())))}
    if models["d1_lgb_l1"]:
        nm1, ct1 = FEATURE_SETS["d1_lgb_l1"]
        r1 = pd.read_parquet(UNITS / "F4_D1.parquet", columns=["record_id", "lgb_l1"]).set_index("record_id").lgb_l1
        p1 = models["d1_lgb_l1"].predict(D[nm1 + ct1])
        rr = r1.reindex(D.record_id).to_numpy()
        ck["parity_d1_F4"] = {"n": len(D), "n_ref": int(np.isfinite(rr).sum()),
                              "maxabs_vs_research": float(np.nanmax(np.abs(p1 - rr))),
                              "MAE": float(np.mean(np.abs(p1 - D.dep_delay_min.to_numpy(float))))}
    summ = json.loads((ROOT / "experiments/CORE_01_serving/summary.json").read_text())
    if models["c15_h1"]:
        nmc, ctc = FEATURE_SETS["c15_h1"]
        P = D[D.has_prev & D.sched_turn.ge(0) & D.inc_arr_delay.notna()]
        iso = models["c15_h1"].meta["isotonic"]
        pc = np.interp(models["c15_h1"].predict(P[nmc + ctc]), iso["x"], iso["y"])
        y = (P.dep_delay_min.to_numpy() > 15).astype(int)
        ref_c = summ["calibration_validation_F4"]["p15_c15_h1_classifier_testpop"]
        ck["c15_h1_F4"] = {"n": len(P), "brier": float(np.mean((pc - y) ** 2)), "build_summary": ref_c,
                           "note": "population excludes prev_bad legs in the build; small n/brier differences expected",
                           "isotonic_monotone": bool(np.all(np.diff(iso["y"]) >= -1e-12))}
    cal = {}
    for mid, tid in cur["calibration"].items():
        t = reg.calibration(tid, mid)
        if t is None:
            cal[mid] = {"ok": False}
            continue
        rows = [np.asarray(v["q"]) for v in list(t.groups.values()) + list(t.depth_pool.values()) + [t.global_pool]]
        cal[mid] = {"ok": True, "digest": t.digest(), "n_groups": len(t.groups),
                    "all_rows_monotone": bool(all(np.all(np.diff(r) >= -1e-9) for r in rows)),
                    "has_validation_meta": "validation_F4" in t.meta}
    ck["calibration_tables"] = cal
    tab = reg.calibration(cur["calibration"]["d3c_hybrid"], "d3c_hybrid")
    if tab is not None:
        lo, hi, _ = tab.interval(ref.hybrid.to_numpy(), np.zeros(len(T), int), 0.8)
        yy = T.dep_delay_min.to_numpy(float)
        ok = np.isfinite(yy) & np.isfinite(lo)
        ins = (yy >= lo) & (yy <= hi)
        vref = summ["calibration_validation_F4"]["mondrian_depth_x_pred_L0.8"]
        ck["coverage_depth0_F4_L0.8"] = {"coverage": float(ins[ok].mean()), "coverage_y_ge60": float(ins[ok & (yy >= 60)].mean()),
                                         "summary": {k: vref.get(k) for k in vref if "depth0" in k or k in ("coverage", "coverage_y_ge60")}}
    stale = []
    for hb in (ROOT / "runs").glob("*.hb"):
        try:
            d = json.loads(hb.read_text(encoding="utf-8"))
        except Exception:
            stale.append({"hb": hb.name, "problem": "unreadable"})
            continue
        done = d.get("finished") or str(d.get("status", "")).lower() in ("completed", "failed", "done", "exited", "finished")
        if not done:
            stale.append({"hb": hb.name, "status": d.get("status"), "stage": d.get("stage"), "pid": d.get("pid")})
    partial = [str(p.relative_to(ROOT)) for sub in ("models", "experiments", "data") for p in (ROOT / sub).rglob("*")
               if p.is_file() and (p.suffix in (".tmp", ".part") or p.name.endswith(".partial"))]
    ck["interrupted"] = {"unfinished_heartbeats": stale, "partial_files": partial}
    (OUT / "summary.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    print(json.dumps(res, indent=1, default=str)[:7000])


if __name__ == "__main__":
    t0 = time.time()
    main()
    print("wall_s", round(time.time() - t0, 1))
