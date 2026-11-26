"""E-CORE-09 (pre-registered E-057): reliability of the served severe-delay probability P(dep delay > 60 min)
across risk groups and operating conditions.

Estimator = the serving scheme (V0 Mondrian residual table, depth x pred-bin) prob_exceed(60) on the D3c hybrid chain,
reproduced with eval_tail_calibration.Grouped on the cached E-CORE-03 residual frame.
Primary: fit F1-F2 -> evaluate F3. Secondary: fit F1-F3 -> evaluate F4 (inspected, not pristine).
Classification per group (fixed before running): tau = max(0.01, 0.25 * mean predicted);
INSUFFICIENT n_pos < 30; RELIABLE day-block 95% CI of (observed - predicted) inside [-tau, tau];
MISCALIBRATED CI excludes 0 and |point| > tau; INCONCLUSIVE otherwise.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import eval_tail_calibration as T  # noqa: E402

ledger, runtime = T.ledger, T.runtime
OUT = T.ROOT / "experiments/CORE_09_p60"
OUT.mkdir(parents=True, exist_ok=True)
THR = 60.0
B = 500
SEED = 20261126 + 9


def classify(n_pos, point, lo, hi, pred_mean):
    tau = max(0.01, 0.25 * pred_mean)
    if n_pos < 30:
        return "INSUFFICIENT", tau
    if lo >= -tau and hi <= tau:
        return "RELIABLE", tau
    if (lo > 0 or hi < 0) and abs(point) > tau:
        return "MISCALIBRATED", tau
    return "INCONCLUSIVE", tau


def group_table(p, yb, days, keys: dict[str, np.ndarray], rng):
    ud, inv = np.unique(days, return_inverse=True)
    rows = []
    for dim, k in keys.items():
        for g in pd.unique(k):
            m = k == g
            n = int(m.sum())
            if n == 0:
                continue
            sp = np.bincount(inv[m], p[m], minlength=len(ud))
            sy = np.bincount(inv[m], yb[m], minlength=len(ud))
            sn = np.bincount(inv[m], minlength=len(ud)).astype(float)
            pm, obs = float(p[m].mean()), float(yb[m].mean())
            d = []
            for _ in range(B):
                i = rng.integers(0, len(ud), len(ud))
                c = sn[i].sum()
                if c > 0:
                    d.append((sy[i].sum() - sp[i].sum()) / c)
            lo, hi = (float(np.quantile(d, 0.025)), float(np.quantile(d, 0.975))) if d else (np.nan, np.nan)
            cls, tau = classify(int(yb[m].sum()), obs - pm, lo, hi, pm)
            rows.append({"dim": dim, "group": str(g), "n": n, "n_pos": int(yb[m].sum()), "mean_pred": pm, "observed": obs,
                         "diff": obs - pm, "ci_lo": lo, "ci_hi": hi, "tau": tau, "ece": T._ece(p[m], yb[m]), "class": cls})
    return pd.DataFrame(rows)


def keys_for(fr, fit, origin):
    q = np.nanquantile(fit.h_fl_p15.to_numpy(float), [0.25, 0.5, 0.75])
    top = origin.reindex(fit.record_id).value_counts().index[:15]
    o = origin.reindex(fr.record_id).to_numpy(object)
    o = np.where(pd.Series(o).isin(top).to_numpy(), o, "OTHER")
    hour = fr.hour_ist.to_numpy(float)
    inc = fr.inc_fed.to_numpy(float)
    hf = fr.h_fl_p15.to_numpy(float)
    return {
        "depth": np.minimum(fr.depth.to_numpy(int), 4).astype(str),
        "pred_bin": T._bin(fr.pred, T.V1_EDGES).astype(str),
        "serving_cell": T.key_v0(fr, None).astype(str),
        "hour_band": np.where(np.isfinite(hour), (np.nan_to_num(hour) // 6).astype(int), -1).astype(str),
        "month": pd.to_datetime(fr.date).dt.month.to_numpy().astype(str),
        "is_int": fr.is_int.to_numpy().astype(int).astype(str),
        "hist_risk_quartile": np.where(np.isfinite(hf), np.searchsorted(q, np.nan_to_num(hf), side="right"), -1).astype(str),
        "inc_fed_band": T._bin(inc, T.INC_EDGES).astype(str),
        "origin": o.astype(str),
        "event_day_retrospective": fr.event_day.to_numpy(bool).astype(str),
    }


def run_split(name, fit, ev, origin, rng):
    tab = T.Grouped("V0", T.key_v0, fit)
    p = tab.prob_exceed(ev, THR)
    yb = (ev.y.to_numpy(float) > THR).astype(float)
    g = group_table(p, yb, ev.date.to_numpy(), keys_for(ev, fit, origin), rng)
    g.insert(0, "split", name)
    overall = {"n": int(len(yb)), "mean_pred": float(p.mean()), "observed": float(yb.mean()), "ece": T._ece(p, yb)}
    return g, overall


def main():
    with runtime.Job("J-CORE-09-p60", "E-CORE-09", 3, "stages", [str(OUT)], 3600, 3000) as job:
        F = pd.read_parquet(T.OUT / "residual_frame.parquet")
        org = pd.read_parquet(T.ROOT / "data/features/delay_v1.parquet", columns=["record_id", "dep"]).set_index("record_id").dep
        org = org[~org.index.duplicated()]
        job.tick(stage=f"frame {len(F)}")
        rng = np.random.default_rng(SEED)
        g3, o3 = run_split("F3_primary", F[F.fold.isin(["F1", "F2"])], F[F.fold == "F3"], org, rng)
        job.tick(stage="F3 done")
        g4, o4 = run_split("F4_secondary", F[F.fold.isin(["F1", "F2", "F3"])], F[F.fold == "F4"], org, rng)
        G = pd.concat([g3, g4], ignore_index=True)
        G.to_csv(OUT / "groups.csv", index=False)
        cells = G[G.dim == "serving_cell"].pivot(index="group", columns="split", values="class")
        invalid_cells = sorted(c for c, r in cells.iterrows() if "MISCALIBRATED" in set(r.dropna()))
        cond = G[(G.dim != "serving_cell") & (G["class"] == "MISCALIBRATED")]
        summ = {"overall": {"F3_primary": o3, "F4_secondary": o4},
                "class_counts": G.groupby(["split", "class"]).size().unstack(fill_value=0).to_dict(orient="index"),
                "serving_cells_invalid": invalid_cells,
                "serving_cells": cells.fillna("ABSENT").to_dict(orient="index"),
                "miscalibrated_condition_groups": cond[["split", "dim", "group", "n_pos", "mean_pred", "observed",
                                                         "ci_lo", "ci_hi"]].to_dict(orient="records")}
        runtime.atomic_write(OUT / "summary.json", json.dumps(summ, indent=1, default=str))
        ledger.append("experiments", {
            "title": "E-CORE-09 severe-delay probability P(dep delay > 60) reliability by risk group and operating condition",
            "status": "completed", "category": "experimentally_validated", "preregistered": True, "registration": "E-057",
            "executed_at": runtime._now(), "code_version": ledger.code_version(),
            "results": {"overall": summ["overall"], "class_counts": summ["class_counts"],
                        "serving_cells_invalid": invalid_cells,
                        "n_miscalibrated_condition_groups": int(len(cond))},
            "results_path": "experiments/CORE_09_p60/summary.json + groups.csv",
            "reproduce": "python research/core/eval_p60_reliability.py",
            "caveats": "F4 inspected (not pristine); event_day is a retrospective label; residual frame from E-CORE-03"})
        job.tick(stage="written")
        print(json.dumps({k: summ[k] for k in ("overall", "class_counts", "serving_cells_invalid")}, indent=1, default=str))
        print(cond[["split", "dim", "group", "n_pos", "mean_pred", "observed", "ci_lo", "ci_hi"]].to_string())


if __name__ == "__main__":
    main()
