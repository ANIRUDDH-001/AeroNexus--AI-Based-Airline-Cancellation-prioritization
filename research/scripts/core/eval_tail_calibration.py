"""E-CORE-03: severe-delay (tail) calibration of the D3c forecast intervals (CONFIDENTIAL, local; pre-registered).

Problem: cal-v1-f1f3 (Mondrian depth x pred-bin) gives 80% interval coverage ~0.82 overall on F4 but only 0.55 for
legs whose REALISED delay is >= 60 min and 0.49 for >= 180 (outcome-conditional slices; no prediction-time grouping can
guarantee them, they are reported as the headline the user asked about, with the definition unchanged).

Splits (fixed before running):  calibrate F1-F2 (Apr-Sep 2025)  |  select on F3 (Oct-Dec 2025)  |  refit F1-F3, report
once on F4 (Jan-Mar 2026, INSPECTED in Phase II -> not pristine, disclosed).  Residuals of each fold come from that
fold's own model (out-of-sample); depth >= 1 rows from the D4 recursion with the FED (predicted) incoming delay - the
grouping features of a row are exactly those known when its prediction is made (no join of observed incoming delay
onto recursed rows). event_day and station-lag features are evaluation slices only.

Candidates (all lookup tables -> same serving API and scenario sampler, no per-leg model in the 5 s recovery loop):
  V0  depth x pred-bin (current edges)                                     [baseline, refit on F1-F2]
  V1  depth x pred-bin with tail edges (.., 80, 120, 180, inf)
  V2  V1 x incoming-delay band (fed inc_arr_delay: <15, 15-60, 60-120, >=120, unknown)
  V3  V1 x flight history band (h_fl_p15 terciles fitted on the calibration split)
Pre-registered selection on F3 (level 0.8): admissible = marginal coverage in [0.78, 0.84] AND every prediction-time
cell of the V1 grid with n >= 400 has coverage >= 0.72; among admissible pick max coverage_y_ge60; ties within 0.01
-> smaller mean interval score (Winkler, alpha 0.2).  Secondary metrics (reported, not selecting): upper-bound
exceedance at 0.90/0.95/0.99 per group, reliability (ECE) of P(y>60) and P(y>180) from the table, width.
Gate (pre-registered, applied whatever is selected): a serving cell is FLAGGED (Interval.valid=False + limitation)
when on F3 its upper-0.9 exceedance P(y > q90) is > 0.15 (nominal 0.10) with n >= 400; and every interval carries the
F4-measured outcome-conditional coverage as a limitation.  Promotion of a new table to CURRENT.json is NOT done here:
if the selected variant only gains tail coverage by widening intervals, that trade-off goes to the user first.
Run under research/core/watchdog.py with the system Python. Outputs: experiments/CORE_03_tail/.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys

import lightgbm as lgb
import numpy as np
import pandas as pd

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "packages" / "core"))
import ledger, runtime  # noqa: E401,E402
from aeronexus_core.forecast.calibration import GRID  # noqa: E402
from aeronexus_core.forecast.features import FEATURE_SETS  # noqa: E402

ROOT = runtime.ROOT
UNITS = ROOT / "runs/J-W2-ml/units"
OUT = ROOT / "experiments/CORE_03_tail"
OUT.mkdir(parents=True, exist_ok=True)
NT = int(os.environ.get("NT", 4))
SMOKE = os.environ.get("SMOKE") == "1"
SEED = 20261126
FOLDS = {"F1": ("2025-04-01", "2025-07-01"), "F2": ("2025-07-01", "2025-10-01"),
         "F3": ("2025-10-01", "2026-01-01"), "F4": ("2026-01-01", "2026-04-01")}
LEVEL = 0.8
MIN_N = 400
V0_EDGES = [-np.inf, 0.0, 10.0, 20.0, 40.0, 80.0, np.inf]
V1_EDGES = [-np.inf, 0.0, 10.0, 20.0, 40.0, 80.0, 120.0, 180.0, np.inf]
INC_EDGES = [-np.inf, 15.0, 60.0, 120.0, np.inf]
FEATS = ["inc_fed", "sched_turn", "hour_ist", "h_fl_p15", "is_int"]


# ------------------------------------------------------------------------------------------------ residual frame
def load_features():
    num, cat = FEATURE_SETS["d3c_hybrid"]
    cols = ["record_id", "date", "reg", "leg_seq", "has_prev", "prev_record_id", "ts_bad", "dep_delay_min",
            "arr_delay_min", "h_blk_mean"] + num + cat
    D = pd.read_parquet(ROOT / "data/features/delay_v1.parquet", columns=list(dict.fromkeys(cols)),
                        filters=[("date", ">=", pd.Timestamp("2025-04-01"))])
    D["prev_bad"] = D.prev_record_id.isin(set(D.record_id[D.ts_bad]))
    D = D[~D.ts_bad].copy()
    for c in cat:
        D[c] = pd.Categorical(D[c].astype("object"))
    ev = pd.read_csv(ROOT / "reports/eda/event_days_v2.csv", parse_dates=["date"])
    D["event_day"] = D.date.isin(set(ev.date[ev.event_day]))
    return D


def recursion(T, model, ph, max_depth=8):
    """D4 protocol (as build_serving.recursion) but emitting the grouping features AS FED to each prediction."""
    T = T.sort_values(["reg", "date", "leg_seq"])
    link = T.leg_seq.eq(0) | (T.has_prev & ~T.prev_bad & T.sched_turn.ge(0) & T.inc_arr_delay.notna())
    T = T[link.astype(int).groupby([T.reg, T.date]).cumprod().astype(bool)]
    num, cat = FEATURE_SETS["d3c_hybrid"]
    a0 = T[T.leg_seq.eq(0)].set_index(["reg", "date"])
    inc_a, inc_d = a0.arr_delay_min, a0.dep_delay_min
    rows = []
    for k in range(1, max_depth + 1):
        S = T[T.leg_seq.eq(k)].set_index(["reg", "date"])
        S = S[S.index.isin(inc_a.dropna().index)]
        if S.empty:
            break
        X = S.copy()
        X["inc_arr_delay"] = inc_a.reindex(X.index).to_numpy()
        X["inc_dep_delay"] = inc_d.reindex(X.index).to_numpy()
        pp = ph["a"] * np.maximum(0, X.inc_arr_delay.to_numpy() - (X.sched_turn.to_numpy() - ph["m"])) + ph["c"]
        p = pp + model.predict(X[num + cat], num_threads=NT)
        rows.append(pd.DataFrame({"record_id": X.record_id.to_numpy(), "date": X.index.get_level_values("date").to_numpy(), "depth": k, "pred": p,
                                  "y": X.dep_delay_min.to_numpy(), "event_day": X.event_day.to_numpy(),
                                  "inc_fed": X.inc_arr_delay.to_numpy(), "sched_turn": X.sched_turn.to_numpy(),
                                  "hour_ist": X.hour_ist.to_numpy(), "h_fl_p15": X.h_fl_p15.to_numpy(),
                                  "is_int": X.is_int.to_numpy()}))
        inc_a = pd.Series(p + X.h_blk_mean.fillna(0).to_numpy(), index=X.index)
        inc_d = pd.Series(p, index=X.index)
    return pd.concat(rows) if rows else pd.DataFrame()


def residual_frame(job):
    path = OUT / ("residual_frame_smoke.parquet" if SMOKE else "residual_frame.parquet")
    if path.exists():
        return pd.read_parquet(path)
    D = load_features()
    job.beat(stage=f"features loaded {len(D)}")
    out = []
    for fk, (a, z) in FOLDS.items():
        a, z = pd.Timestamp(a), pd.Timestamp(z)
        info = json.loads((UNITS / f"{fk}_D3c_info.json").read_text())
        u = pd.read_parquet(UNITS / f"{fk}_D3c.parquet", columns=["record_id", "date", "dep_delay_min", "hybrid", "event_day"])
        T = D[(D.date >= a) & (D.date < z)]
        if SMOKE:
            T = T[T.date < a + pd.Timedelta(days=7)]
            u = u[u.date < a + pd.Timedelta(days=7)]
        # depth 0: the incoming arrival is OBSERVED at prediction time (H1), so the observed feature row is the fed one
        f0 = T.set_index("record_id")[["inc_arr_delay", "sched_turn", "hour_ist", "h_fl_p15", "is_int"]]
        u0 = u.join(f0, on="record_id", how="inner").rename(columns={"inc_arr_delay": "inc_fed"})
        u0 = u0.assign(depth=0, pred=u0.hybrid, y=u0.dep_delay_min)[["record_id", "date", "depth", "pred", "y", "event_day"] + FEATS]
        m = lgb.Booster(model_file=str(UNITS / f"{fk}_D3c_hybrid.txt"))
        r = recursion(T, m, info["phys"])
        fr = pd.concat([u0, r], ignore_index=True).assign(fold=fk)
        out.append(fr[np.isfinite(fr.y) & np.isfinite(fr.pred)])
        job.beat(stage=f"residual frame {fk}: depth0 {len(u0)} recursed {len(r)}")
    F = pd.concat(out, ignore_index=True)
    runtime.atomic_parquet(F, path)
    return F


# ------------------------------------------------------------------------------------------------ grouped tables
def _bin(x, edges):
    x = np.asarray(x, float)
    b = np.clip(np.searchsorted(edges, x, side="right") - 1, 0, len(edges) - 2)
    return np.where(np.isfinite(x), b, len(edges) - 1)  # last code = unknown


def _conf_q(r):
    r = np.sort(r[np.isfinite(r)])
    n = len(r)
    lv = np.where(GRID >= 0.5, np.minimum(np.ceil((n + 1) * GRID) / n, 1.0), np.floor((n + 1) * GRID) / n)
    return np.quantile(r, np.clip(lv, 0, 1), method="inverted_cdf")


class Grouped:
    """Mondrian residual table on an arbitrary prediction-time key, fallback key -> depth -> global."""

    def __init__(self, name, keyf, fit_frame, extra=None):
        self.name, self.keyf, self.extra = name, keyf, extra or {}
        r = (fit_frame.y - fit_frame.pred).to_numpy(float)
        k, kd = keyf(fit_frame, self.extra), np.minimum(fit_frame.depth.to_numpy(int), 4)
        self.q = {g: _conf_q(r[k == g]) for g in np.unique(k) if (k == g).sum() >= MIN_N}
        self.qd = {d: _conf_q(r[kd == d]) for d in np.unique(kd) if (kd == d).sum() >= MIN_N}
        self.qa = _conf_q(r)

    def table_index(self, fr):
        """(list of quantile rows, per-row index into it) - one lookup row per table, never an (n x GRID) matrix."""
        k, kd = self.keyf(fr, self.extra), np.minimum(fr.depth.to_numpy(int), 4)
        tabs, idx, pos = [], np.empty(len(fr), int), {}
        for g in np.unique(k):
            m = k == g
            if g in self.q:
                key = ("g", g)
                if key not in pos:
                    pos[key] = len(tabs)
                    tabs.append(self.q[g])
                idx[m] = pos[key]
            else:
                for d in np.unique(kd[m]):
                    mm = m & (kd == d)
                    key = ("d", d) if d in self.qd else ("a", 0)
                    if key not in pos:
                        pos[key] = len(tabs)
                        tabs.append(self.qd[d] if key[0] == "d" else self.qa)
                    idx[mm] = pos[key]
        return tabs, idx

    def quant(self, fr, p):
        tabs, idx = self.table_index(fr)
        off = np.array([np.interp(p, GRID, q) for q in tabs])
        return fr.pred.to_numpy(float) + off[idx]

    def prob_exceed(self, fr, thr):
        tabs, idx = self.table_index(fr)
        x = thr - fr.pred.to_numpy(float)
        out = np.empty(len(fr))
        for j, q in enumerate(tabs):
            m = idx == j
            out[m] = 1.0 - np.interp(x[m], q, GRID, left=0.0, right=1.0)
        return np.clip(out, 0, 1)


def key_v0(fr, _):
    return np.minimum(fr.depth.to_numpy(int), 4) * 100 + _bin(fr.pred, V0_EDGES)


def key_v1(fr, _):
    return np.minimum(fr.depth.to_numpy(int), 4) * 100 + _bin(fr.pred, V1_EDGES)


def key_v2(fr, _):
    return key_v1(fr, _) * 10 + _bin(fr.inc_fed, INC_EDGES)


def key_v3(fr, ex):
    return key_v1(fr, ex) * 10 + _bin(fr.h_fl_p15, ex["h_edges"])


# ------------------------------------------------------------------------------------------------ evaluation
def _ece(p, yb, bins=10):
    b = np.clip((p * bins).astype(int), 0, bins - 1)
    return float(sum((b == i).mean() * abs(p[b == i].mean() - yb[b == i].mean()) for i in range(bins) if (b == i).any()))


def evaluate(tab, fr, days=None, boot=0):
    y = fr.y.to_numpy(float)
    lo, hi = tab.quant(fr, (1 - LEVEL) / 2), tab.quant(fr, (1 + LEVEL) / 2)
    ins = (y >= lo) & (y <= hi)
    a = 1 - LEVEL
    wink = (hi - lo) + (2 / a) * np.maximum(lo - y, 0) + (2 / a) * np.maximum(y - hi, 0)
    rep = {"n": int(len(y)), "coverage": float(ins.mean()), "mean_width": float(np.mean(hi - lo)),
           "interval_score": float(wink.mean())}
    for nm, m in {"y_ge60": y >= 60, "y_ge180": y >= 180, "event_day": fr.event_day.to_numpy(bool),
                  "pred_ge40": fr.pred.to_numpy() >= 40, "inc_fed_ge60": fr.inc_fed.to_numpy() >= 60}.items():
        rep[f"coverage_{nm}"] = float(ins[m].mean()) if m.any() else None
        rep[f"n_{nm}"] = int(m.sum())
    for p in (0.9, 0.95, 0.99):
        rep[f"exceed_q{int(p * 100)}"] = float(np.mean(y > tab.quant(fr, p)))
    for thr in (60, 180):
        pe = tab.prob_exceed(fr, thr)
        rep[f"p_gt{thr}_ece"] = _ece(pe, (y > thr).astype(float))
        rep[f"p_gt{thr}_mean_pred_vs_rate"] = [float(pe.mean()), float((y > thr).mean())]
    # worst prediction-time cell on the V1 grid (n >= MIN_N)
    k1, worst = key_v1(fr, None), (1.0, None)
    cells = {}
    for g in np.unique(k1):
        m = k1 == g
        if m.sum() >= MIN_N:
            c = float(ins[m].mean())
            cells[int(g)] = {"n": int(m.sum()), "coverage": c, "exceed_q90": float(np.mean(y[m] > tab.quant(fr[m], 0.9)))}
            worst = min(worst, (c, int(g)))
    rep["min_cell_coverage"], rep["min_cell"] = worst
    rep["cells"] = cells
    if boot and days is not None:
        ud, inv = np.unique(days, return_inverse=True)
        rng = np.random.default_rng(SEED)
        s, c = np.bincount(inv, ins.astype(float)), np.bincount(inv)
        m60 = y >= 60
        s60, c60 = np.bincount(inv, (ins & m60).astype(float), minlength=len(ud)), np.bincount(inv, m60.astype(float), minlength=len(ud))
        bs, b60 = [], []
        for _ in range(boot):
            i = rng.integers(0, len(ud), len(ud))
            bs.append(s[i].sum() / c[i].sum())
            b60.append(s60[i].sum() / max(c60[i].sum(), 1))
        rep["coverage_ci95_dayblock"] = [float(np.quantile(bs, 0.025)), float(np.quantile(bs, 0.975))]
        rep["coverage_y_ge60_ci95_dayblock"] = [float(np.quantile(b60, 0.025)), float(np.quantile(b60, 0.975))]
    return rep, ins


def admissible(rep):
    return 0.78 <= rep["coverage"] <= 0.84 and rep["min_cell_coverage"] >= 0.72


def build(name, fit):
    ex = {}
    if name == "V3":
        h = fit.h_fl_p15.to_numpy(float)
        ex["h_edges"] = [-np.inf, *np.nanquantile(h, [1 / 3, 2 / 3]).tolist(), np.inf]
    keyf = {"V0": key_v0, "V1": key_v1, "V2": key_v2, "V3": key_v3}[name]
    return Grouped(name, keyf, fit, ex)


def paired_boot_y60(ins_a, ins_b, y, days, B=1000):
    ud, inv = np.unique(days, return_inverse=True)
    m = y >= 60
    sa = np.bincount(inv, (ins_a & m).astype(float), minlength=len(ud))
    sb = np.bincount(inv, (ins_b & m).astype(float), minlength=len(ud))
    c = np.bincount(inv, m.astype(float), minlength=len(ud))
    rng = np.random.default_rng(SEED + 1)
    d = []
    for _ in range(B):
        i = rng.integers(0, len(ud), len(ud))
        d.append(sb[i].sum() / c[i].sum() - sa[i].sum() / c[i].sum())
    return [float(np.quantile(d, 0.025)), float(np.mean(d)), float(np.quantile(d, 0.975))]


def main():
    res = {"smoke": SMOKE, "level": LEVEL, "splits": {"calibrate": "F1-F2", "select": "F3", "refit": "F1-F3",
                                                       "report": "F4 (inspected in Phase II; not pristine)"}}
    with runtime.Job("J-CORE-03-tail" + ("-smoke" if SMOKE else ""), "E-CORE-03", 4, "stages", [str(OUT)], 5400, 5000) as job:
        F = residual_frame(job)
        job.tick(stage=f"residual frame {len(F)} rows")
        res["rows_by_fold"] = F.groupby("fold").size().to_dict()
        cal, sel, rep = F[F.fold.isin(["F1", "F2"])], F[F.fold == "F3"], F[F.fold == "F4"]
        # ---- selection on F3
        sel_res = {}
        for v in ("V0", "V1", "V2", "V3"):
            t = build(v, cal)
            r, _ = evaluate(t, sel)
            r.pop("cells")
            sel_res[v] = dict(r, admissible=admissible(r), n_groups=len(t.q))
            job.beat(stage=f"select {v} cov {r['coverage']:.3f} y60 {r['coverage_y_ge60']:.3f}")
        adm = [v for v in sel_res if sel_res[v]["admissible"]]
        if adm:
            best = max(sel_res[v]["coverage_y_ge60"] for v in adm)
            tied = [v for v in adm if sel_res[v]["coverage_y_ge60"] >= best - 0.01]
            chosen = min(tied, key=lambda v: sel_res[v]["interval_score"])
        else:
            chosen = None
        res["selection_F3"] = sel_res
        res["selected"] = chosen
        job.tick(stage=f"selected {chosen}")
        # ---- gate cells measured on F3 with the F1-F2 fit of the selected (or baseline V0) scheme
        gsch = chosen or "V0"
        tg = build(gsch, cal)
        rg, _ = evaluate(tg, sel)
        res["gate"] = {"scheme": gsch, "rule": "flag V1-grid cell when F3 exceedance of q90 > 0.15 with n >= 400",
                       "flagged_cells": {g: c for g, c in rg["cells"].items() if c["exceed_q90"] > 0.15}}
        # ---- refit on F1-F3, report once on F4 (inspected), paired vs current serving scheme (V0 refit on F1-F3)
        fit3 = F[F.fold.isin(["F1", "F2", "F3"])]
        days = rep.date.to_numpy()
        base_t = build("V0", fit3)
        rb, ins_b = evaluate(base_t, rep, days=days, boot=200)
        res["F4_baseline_V0_F1F3"] = {k: v for k, v in rb.items() if k != "cells"}
        if chosen and chosen != "V0":
            ct = build(chosen, fit3)
            rc, ins_c = evaluate(ct, rep, days=days, boot=200)
            res["F4_selected"] = {k: v for k, v in rc.items() if k != "cells"}
            res["F4_paired_diff_cov_y_ge60_selected_minus_baseline"] = paired_boot_y60(ins_b, ins_c, rep.y.to_numpy(float), days)
        flagged = set(res["gate"]["flagged_cells"])
        k1 = key_v1(rep, None)
        mflag = np.isin(k1, list(flagged))
        res["F4_gate_effect"] = {"share_flagged": float(mflag.mean()),
                                 "coverage_unflagged": float(ins_b[~mflag].mean()) if (~mflag).any() else None,
                                 "coverage_flagged": float(ins_b[mflag].mean()) if mflag.any() else None,
                                 "share_of_y_ge60_in_flagged": float(mflag[rep.y.to_numpy() >= 60].mean())}
        job.tick(stage="F4 reported")
        runtime.atomic_write(OUT / ("summary_smoke.json" if SMOKE else "summary.json"), json.dumps(res, indent=1, default=str))
        if not SMOKE:
            ledger.append("experiments", {
                "title": "E-CORE-03 severe-delay calibration (prediction-time Mondrian variants + gate)", "status": "completed",
                "category": "experimentally_validated", "preregistered": True, "executed_at": runtime._now(),
                "code_version": ledger.code_version(),
                "results": {"selected": chosen, "selection_F3": {v: {k: sel_res[v][k] for k in ("coverage", "coverage_y_ge60",
                            "coverage_y_ge180", "interval_score", "mean_width", "min_cell_coverage", "admissible")} for v in sel_res},
                            "F4_baseline": {k: res["F4_baseline_V0_F1F3"][k] for k in ("coverage", "coverage_y_ge60", "coverage_y_ge180", "mean_width")},
                            "F4_selected": {k: res.get("F4_selected", {}).get(k) for k in ("coverage", "coverage_y_ge60", "coverage_y_ge180", "mean_width")},
                            "gate": {"flagged_cells": len(flagged), **res["F4_gate_effect"]}},
                "results_path": "experiments/CORE_03_tail/summary.json", "reproduce": "python research/core/eval_tail_calibration.py",
                "caveats": "F4 inspected in Phase II (not pristine); y>=60/180 coverage is outcome-conditional (not guaranteeable "
                           "by any prediction-time grouping); residuals from 4 fold models; recursion = D4 protocol"})
        job.tick(stage="written")
        print(json.dumps({k: v for k, v in res.items() if k not in ("gate",)}, indent=1, default=str)[:6000])


if __name__ == "__main__":
    main()
