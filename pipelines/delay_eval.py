"""W2 delay evaluation (E-P2-W2-02): metrics, calibration, block bootstrap, D4 recursion, severe subsets.
Reads checkpointed predictions runs/J-W2-ml/units/*.parquet. Writes experiments/W2_delay/*.
"""
from __future__ import annotations

import json
import os

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score

from pipelines import delay_ml as dm  # noqa: E402
from pipelines import runtime

ROOT = runtime.ROOT; JOB = os.environ.get("SRC", "J-W2-ml"); OUT = ROOT / "experiments" / ("W2_delay" + ("_smoke" if "smoke" in JOB else "")); OUT.mkdir(parents=True, exist_ok=True)
RNG = np.random.default_rng(7); B = 1000
NONPRED = {"record_id", "date", "reg", "leg_seq", "event_day", "has_prev", "fold", "dep_delay_min", "arr_delay_min"}


def reg_metrics(y, p, ev):
    e = p - y; a = np.abs(e)
    def m(mask):
        return round(float(a[mask].mean()), 3) if mask.any() else None
    return dict(n=int(len(y)), MAE=round(float(a.mean()), 3), RMSE=round(float(np.sqrt((e ** 2).mean())), 3),
                MedAE=round(float(np.median(a)), 3), P90=round(float(np.quantile(a, .9)), 2), P95=round(float(np.quantile(a, .95)), 2),
                bias=round(float(e.mean()), 3), MAE_y_ge60=m(y >= 60), MAE_y_ge180=m(y >= 180), MAE_event=m(ev), MAE_nonevent=m(~ev),
                n_y_ge60=int((y >= 60).sum()), n_y_ge180=int((y >= 180).sum()))


def ece(y, p, bins=10):
    q = np.clip((p * bins).astype(int), 0, bins - 1); tot = 0.0
    for b in range(bins):
        m = q == b
        if m.any():
            tot += m.mean() * abs(y[m].mean() - p[m].mean())
    return round(float(tot), 4)


def boot_delta(df, a, b, y, block="date"):
    """paired block bootstrap of MAE(a) - MAE(b), blocks = days or ISO weeks."""
    d = df.assign(ea=np.abs(df[a] - df[y]), eb=np.abs(df[b] - df[y]))
    key = d.date if block == "date" else d.date.dt.to_period("W").astype(str)
    g = d.groupby(key)[["ea", "eb"]].agg(["sum", "count"])
    sa, sb, n = g[("ea", "sum")].to_numpy(), g[("eb", "sum")].to_numpy(), g[("ea", "count")].to_numpy()
    idx = RNG.integers(0, len(n), size=(B, len(n)))
    deltas = (sa[idx].sum(1) - sb[idx].sum(1)) / n[idx].sum(1)
    return dict(delta=round(float((sa.sum() - sb.sum()) / n.sum()), 3), ci95=[round(float(np.quantile(deltas, .025)), 3), round(float(np.quantile(deltas, .975)), 3)],
                blocks=int(len(n)), block=block)


def recursion(fold, D, info):
    """D4: recursive multi-leg forecasting from the first leg of each tail-day (anchor arrival observed)."""
    ts, te = map(pd.Timestamp, dm.FOLDS[fold])
    T = D[(D.date >= ts) & (D.date < te)].sort_values(["reg", "date", "leg_seq"]).copy()
    link = (T.leg_seq.eq(0)) | (T.has_prev & ~T.prev_bad & T.sched_turn.ge(0) & T.inc_arr_delay.notna())
    T["chain_ok"] = link.astype(int).groupby([T.reg, T.date]).cumprod().astype(bool)
    T = T[T.chain_ok]
    num, cat = dm.FEATS["D3c"]; ph = info["phys"]
    mdl = {k: lgb.Booster(model_file=str(runtime.checkpoint_dir(JOB) / f"{fold}_D3c_{k}.txt")) for k in ("lgb_l1", "hybrid")}
    a0 = T[T.leg_seq.eq(0)].set_index(["reg", "date"])
    state = {m: (a0.arr_delay_min.copy(), a0.dep_delay_min.copy()) for m in ("zero", "hist_fl", "phys", "lgb_core", "hybrid_core", "persist")}
    rows = []
    for k in range(1, 6):
        S = T[T.leg_seq.eq(k)].set_index(["reg", "date"])
        S = S[S.index.isin(a0.index)]
        if S.empty:
            break
        for m in state:
            inc_a, inc_d = state[m]
            ok = S.index.isin(inc_a.dropna().index); X = S[ok].copy()
            X["inc_arr_delay"] = inc_a.reindex(X.index).to_numpy(); X["inc_dep_delay"] = inc_d.reindex(X.index).to_numpy()
            if m == "zero":
                p = np.zeros(len(X))
            elif m == "hist_fl":
                p = X.h_fl_mean.fillna(X.h_sh_mean).fillna(0).to_numpy()
            elif m == "persist":
                p = np.maximum(0, X.inc_arr_delay.to_numpy())
            else:
                pp = ph["a"] * np.maximum(0, X.inc_arr_delay.to_numpy() - (X.sched_turn.to_numpy() - ph["m"])) + ph["c"]
                if m == "phys":
                    p = pp
                elif m == "lgb_core":
                    p = mdl["lgb_l1"].predict(X[num + cat])
                else:
                    p = pp + mdl["hybrid"].predict(X[num + cat])
            err = np.abs(p - X.dep_delay_min.to_numpy())
            rows.append(dict(fold=fold, depth=k, method=m, n=int(len(X)), MAE=float(err.mean()),
                             MAE_anchor_late60=float(err[(a0.arr_delay_min.reindex(X.index) >= 60).to_numpy()].mean()) if (a0.arr_delay_min.reindex(X.index) >= 60).any() else np.nan))
            arr_p = p + X.h_blk_mean.fillna(0).to_numpy()
            state[m] = (pd.Series(arr_p, index=X.index), pd.Series(p, index=X.index))
        # oracle one-step: true incoming (equals D3c predictions with observed inputs)
        X = S.copy(); rows.append(dict(fold=fold, depth=k, method="oracle_one_step_lgb", n=int(len(X)),
                                       MAE=float(np.abs(mdl["lgb_l1"].predict(X[num + cat]) - X.dep_delay_min.to_numpy()).mean()), MAE_anchor_late60=np.nan))
    return rows


def main():
    U = runtime.unit_load_all(JOB)
    preds = {k: v for k, v in U.items() if isinstance(v, pd.DataFrame)}
    infos = {k[:-5]: v for k, v in U.items() if k.endswith("_info")}
    with runtime.Job("J-W2-eval" + ("-smoke" if "smoke" in JOB else ""), "E-P2-W2-02", len(preds) + 4, "units", ["experiments/W2_delay/metrics.csv"], 1800) as job:
        res, cls, qtl, boots = [], [], [], {}
        tasks = sorted({k.split("_", 1)[1] for k in preds})
        for task in tasks:
            P = pd.concat([v for k, v in preds.items() if k.split("_", 1)[1] == task], ignore_index=True)
            P["date"] = pd.to_datetime(P.date)
            if task.startswith("C15"):
                y = (P.dep_delay_min > 15).astype(int).to_numpy()
                for c in ("p_lgb", "p_lgb_iso", "p_hist_fl", "p_base"):
                    p = P[c].to_numpy()
                    for sub, mk in (("all", np.ones(len(P), bool)), ("event", P.event_day.to_numpy()), ("nonevent", ~P.event_day.to_numpy())):
                        cls.append(dict(task=task, model=c, subset=sub, n=int(mk.sum()), base=round(float(y[mk].mean()), 4),
                                        brier=round(float(np.mean((p[mk] - y[mk]) ** 2)), 5),
                                        pr_auc=round(float(average_precision_score(y[mk], p[mk])), 4) if c != "p_base" else round(float(y[mk].mean()), 4),
                                        ece=ece(y[mk], p[mk])))
                job.tick(stage=f"{task}"); continue
            yc = "arr_delay_min" if task == "D2" else "dep_delay_min"
            y = P[yc].to_numpy(float); ev = P.event_day.to_numpy(bool)
            models = [c for c in P.columns if c not in NONPRED and not c.startswith("q")]
            for c in models:
                ok = P[c].notna().to_numpy()
                for fold in ["ALL"] + sorted(P.fold.unique()):
                    mk = ok & ((P.fold == fold).to_numpy() if fold != "ALL" else True)
                    if mk.sum() == 0:
                        continue
                    res.append(dict(task=task, model=c, fold=fold, **reg_metrics(y[mk], P[c].to_numpy(float)[mk], ev[mk])))
            if {"q10", "q90"} <= set(P.columns):
                for fold in ["ALL"] + sorted(P.fold.unique()):
                    mk = np.ones(len(P), bool) if fold == "ALL" else (P.fold == fold).to_numpy()
                    lo, hi, q50 = P.q10.to_numpy()[mk], P.q90.to_numpy()[mk], P.q50.to_numpy()[mk]; yy = y[mk]
                    pin = lambda q, pr: float(np.mean(np.maximum(q * (yy - pr), (q - 1) * (yy - pr))))  # noqa: E731
                    qtl.append(dict(task=task, fold=fold, cover_80=round(float(((yy >= lo) & (yy <= hi)).mean()), 4),
                                    width_mean=round(float((hi - lo).mean()), 2), width_median=round(float(np.median(hi - lo)), 2),
                                    pinball_q10=round(pin(.1, lo), 3), pinball_q50=round(pin(.5, q50), 3), pinball_q90=round(pin(.9, hi), 3),
                                    cover_80_event=round(float(((yy >= lo) & (yy <= hi))[ev[mk]].mean()), 4) if ev[mk].any() else None,
                                    cover_80_y_ge60=round(float(((yy >= lo) & (yy <= hi))[yy >= 60].mean()), 4)))
            # paired bootstrap: best ML vs best baseline (by pooled MAE)
            R = pd.DataFrame([r for r in res if r["task"] == task and r["fold"] == "ALL"]).set_index("model").MAE
            base_names = [m for m in R.index if m in ("zero", "train_median", "hist_fl", "persist", "phys_prior", "phys_fit", "dep_persist", "dep_plus_hblk")]
            ml_names = [m for m in R.index if m not in base_names]
            if base_names and ml_names:
                bb, bm = R[base_names].idxmin(), R[ml_names].idxmin(); full = P[P[bm].notna() & P[bb].notna()]
                boots[task] = {"best_ml": bm, "best_baseline": bb, "day_blocks": boot_delta(full, bm, bb, yc, "date"),
                               "week_blocks": boot_delta(full, bm, bb, yc, "week")}
                if task == "D3" and "hybrid" in R.index:
                    boots["D3_hybrid_vs_lgb_l1"] = boot_delta(P, "hybrid", "lgb_l1", yc, "week")
                    sev = P[P.event_day]
                    boots["D3_event_days_best_ml_vs_phys_fit"] = boot_delta(sev, bm, "phys_fit", yc, "date")
            # error by incoming-delay bin (D3) for interpretability
            if task in ("D3", "D3c"):
                P["inc_bin"] = pd.cut(pd.read_parquet(ROOT / "data/features/delay_v1.parquet", columns=["record_id", "inc_arr_delay"]).set_index("record_id").inc_arr_delay.reindex(P.record_id).to_numpy(),
                                      [-1e9, 0, 15, 30, 60, 120, 240, 1e9])
                tab = P.groupby("inc_bin", observed=True).apply(lambda g: pd.Series({m: np.abs(g[m] - g[yc]).mean() for m in ("persist", "phys_fit", "lgb_l1", "hybrid") if m in g} | {"n": len(g)}))
                tab.to_csv(OUT / f"{task}_mae_by_incoming_bin.csv")
            job.tick(stage=f"{task}")
        pd.DataFrame(res).to_csv(OUT / "metrics.csv", index=False)
        pd.DataFrame(cls).to_csv(OUT / "classification.csv", index=False)
        pd.DataFrame(qtl).to_csv(OUT / "quantiles.csv", index=False)
        (OUT / "bootstrap.json").write_text(json.dumps(boots, indent=1))
        job.tick(stage="D4 recursion")
        D = dm.load(); rec = []
        for fold in sorted({k.split("_")[0] for k in preds}):
            if f"{fold}_D3c" in infos and (runtime.checkpoint_dir(JOB) / f"{fold}_D3c_hybrid.txt").exists():
                rec += recursion(fold, D, infos[f"{fold}_D3c"]); job.beat(stage=f"D4 {fold}")
        R4 = pd.DataFrame(rec); R4.to_csv(OUT / "d4_recursion.csv", index=False)
        if len(R4):
            pooled = R4.assign(s=R4.MAE * R4.n).groupby(["depth", "method"]).agg(s=("s", "sum"), n=("n", "sum"))
            (pooled.s / pooled.n).unstack().round(2).to_csv(OUT / "d4_recursion_pooled.csv")
        (OUT / "train_info.json").write_text(json.dumps(infos, indent=1, default=str))
        job.tick(stage="written")
    print(pd.DataFrame(res).query("fold=='ALL'")[["task", "model", "n", "MAE", "RMSE", "P90", "MAE_y_ge60", "MAE_y_ge180", "MAE_event", "bias"]].to_string(index=False))
    print(pd.DataFrame(cls).query("subset=='all'").to_string(index=False)); print(pd.DataFrame(qtl).to_string(index=False))
    print(json.dumps(boots, indent=1))
    if len(R4):
        print((pooled.s / pooled.n).unstack().round(2).to_string())


if __name__ == "__main__":
    main()
