"""E-CORE-01: build the versioned serving model set + calibration tables (CONFIDENTIAL, local).

Stages (each checkpointed, progress via runtime.Job heartbeat):
 A  package D3c hybrid/lgb_l1 of fold F4 (trained on data < 2026-01-01, research config) -> serving d3c_*/v1-f4
 B  retrain D1 LightGBM-L1 (H0) with the frozen research config on the F4 split (artifact was never saved);
    reproduce-check vs research F4 predictions
 C  retrain the H1 classifier C15_H1 (D3 feature set + prev_origin) on the F4 split, isotonic map on validation days
 D  calibration: Mondrian split-conformal residual tables (group = recursion depth x predicted-delay bin),
    CALIBRATED on out-of-sample residuals of folds F1-F3 (each from its own fold model, Apr-Dec 2025),
    CONFIRMED on F4 (Jan-Mar 2026) with the serving model. Depth >= 1 residuals come from the D4 recursion protocol
    (anchor = first leg of tail-day with observed arrival; predicted arrivals fed forward; arr = dep + h_blk_mean).
 E  write CURRENT.json, ledger record.
Run with the system Python (pyarrow); NT threads (default 4) to share the machine.
"""
from __future__ import annotations

import json
import os
import time

import lightgbm as lgb
import numpy as np
import pandas as pd

from aeronexus_core.forecast.calibration import ResidualTable  # noqa: E402
from aeronexus_core.forecast.features import FEATURE_SETS, feature_schema_hash  # noqa: E402
from aeronexus_core.forecast.registry import sha256_file  # noqa: E402
from pipelines import ledger, runtime  # noqa: E402

ROOT = runtime.ROOT; SRV = ROOT / "models/serving"; UNITS = ROOT / "runs/J-W2-ml/units"
OUT = ROOT / "experiments/CORE_01_serving"; OUT.mkdir(parents=True, exist_ok=True)
SEED = 20261125; NT = int(os.environ.get("NT", 4)); SMOKE = os.environ.get("SMOKE") == "1"
FOLDS = {"F1": ("2025-04-01", "2025-07-01"), "F2": ("2025-07-01", "2025-10-01"),
         "F3": ("2025-10-01", "2026-01-01"), "F4": ("2026-01-01", "2026-04-01")}
LGBP = dict(learning_rate=0.1, num_leaves=63, min_child_samples=200, feature_fraction=0.85, bagging_fraction=0.7,
            bagging_freq=1, lambda_l2=1.0, verbose=-1, num_threads=NT, seed=SEED, max_bin=255)
CAT_ALL = ["dep", "arr", "ac_type_assigned", "prev_origin"]
JOB = None


def val_days():
    rng = np.random.default_rng(SEED); out = {}
    for fk, (ts, _) in FOLDS.items():
        days = pd.date_range(pd.Timestamp(ts) - pd.Timedelta(days=120), pd.Timestamp(ts) - pd.Timedelta(days=1))
        out[fk] = set(rng.choice(days, size=int(0.15 * len(days)), replace=False))
    return out


def load():
    num = sorted({c for v in FEATURE_SETS.values() for c in v[0]})
    cols = ["record_id", "date", "reg", "leg_seq", "has_prev", "prev_record_id", "ts_bad", "dep_delay_min", "arr_delay_min",
            "h_blk_mean"] + num + CAT_ALL
    D = pd.read_parquet(ROOT / "data/features/delay_v1.parquet", columns=list(dict.fromkeys(cols)),
                        filters=[("date", ">=", pd.Timestamp("2024-04-01"))])
    D["prev_bad"] = D.prev_record_id.isin(set(D.record_id[D.ts_bad])); D = D[~D.ts_bad].copy()
    for c in CAT_ALL:
        D[c] = pd.Categorical(D[c].astype("object"))
    ev = pd.read_csv(ROOT / "reports/eda/event_days_v2.csv", parse_dates=["date"])
    D["event_day"] = D.date.isin(set(ev.date[ev.event_day]))
    return D


def cats_of(booster, cat):
    pc = booster.pandas_categorical or []
    return {c: list(v) for c, v in zip(cat, pc)}


def write_model(model_id, version, booster, meta):
    d = SRV / model_id / version; d.mkdir(parents=True, exist_ok=True)
    booster.save_model(str(d / "model.txt"))
    num, cat = FEATURE_SETS[model_id]
    meta = dict(meta, model_id=model_id, version=version, features_num=num, features_cat=cat,
                categories=cats_of(booster, cat), feature_schema_hash=feature_schema_hash(model_id),
                lightgbm_version=lgb.__version__, fingerprint=sha256_file(d / "model.txt"),
                built_at=runtime._now(), code_version=ledger.code_version(), num_trees=booster.num_trees())
    runtime.atomic_write(d / "meta.json", json.dumps(meta, indent=1, default=str))
    return meta


def _hb(env):
    if env.iteration % 250 == 0:
        JOB.beat(iteration=env.iteration)


def fit(tr, va, num, cat, ytr, yva, obj):
    dtr = lgb.Dataset(tr[num + cat], ytr, categorical_feature=cat, free_raw_data=True)
    dva = lgb.Dataset(va[num + cat], yva, categorical_feature=cat, reference=dtr)
    return lgb.train(dict(LGBP, objective=obj), dtr, 3000, valid_sets=[dva],
                     callbacks=[lgb.early_stopping(100, verbose=False), _hb])


def recursion(T, model, ph, max_depth=8):
    """D4 protocol over period frame T; returns DataFrame(record_id, depth, pred, pred_phys, y, event_day)."""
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
        X = S.copy(); X["inc_arr_delay"] = inc_a.reindex(X.index).to_numpy(); X["inc_dep_delay"] = inc_d.reindex(X.index).to_numpy()
        pp = ph["a"] * np.maximum(0, X.inc_arr_delay.to_numpy() - (X.sched_turn.to_numpy() - ph["m"])) + ph["c"]
        p = pp + model.predict(X[num + cat], num_threads=NT)
        rows.append(pd.DataFrame({"record_id": X.record_id.to_numpy(), "depth": k, "pred": p, "pred_phys": pp,
                                  "y": X.dep_delay_min.to_numpy(), "event_day": X.event_day.to_numpy()}))
        inc_a = pd.Series(p + X.h_blk_mean.fillna(0).to_numpy(), index=X.index); inc_d = pd.Series(p, index=X.index)
    return pd.concat(rows) if rows else pd.DataFrame(columns=["record_id", "depth", "pred", "pred_phys", "y", "event_day"])


def cov_report(tab, y, pred, depth, ev, level=0.8, B=200, days=None):
    lo, hi, src = tab.interval(pred, depth, level)
    inside = (y >= lo) & (y <= hi)
    rep = {"n": int(len(y)), "level": level, "coverage": float(inside.mean()), "mean_width": float(np.mean(hi - lo)),
           "group_source_share": {s: float(np.mean(src == i)) for i, s in enumerate(["group", "depth_pool", "global"])}}
    for name, m in {"y_ge60": y >= 60, "y_ge180": y >= 180, "event_day": ev, "non_event": ~ev}.items():
        rep[f"coverage_{name}"] = float(inside[m].mean()) if m.any() else None
        rep[f"n_{name}"] = int(m.sum())
    dd = np.minimum(depth, 4)
    for d in sorted(set(dd.tolist())):
        m = dd == d; rep[f"coverage_depth{d}"] = float(inside[m].mean()); rep[f"n_depth{d}"] = int(m.sum())
    for pb, m in enumerate([pred < 0, (pred >= 0) & (pred < 10), (pred >= 10) & (pred < 20), (pred >= 20) & (pred < 40),
                            (pred >= 40) & (pred < 80), pred >= 80]):
        rep[f"coverage_predbin{pb}"] = float(inside[m].mean()) if m.any() else None
    if days is not None:  # day-block bootstrap CI (legs on a day/rotation are dependent; resample whole days)
        ud, inv = np.unique(days, return_inverse=True); s = np.bincount(inv, inside.astype(float)); c = np.bincount(inv)
        rng = np.random.default_rng(SEED); bs = []
        for _ in range(B):
            i = rng.integers(0, len(ud), len(ud)); bs.append(s[i].sum() / c[i].sum())
        rep["coverage_ci95_dayblock"] = [float(np.quantile(bs, 0.025)), float(np.quantile(bs, 0.975))]
    return rep


def prob_report(p, y15):
    from sklearn.metrics import average_precision_score, brier_score_loss
    bins = np.clip((p * 10).astype(int), 0, 9); ece = 0.0
    for b in range(10):
        m = bins == b
        if m.any():
            ece += m.mean() * abs(p[m].mean() - y15[m].mean())
    return {"n": int(len(p)), "brier": float(brier_score_loss(y15, p)), "pr_auc": float(average_precision_score(y15, p)),
            "ece": float(ece), "base_rate": float(y15.mean())}


def main():
    global JOB
    V = val_days(); res = {"nt": NT, "smoke": SMOKE}
    with runtime.Job("J-CORE-01-serving" + ("-smoke" if SMOKE else ""), "E-CORE-01", 7, "stages", ["models/serving", str(OUT)], 5400, 6000) as job:
        JOB = job
        D = load(); job.tick(stage=f"loaded {len(D)} rows")
        info = {k: json.loads((UNITS / f"{k}_info.json").read_text()) for k in ("F1_D3c", "F2_D3c", "F3_D3c", "F4_D3c")}
        ph4 = info["F4_D3c"]["phys"]
        ver = "v1-f4" + ("-smoke" if SMOKE else "")
        # ---- A package D3c
        trw = {"train_from": "2024-04-01", "train_to_exclusive": "2026-01-01", "validation": "random 15% of days in last 120 d (seeded)"}
        mA = {}
        for mid, fn, task in (("d3c_hybrid", "F4_D3c_hybrid.txt", "D3c residual (y - phys)"), ("d3c_lgb_l1", "F4_D3c_lgb_l1.txt", "D3c total")):
            b = lgb.Booster(model_file=str(UNITS / fn))
            mA[mid] = write_model(mid, ver, b, {"task": task, "objective": "l1", "train_window": trw, "phys": ph4 if mid == "d3c_hybrid" else None,
                                                "source": f"runs/J-W2-ml/units/{fn} (E-P2-W2-01, fold F4)", "horizon": "H1/H1R"})
        job.tick(stage="A packaged d3c")
        ts, te = map(pd.Timestamp, FOLDS["F4"])
        # ---- B D1
        num, cat = FEATURE_SETS["d1_lgb_l1"]
        pre = D[D.date < ts]; vm = pre.date.isin(V["F4"]); tr, va = pre[~vm], pre[vm]; tst = D[(D.date >= ts) & (D.date < te)]
        if SMOKE:
            tr = tr[tr.date >= ts - pd.Timedelta(days=60)]
        t0 = time.perf_counter(); b = fit(tr, va, num, cat, tr.dep_delay_min.to_numpy(float), va.dep_delay_min.to_numpy(float), "l1")
        mB = write_model("d1_lgb_l1", ver, b, {"task": "D1 dep delay at H0", "objective": "l1", "train_window": trw, "best_iteration": b.best_iteration,
                                              "train_s": round(time.perf_counter() - t0, 1), "n_train": len(tr), "n_val": len(va), "horizon": "H0"})
        pd1 = b.predict(tst[num + cat], num_threads=NT)
        ref = pd.read_parquet(UNITS / "F4_D1.parquet", columns=["record_id", "lgb_l1"]).set_index("record_id").lgb_l1.reindex(tst.record_id).to_numpy()
        res["D1"] = {"n_test": len(tst), "MAE": float(np.mean(np.abs(pd1 - tst.dep_delay_min))),
                     "MAE_research_F4": float(np.nanmean(np.abs(ref - tst.dep_delay_min.to_numpy()))),
                     "maxabs_vs_research": float(np.nanmax(np.abs(pd1 - ref))), "mean_abs_vs_research": float(np.nanmean(np.abs(pd1 - ref))),
                     "trees": b.best_iteration}
        job.tick(stage="B D1 trained")
        # ---- C classifier
        num, cat = FEATURE_SETS["c15_h1"]
        P = D[D.has_prev & ~D.prev_bad & D.sched_turn.ge(0) & D.inc_arr_delay.notna()]
        pre = P[P.date < ts]; vm = pre.date.isin(V["F4"]); tr, va = pre[~vm], pre[vm]; tstc = P[(P.date >= ts) & (P.date < te)]
        if SMOKE:
            tr = tr[tr.date >= ts - pd.Timedelta(days=60)]
        b = fit(tr, va, num, cat, (tr.dep_delay_min > 15).astype(int), (va.dep_delay_min > 15).astype(int), "binary")
        from sklearn.isotonic import IsotonicRegression
        iso = IsotonicRegression(out_of_bounds="clip").fit(b.predict(va[num + cat], num_threads=NT), (va.dep_delay_min > 15).astype(int))
        mC = write_model("c15_h1", ver, b, {"task": "P(dep delay > 15) at H1", "objective": "binary", "train_window": trw, "best_iteration": b.best_iteration,
                                           "isotonic": {"x": iso.X_thresholds_.tolist(), "y": iso.y_thresholds_.tolist()}, "horizon": "H1"})
        pc = np.interp(b.predict(tstc[num + cat], num_threads=NT), iso.X_thresholds_, iso.y_thresholds_)
        job.tick(stage="C classifier trained")
        # ---- D calibration
        cal_rows, val_rows = [], []
        for fk in ("F1", "F2", "F3", "F4"):
            u = pd.read_parquet(UNITS / f"{fk}_D3c.parquet", columns=["record_id", "dep_delay_min", "hybrid", "phys_fit", "event_day", "date"])
            u = u.assign(depth=0, pred=u.hybrid, pred_phys=u.phys_fit, y=u.dep_delay_min)[["record_id", "depth", "pred", "pred_phys", "y", "event_day", "date"]]
            a, z = map(pd.Timestamp, FOLDS[fk]); T = D[(D.date >= a) & (D.date < z)]
            if SMOKE:
                T = T[T.date < a + pd.Timedelta(days=7)]; u = u[u.date < a + pd.Timedelta(days=7)]
            m = lgb.Booster(model_file=str(UNITS / f"{fk}_D3c_hybrid.txt"))
            r = recursion(T, m, info[f"{fk}_D3c"]["phys"]).merge(T[["record_id", "date"]], on="record_id")
            (val_rows if fk == "F4" else cal_rows).append(pd.concat([u, r]))
            job.beat(stage=f"D recursion {fk} depth-rows {len(r)}")
        C = pd.concat(cal_rows); Vd = pd.concat(val_rows)
        C = C[np.isfinite(C.y) & np.isfinite(C.pred)]; Vd = Vd[np.isfinite(Vd.y) & np.isfinite(Vd.pred)]
        tag = "cal-v1-f1f3" + ("-smoke" if SMOKE else "")
        meta = {"calibration_period": "2025-04-01..2025-12-31 (folds F1-F3, out-of-sample per fold model)",
                "validation_period": "2026-01-01..2026-03-31 (fold F4, serving model v1-f4)", "n_cal": len(C)}
        tab = ResidualTable.fit("d3c_hybrid", tag, (C.y - C.pred).to_numpy(), C.depth.to_numpy(), C.pred.to_numpy(), meta=meta)
        tabp = ResidualTable.fit("phys", tag, (C.y - C.pred_phys).to_numpy(), C.depth.to_numpy(), C.pred_phys.to_numpy(), meta=meta)
        r0 = (C.y - C.pred).to_numpy()
        y, pr, dp, ev, days = Vd.y.to_numpy(float), Vd.pred.to_numpy(float), Vd.depth.to_numpy(int), Vd.event_day.to_numpy(bool), Vd.date.to_numpy()
        val = {"mondrian_depth_x_pred_L0.8": cov_report(tab, y, pr, dp, ev, days=days),
               "mondrian_depth_x_pred_L0.9": cov_report(tab, y, pr, dp, ev, level=0.9),
               "phys_mondrian_L0.8": cov_report(tabp, y, Vd.pred_phys.to_numpy(float), dp, ev)}
        q_lo, q_hi = np.quantile(r0, [0.1, 0.9]); ins = (y - pr >= q_lo) & (y - pr <= q_hi)  # ungrouped split conformal baseline
        val["ungrouped_split_conformal_L0.8"] = {"coverage": float(ins.mean()), "coverage_y_ge60": float(ins[y >= 60].mean()),
                                                 "coverage_event_day": float(ins[ev].mean()), "mean_width": float(q_hi - q_lo)}
        for d in range(0, 5):
            m = np.minimum(dp, 4) == d; val["ungrouped_split_conformal_L0.8"][f"coverage_depth{d}"] = float(ins[m].mean()) if m.any() else None
        y15 = (y > 15).astype(int); p_cal = tab.prob_exceed(pr, dp, 15.0); d0 = dp == 0
        val["p15_d3c_residual_depth0"] = prob_report(p_cal[d0], y15[d0])
        val["p15_d3c_residual_all_depths"] = prob_report(p_cal, y15)
        val["p15_c15_h1_classifier_testpop"] = prob_report(pc, (tstc.dep_delay_min.to_numpy() > 15).astype(int))
        res["calibration_validation_F4"] = val
        u1 = pd.concat([pd.read_parquet(UNITS / f"{fk}_D1.parquet", columns=["dep_delay_min", "lgb_l1"]) for fk in ("F1", "F2", "F3")]).dropna()
        tab1 = ResidualTable.fit("d1_lgb_l1", tag, (u1.dep_delay_min - u1.lgb_l1).to_numpy(), np.zeros(len(u1), int), u1.lgb_l1.to_numpy(),
                                 meta={"calibration_period": "F1-F3 OOS (research fold models)", "validation_period": "F4 serving model"})
        y1 = tst.dep_delay_min.to_numpy(float)
        res["D1_calibration_F4"] = cov_report(tab1, y1, pd1, np.zeros(len(y1), int), tst.event_day.to_numpy(bool))
        (SRV / "calibration").mkdir(parents=True, exist_ok=True)
        for t in (tab, tabp, tab1):
            t.meta["validation_F4"] = {"d3c_hybrid": val["mondrian_depth_x_pred_L0.8"], "phys": val["phys_mondrian_L0.8"], "d1_lgb_l1": res["D1_calibration_F4"]}[t.model_id]
            runtime.atomic_write(SRV / "calibration" / f"{t.model_id}__{t.version}.json", t.to_json())
        job.tick(stage="D calibration")
        cur = {"d3c_hybrid": ver, "d3c_lgb_l1": ver, "d1_lgb_l1": ver, "c15_h1": ver,
               "calibration": {"d3c_hybrid": f"d3c_hybrid__{tag}", "phys": f"phys__{tag}", "d1_lgb_l1": f"d1_lgb_l1__{tag}"},
               "phys": ph4, "set_version": "serving-2026-11-26-v1"}
        if not SMOKE:
            runtime.atomic_write(SRV / "CURRENT.json", json.dumps(cur, indent=1))
        res["artifacts"] = {k: v["fingerprint"] for k, v in {**mA, "d1_lgb_l1": mB, "c15_h1": mC}.items()}
        runtime.atomic_write(OUT / ("summary_smoke.json" if SMOKE else "summary.json"), json.dumps(res, indent=1, default=str))
        job.tick(stage="E written")
        if not SMOKE:
            head = {k: {kk: v.get(kk) for kk in ("coverage", "coverage_y_ge60", "coverage_event_day", "mean_width", "brier", "ece", "pr_auc")}
                    for k, v in res["calibration_validation_F4"].items()}
            ledger.append("experiments", {"title": "CORE-01 serving model set + grouped conformal calibration", "status": "completed",
                                          "category": "experimentally_validated", "executed_at": runtime._now(), "code_version": ledger.code_version(),
                                          "results": {"D1": res["D1"], "artifacts": res["artifacts"], "calibration_F4": head},
                                          "results_path": "experiments/CORE_01_serving/summary.json", "reproduce": "python research/core/build_serving.py",
                                          "caveats": "F4 was inspected in Phase II (not pristine); F1-F3 calibration residuals come from 3 fold models; "
                                                     "recursion = D4 protocol (anchor = first leg of tail-day); coverage is marginal per leg"})
        job.tick(stage="ledger")
        print(json.dumps(res, indent=1, default=str)[:8000])


if __name__ == "__main__":
    main()
