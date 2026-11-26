"""W2 delay ML (E-P2-W2-01). PRE-REGISTERED before any result (ledger record written at start).

Folds (rolling origin, expanding window): test = each quarter of FY25-26
  F1 2025-04-01..06-30, F2 07-01..09-30, F3 10-01..12-31, F4 2026-01-01..03-31.
  train = [2024-04-01, test_start) minus validation days. AMENDMENT A1 (2026-11-25, after smoke test, before any full result):
  validation = random 15% of DAYS in [test_start-120d, test_start) (day-grouped), early-stopping patience 100
  (the original last-28-day window fell inside the Dec-2025 events for F4 and stopped D1 at 8 trees).
Population: operated/diverted final legs with tail, ts_conf not unresolved/alt (own and incoming leg).
Tasks / horizons (features in FEATS; catalogue handoff/feature_catalogue_v1.md):
  D1  dep delay at H0 (schedule-time, no same-day info)                   pop: all rows
  D3  dep delay at H1 (incoming arrival known; same-day realised station)  pop: has_prev & sched_turn >= 0
  D3c dep delay at H1 without same-day station/network features (used for recursion D4)
  D2  arr delay at H2 (own departure known)                                pop: all rows with arr delay
  D4  recursive multi-leg (anchor = first leg of tail-day, observed arrival) depth 1..5 (in delay_eval)
  C15 P(dep delay > 15) at H0 and H1 (binary LightGBM, Brier/PR-AUC/ECE, isotonic on validation)
Models: zero, train median, historical means (h_fl/h_sh), persistence (incoming delay), physical buffer
  phys(m,a,c) = a*max(0, inc_arr - (sched_turn - m)) + c with (m,a,c) fit on TRAIN ONLY (grid, MAE), Phase-I prior
  (m=35,a=1,c=0) evaluated as-is, Ridge (one-hot + standardised), LightGBM L1 / L2, hybrid = phys + LightGBM-L1
  residual, LightGBM quantile q10/q50/q90. Staged: XGBoost, CatBoost, ExtraTrees, MLP only on F4 (screening).
Primary metric: MAE (min) pooled over 4 test quarters. Secondary: RMSE, MedAE, P90/P95 |err|, MAE | y>=60,
  MAE | y>=180, MAE on event days, bias; pinball loss, 80% interval coverage/width; Brier, PR-AUC, ECE.
Hyperparameters: fixed LightGBM config + 3-config grid chosen on F1 VALIDATION ONLY for D3, then frozen.
Outputs: runs/J-W2-ml/units/<fold>_<task>.parquet predictions; experiments/W2_delay/ (from delay_eval.py).
"""
from __future__ import annotations

import json
import os
import time

import lightgbm as lgb
import numpy as np
import pandas as pd
from scipy.sparse import csr_matrix, hstack
from sklearn.linear_model import Ridge
from sklearn.preprocessing import OneHotEncoder

from pipelines import ledger, runtime  # noqa: E402

ROOT = runtime.ROOT; JOB = "J-W2-ml"; SEED = 20261125; NT = int(os.environ.get("NT", 8))
SMOKE = os.environ.get("SMOKE") == "1"; SCREEN = os.environ.get("SCREEN", "1") == "1"
FOLDS = {"F1": ("2025-04-01", "2025-07-01"), "F2": ("2025-07-01", "2025-10-01"),
         "F3": ("2025-10-01", "2026-01-01"), "F4": ("2026-01-01", "2026-04-01")}
CAT = ["dep", "arr", "ac_type_assigned"]
H0 = ["hour_ist", "dow", "month", "is_int", "wet_lease", "sched_block_min", "dep_sched_day", "dep_sched_hour",
      "arr_sched_hour", "h_sh_mean", "h_sh_p15", "h_sh_n", "h_rt_mean", "h_rt_p15", "h_fl_mean", "h_fl_p15",
      "h_fl_n", "h_st_mean", "h_st_p15"]
H1C = H0 + ["inc_arr_delay", "inc_dep_delay", "sched_turn", "leg_seq"]
H1 = H1C + ["stn_delay_2h_t1", "stn_n_2h_t1", "net_delay_2h_t1"]
H2 = ["dep_delay_min", "sched_block_min", "h_blk_mean", "h_arr_mean", "sta_hour_ist", "arr_sched_hour", "month", "dow", "is_int"]
FEATS = {"D1": (H0, CAT), "D3": (H1, CAT + ["prev_origin"]), "D3c": (H1C, CAT), "D2": (H2, ["arr", "dep", "ac_type_assigned"])}
VAL_DAYS: dict = {}
_HB: list = []  # lightgbm heartbeat callback (set in main)
LGBP = dict(learning_rate=0.1, num_leaves=63, min_child_samples=200, feature_fraction=0.85, bagging_fraction=0.7,
            bagging_freq=1, lambda_l2=1.0, verbose=-1, num_threads=NT, seed=SEED, max_bin=255)


def load():
    D = pd.read_parquet(ROOT / "data/features/delay_v1.parquet")
    D = D[D.date >= "2024-04-01"]
    bad_prev = D.prev_record_id.isin(set(D.record_id[D.ts_bad]))
    D["prev_bad"] = bad_prev; D = D[~D.ts_bad].copy()
    for c in set(CAT + ["prev_origin"]):
        D[c] = pd.Categorical(D[c].astype("object"))
    ev = pd.read_csv(ROOT / "reports/eda/event_days_v2.csv", parse_dates=["date"])
    D["event_day"] = D.date.isin(set(ev.date[ev.event_day]))
    return D


def pop(D, task):
    if task in ("D3", "D3c"):
        return D[D.has_prev & ~D.prev_bad & D.sched_turn.ge(0) & D.inc_arr_delay.notna()]
    if task == "D2":
        return D[D.arr_delay_min.notna()]
    return D


def target(task):
    return "arr_delay_min" if task == "D2" else "dep_delay_min"


def phys(df, m, a, c):
    return a * np.maximum(0.0, df.inc_arr_delay.to_numpy() - (df.sched_turn.to_numpy() - m)) + c


def fit_phys(tr):
    s = tr.sample(min(400_000, len(tr)), random_state=SEED); y = s.dep_delay_min.to_numpy(); best = None
    for m in range(0, 65, 5):
        for a in (0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1):
            p0 = phys(s, m, a, 0.0); c = float(np.median(y - p0)); mae = float(np.mean(np.abs(y - p0 - c)))
            if best is None or mae < best[0]:
                best = (mae, m, a, c)
    return dict(m=best[1], a=best[2], c=best[3], train_mae=round(best[0], 3))


def ridge_fit_predict(tr, te, num, cat, y):
    med = tr[num].median()
    def X(d, enc=None):
        n = d[num].fillna(med).to_numpy(float); ind = d[num].isna().to_numpy(float)
        return n, ind
    ntr, itr = X(tr); mu, sd = ntr.mean(0), ntr.std(0) + 1e-9
    enc = OneHotEncoder(handle_unknown="ignore", min_frequency=200, sparse_output=True).fit(tr[cat].astype(str))
    def M(d):
        n, ind = X(d); return hstack([csr_matrix((n - mu) / sd), csr_matrix(ind), enc.transform(d[cat].astype(str))]).tocsr()
    r = Ridge(alpha=10.0, solver="sparse_cg", max_iter=300).fit(M(tr), y)
    return r.predict(M(te))


def lgb_fit(tr, va, num, cat, y_tr, y_va, obj, extra=None, rounds=3000):
    p = dict(LGBP, objective=obj, **(extra or {}))
    dtr = lgb.Dataset(tr[num + cat], y_tr, categorical_feature=cat, free_raw_data=True)
    dva = lgb.Dataset(va[num + cat], y_va, categorical_feature=cat, reference=dtr)
    t = time.perf_counter()
    b = lgb.train(p, dtr, rounds, valid_sets=[dva], callbacks=[lgb.early_stopping(100, verbose=False)] + ([_HB[0]] if _HB else []))
    return b, time.perf_counter() - t


def main():
    reg = {"title": "W2 delay ML pre-registration (D1/D2/D3/D3c/D4/C15)", "status": "registered", "category": "experimentally_validated",
           "executed_at": runtime._now(), "preregistered": True, "protocol": __doc__, "code_version": ledger.code_version(), "seed": SEED}
    if not SMOKE:
        ledger.append("experiments", reg)
    D = load()
    rng = np.random.default_rng(SEED)
    for fk, (ts, _) in FOLDS.items():  # AMENDMENT A1 (smoke-test driven, before results): validation = random 15% of
        days = pd.date_range(pd.Timestamp(ts) - pd.Timedelta(days=120), pd.Timestamp(ts) - pd.Timedelta(days=1))  # days in last 120 d
        VAL_DAYS[fk] = set(rng.choice(days, size=int(0.15 * len(days)), replace=False))
    folds = {"F4": FOLDS["F4"]} if SMOKE else FOLDS
    tasks = ["D1", "D3", "D3c", "D2"]
    total = len(folds) * (len(tasks) + 2) + (1 if SCREEN and not SMOKE else 0)
    with runtime.Job(JOB + ("-smoke" if SMOKE else ""), "E-P2-W2-01", total, "fold-task units",
                     [f"runs/{JOB}/units"], budget_s=3600, mem_budget_mb=7000) as job:
        def _cb(env):
            if env.iteration % 200 == 0:
                job.beat(iteration=env.iteration)
        _HB[:] = [_cb]
        meta = {}
        for fk, (ts, te_) in folds.items():
            ts, te_ = pd.Timestamp(ts), pd.Timestamp(te_)
            for task in tasks + ["C15_H0", "C15_H1"]:
                key = f"{fk}_{task}"
                if runtime.unit_done(JOB, key) and not SMOKE:
                    job.tick(stage=f"skip {key} (checkpoint)"); continue
                job.beat(stage=f"{key} prep")
                base_task = {"C15_H0": "D1", "C15_H1": "D3"}.get(task, task)
                P = pop(D, base_task); num, cat = FEATS[base_task]
                pre = P[P.date < ts]; vmask = pre.date.isin(VAL_DAYS[fk])
                tr = pre[~vmask]; va = pre[vmask]; te = P[(P.date >= ts) & (P.date < te_)]
                if SMOKE:
                    tr = tr[tr.date >= ts - pd.Timedelta(days=150)]
                yc = target(base_task)
                out = te[["record_id", "date", "reg", "leg_seq", "event_day", "has_prev", yc]].copy(); out["fold"] = fk
                info = {"n_train": len(tr), "n_val": len(va), "n_test": len(te)}
                if task.startswith("C15"):
                    b, sec = lgb_fit(tr, va, num, cat, (tr[yc] > 15).astype(int), (va[yc] > 15).astype(int), "binary")
                    out["p_lgb"] = b.predict(te[num + cat], num_threads=NT); out["p_lgb_val"] = np.nan
                    pv = b.predict(va[num + cat], num_threads=NT)
                    from sklearn.isotonic import IsotonicRegression
                    iso = IsotonicRegression(out_of_bounds="clip").fit(pv, (va[yc] > 15).astype(int))
                    out["p_lgb_iso"] = iso.predict(out.p_lgb)
                    out["p_hist_fl"] = te.h_fl_p15.fillna(te.h_sh_p15).fillna((tr[yc] > 15).mean()).to_numpy()
                    out["p_base"] = float((tr[yc] > 15).mean())
                    info.update(train_s=round(sec, 1), trees=b.best_iteration)
                else:
                    y_tr, y_va = tr[yc].to_numpy(float), va[yc].to_numpy(float)
                    out["zero"] = 0.0; out["train_median"] = float(np.median(y_tr))
                    if base_task in ("D1", "D3", "D3c"):
                        out["hist_fl"] = te.h_fl_mean.fillna(te.h_sh_mean).fillna(np.median(y_tr)).to_numpy()
                    if base_task in ("D3", "D3c"):
                        out["persist"] = np.maximum(0, te.inc_arr_delay.to_numpy())
                        ph = fit_phys(tr); info["phys"] = ph
                        out["phys_prior"] = phys(te, 35, 1.0, 0.0); out["phys_fit"] = phys(te, ph["m"], ph["a"], ph["c"])
                    if base_task == "D2":
                        out["dep_persist"] = te.dep_delay_min.to_numpy()
                        out["dep_plus_hblk"] = (te.dep_delay_min + te.h_blk_mean.fillna(0)).to_numpy()
                    t = time.perf_counter(); out["ridge"] = ridge_fit_predict(tr, te, num, cat, y_tr); info["ridge_s"] = round(time.perf_counter() - t, 1)
                    job.beat(stage=f"{key} lgb")
                    grid = [{}]
                    if task == "D3" and fk == "F1":  # tuning on F1 validation only, then frozen
                        grid = [{}, {"num_leaves": 127, "min_child_samples": 100}, {"num_leaves": 31, "min_child_samples": 400}]
                    best = None
                    for g in grid:
                        b, sec = lgb_fit(tr, va, num, cat, y_tr, y_va, "l1", g)
                        vm = float(np.mean(np.abs(b.predict(va[num + cat], num_threads=NT) - y_va)))
                        if best is None or vm < best[0]:
                            best = (vm, g, b, sec)
                    info["lgb_l1"] = {"val_mae": round(best[0], 3), "cfg": best[1], "trees": best[2].best_iteration, "train_s": round(best[3], 1)}
                    t = time.perf_counter(); out["lgb_l1"] = best[2].predict(te[num + cat], num_threads=NT)
                    info["lgb_l1"]["predict_us_per_row"] = round((time.perf_counter() - t) / max(len(te), 1) * 1e6, 3)
                    info["lgb_l1"]["model_bytes"] = len(best[2].model_to_string())
                    if task == "D3c":
                        best[2].save_model(str(runtime.checkpoint_dir(JOB) / f"{fk}_D3c_lgb_l1.txt"))
                    b, sec = lgb_fit(tr, va, num, cat, y_tr, y_va, "l2", best[1]); out["lgb_l2"] = b.predict(te[num + cat], num_threads=NT); info["lgb_l2_s"] = round(sec, 1)
                    if base_task in ("D3", "D3c"):
                        ph = info["phys"]; rtr = y_tr - phys(tr, ph["m"], ph["a"], ph["c"]); rva = y_va - phys(va, ph["m"], ph["a"], ph["c"])
                        b, sec = lgb_fit(tr, va, num, cat, rtr, rva, "l1", best[1])
                        out["hybrid"] = out["phys_fit"] + b.predict(te[num + cat], num_threads=NT); info["hybrid_s"] = round(sec, 1)
                        if task == "D3c":
                            b.save_model(str(runtime.checkpoint_dir(JOB) / f"{fk}_D3c_hybrid.txt"))
                    if task in ("D1", "D3"):
                        for q in (0.1, 0.5, 0.9):
                            b, _ = lgb_fit(tr, va, num, cat, y_tr, y_va, "quantile", dict(best[1], alpha=q))
                            out[f"q{int(q * 100)}"] = b.predict(te[num + cat], num_threads=NT)
                    if SCREEN and fk == "F4" and task == "D3" and not SMOKE:
                        job.beat(stage="F4 screening other families")
                        out, scr = screen(tr, va, te, num, cat, y_tr, y_va, out); info["screen"] = scr
                if SMOKE:
                    print(key, info, out.drop(columns=["record_id", "date", "reg"]).describe().T.round(1).to_string()[:1500], flush=True)
                runtime.unit_save(JOB + ("-smoke" if SMOKE else ""), key, out)
                runtime.unit_save(JOB + ("-smoke" if SMOKE else ""), key + "_info", info)
                meta[key] = info; job.tick(stage=f"{key} done")
        print(json.dumps(meta, default=str)[:4000])


def screen(tr, va, te, num, cat, y_tr, y_va, out):
    """Staged screening of other model families on F4/D3 (subsampled train for slow families)."""
    import xgboost as xgb
    from catboost import CatBoostRegressor
    from sklearn.ensemble import ExtraTreesRegressor, RandomForestRegressor
    from sklearn.neural_network import MLPRegressor
    scr = {}
    med = tr[num].median(); codes = lambda d: d[cat].apply(lambda s: s.cat.codes)  # noqa: E731
    Xn = lambda d: np.hstack([d[num].fillna(med).to_numpy(float), codes(d).to_numpy(float)])  # noqa: E731
    t = time.perf_counter()
    m = xgb.XGBRegressor(n_estimators=1500, learning_rate=0.08, max_depth=8, subsample=0.7, colsample_bytree=0.85,
                         objective="reg:absoluteerror", tree_method="hist", enable_categorical=True, n_jobs=NT,
                         early_stopping_rounds=100, max_cat_to_onehot=1, random_state=SEED)
    m.fit(tr[num + cat], y_tr, eval_set=[(va[num + cat], y_va)], verbose=False)
    out["xgb_l1"] = m.predict(te[num + cat]); scr["xgb_l1_s"] = round(time.perf_counter() - t, 1)
    s = tr.sample(min(400_000, len(tr)), random_state=SEED); ys = s.dep_delay_min.to_numpy(float)
    t = time.perf_counter()
    cb = CatBoostRegressor(iterations=1500, learning_rate=0.1, depth=8, loss_function="MAE", thread_count=NT, random_seed=SEED,
                           verbose=0, od_type="Iter", od_wait=100)
    Xc = lambda d: d[num + cat].assign(**{c: d[c].astype(str) for c in cat})  # noqa: E731
    cb.fit(Xc(s), ys, cat_features=cat, eval_set=(Xc(va), y_va)); out["catboost_l1_400k"] = cb.predict(Xc(te)); scr["catboost_s"] = round(time.perf_counter() - t, 1)
    s2 = tr.sample(min(200_000, len(tr)), random_state=SEED); y2 = s2.dep_delay_min.to_numpy(float)
    t = time.perf_counter(); et = ExtraTreesRegressor(300, min_samples_leaf=20, max_features=0.5, n_jobs=NT, random_state=SEED).fit(Xn(s2), y2)
    out["extratrees_200k"] = et.predict(Xn(te)); scr["et_s"] = round(time.perf_counter() - t, 1)
    t = time.perf_counter(); rf = RandomForestRegressor(200, min_samples_leaf=20, max_features=0.5, n_jobs=NT, random_state=SEED).fit(Xn(s2), y2)
    out["rf_200k"] = rf.predict(Xn(te)); scr["rf_s"] = round(time.perf_counter() - t, 1)
    Z = Xn(s2)[:, :len(num)]; mu, sd = Z.mean(0), Z.std(0) + 1e-9
    t = time.perf_counter(); mlp = MLPRegressor(hidden_layer_sizes=(128, 64), alpha=1e-3, batch_size=1024, learning_rate_init=1e-3, max_iter=40,
                                                early_stopping=True, random_state=SEED).fit((Z - mu) / sd, np.clip(y2, -60, 600))
    out["mlp_200k_numeric"] = mlp.predict((Xn(te)[:, :len(num)] - mu) / sd); scr["mlp_s"] = round(time.perf_counter() - t, 1)
    return out, scr


if __name__ == "__main__":
    main()
