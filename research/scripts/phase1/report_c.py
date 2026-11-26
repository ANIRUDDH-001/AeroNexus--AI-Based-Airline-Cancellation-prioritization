"""Render handoff/phase2/C_model_benchmark.md from experiments/W2_delay/* (pure formatting, no new modelling)."""
from __future__ import annotations
import sys, pathlib, json
import pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import runtime  # noqa: E402

ROOT = runtime.ROOT
SRC = ROOT / "experiments" / (sys.argv[1] if len(sys.argv) > 1 else "W2_delay")
OUT = ROOT / "handoff" / "phase2" / (sys.argv[2] if len(sys.argv) > 2 else "C_model_benchmark.md")


SCREEN = {"xgb_l1", "catboost_l1_400k", "extratrees_200k", "rf_200k", "mlp_200k_numeric"}


def md(df, fmt="{:.2f}"):
    cols = list(df.columns)
    rows = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        rows.append("| " + " | ".join(fmt.format(v) if isinstance(v, float) else str(v) for v in r) + " |")
    return "\n".join(rows)


FINDINGS = """## C0. Key findings (read this first)
1. **D3, next departure once the incoming arrival is known (H1): ML is the clear winner.** Pooled MAE is 7.07 min (hybrid =
   physical rule + LightGBM residual) vs 9.78 for the calibrated physical rule, 13.1 for persistence and 16.5 for zero. ΔMAE
   vs the physical rule (D3c, no same-day features) is −2.55 min, 95 % CI [−2.62, −2.49] by day blocks and [−2.72, −2.41] by
   week blocks. The gain holds in every quarter (C2). The same-day station features add only ≈ 0.15 min (D3 vs D3c), so the
   simpler D3c is the recommended production model.
2. **D1, day-ahead (H0): a small, real gain.** LightGBM-L1 scores 15.01 vs 16.33 for the flight-number history (−1.32, CI
   [−1.59, −1.08]; week blocks [−1.98, −0.74]). It is better in all four quarters. But L1 shrinks towards the median, so on
   long delays (y ≥ 60) it is worse than history (105.8 vs 90.8). Schedule-only information cannot foresee large disruptions.
3. **D2, arrival once departed (H2): ML adds nothing practical.** The best model (ridge) beats "departure delay + historical
   block" by 0.025 min. Use the simple rule.
4. **C15 P(delay > 15):**
   * At H1 the classifier is strong: PR-AUC 0.88 vs a base rate of 0.20, ECE 0.008.
   * **At H0 LightGBM does not beat the historical flight-number frequency** (PR-AUC 0.474 vs 0.500; Brier 0.1375 vs 0.1344).
     Negative result: use the historical rate for day-ahead risk flags.
   * Calibration degrades on event days (ECE 0.08 at H0).
5. **Quantiles under-cover.** Nominal 80 % intervals cover 75 % overall and only 11 % (D1) or 57 % (D3) of delays ≥ 60 min.
   They need conformal recalibration before use in a scenario sampler.
6. **D4 recursion: errors compound.**
   * Depth-1 MAE is 6.75, rising to 10.7 at depth 2 and 15.3 at depth 5. The oracle one-step stays at about 7, so the
     growth comes from feeding back predicted arrivals.
   * The ML core beats every baseline at every depth, but its margin over predict-0 shrinks from 7.5 min to 3.1 min.
   * Forecasts beyond 2–3 legs ahead need scenario sampling, not a point recursion.
7. **Screening (F4 only): no other family beats LightGBM.** On F4 the hybrid scores 6.77 and LightGBM-L1 6.82, ahead of
   CatBoost (400k subsample) 6.96, XGBoost 7.05, MLP 7.55, RF 7.94 and ExtraTrees 8.84. In C3 the evaluator auto-selected
   CatBoost as the "best D3 ML" across rows with different n; that D3 row is therefore F4-only. Use the D3c row for the pooled claim.
8. **Caveats.**
   * Several F3/F4 LightGBM fits hit the 3,000-tree cap, so a slightly better model may exist. This is a conservative bias.
   * Event-quarter F3 (Dec-2025) is the hardest fold for every model.
   * The test periods are not pristine (B0).
"""


def main():
    m = pd.read_csv(SRC / "metrics.csv"); cl = pd.read_csv(SRC / "classification.csv"); q = pd.read_csv(SRC / "quantiles.csv")
    bs = json.loads((SRC / "bootstrap.json").read_text()); ti = json.loads((SRC / "train_info.json").read_text())
    folds = sorted(f for f in m.fold.unique() if f != "ALL")
    L = ["# C. Model benchmark — W2 delay ML (E-P2-W2-01/02) (CONFIDENTIAL)\n",
         f"Source: `{SRC.relative_to(ROOT).as_posix()}/` (computed by `research/delay_eval.py`, rendered by `research/report_c.py`).",
         f"Folds: {', '.join(folds)} (rolling origin, test = one FY25-26 quarter each; ALL = pooled).",
         "Population: operated legs with tail and verified timestamps (own and incoming). Cancelled legs excluded (survivorship).",
         "Design, folds, models and amendments A1/A2 were pre-registered before full results; FY25-26 was seen in Phase I EDA, so this",
         "is not a pristine prospective test (B0).\n",
         "Tasks: **D1** dep delay at H0 (schedule only) · **D3** dep delay at H1 (incoming arrival known + same-day station features) ·",
         "**D3c** D3 without same-day station/network features (recursion model) · **D2** arr delay at H2 (own departure known) ·",
         "**C15** P(dep delay > 15) at H0/H1 · **D4** recursive multi-leg propagation.\n",
         FINDINGS,
         "## C1. Pooled metrics (minutes) — primary metric MAE\n"]
    cols = ["model", "n", "MAE", "RMSE", "MedAE", "P95", "bias", "MAE_y_ge60", "MAE_y_ge180", "MAE_event", "MAE_nonevent"]
    for task in ["D1", "D3", "D3c", "D2"]:
        t = m[(m.task == task) & (m.fold == "ALL") & ~m.model.isin(SCREEN)].sort_values("MAE")
        if len(t):
            L += [f"### {task}\n", md(t[[c for c in cols if c in t.columns]]), ""]
    L.append("## C2. Per-fold MAE (stability)\n")
    for task in ["D1", "D3", "D3c", "D2"]:
        t = m[(m.task == task) & (m.fold != "ALL") & ~m.model.isin(SCREEN)]
        if len(t):
            p = t.pivot_table(index="model", columns="fold", values="MAE").sort_values(folds[0]).reset_index()
            L += [f"**{task}**\n", md(p), ""]
    L.append("## C3. Best ML vs best baseline — block bootstrap of ΔMAE (negative = ML better)\n")
    rows = []
    for task, d in bs.items():
        for k in ("day_blocks", "week_blocks"):
            if isinstance(d, dict) and k in d:
                rows.append(dict(task=task, best_ml=d.get("best_ml"), best_baseline=d.get("best_baseline"),
                                 blocks=f"{d[k]['blocks']} {d[k]['block']}", delta=float(d[k]["delta"]),
                                 ci_lo=float(d[k]["ci95"][0]), ci_hi=float(d[k]["ci95"][1])))
    if rows:
        L.append(md(pd.DataFrame(rows), "{:.3f}"))
    L += ["", "## C4. MAE by incoming arrival delay bin (pooled)\n"]
    for f in ("D3_mae_by_incoming_bin.csv", "D3c_mae_by_incoming_bin.csv"):
        if (SRC / f).exists():
            L += [f"**{f.split('_')[0]}**\n", md(pd.read_csv(SRC / f)), ""]
    L += ["## C5. Probabilistic outputs\n", "LightGBM quantile q10/q50/q90, nominal 80 % interval (pooled):\n",
          md(q[q.fold == "ALL"].drop(columns=["fold"]), "{:.3f}"), "",
          "C15 P(dep delay > 15), isotonic-calibrated on validation days:\n", md(cl, "{:.4f}"), ""]
    L.append("## C6. D4 recursive multi-leg propagation (anchor = observed first arrival of tail-day; MAE by depth)\n")
    for f in ("d4_recursion_pooled.csv", "d4_recursion.csv"):
        p = SRC / f
        if p.exists() and p.stat().st_size > 5:
            d = pd.read_csv(p)
            if {"depth", "method", "MAE", "n"} <= set(d.columns):
                d = d.assign(w=d.MAE * d.n).groupby(["method", "depth"])[["w", "n"]].sum()
                piv = (d.w / d.n).unstack("depth"); piv.columns = [f"depth {c}" for c in piv.columns]
                L.append(md(piv.reset_index()))
            else:
                L.append(md(d))
            L.append(""); break
    L.append("## C7. Screening of other model families (fold F4, D3 features; subsample size in model name)\n")
    t = m[(m.task == "D3") & (m.fold == "F4")].sort_values("MAE")
    L.append(md(t[[c for c in ["model", "n", "MAE", "RMSE", "bias", "MAE_y_ge60", "MAE_event"] if c in t.columns]]))
    sc = {k: v.get("screen") for k, v in ti.items() if isinstance(v, dict) and v.get("screen")}
    if sc:
        L.append("\nScreening fit times (s, 8 threads): `" + json.dumps(sc) + "`")
    L += ["", "## C8. Training cost per fold-task (LightGBM L1 where applicable)\n"]
    rows = []
    for k, v in ti.items():
        if isinstance(v, dict):
            l1 = v.get("lgb_l1") if isinstance(v.get("lgb_l1"), dict) else {}
            rows.append(dict(unit=k, n_train=v.get("n_train"), trees=l1.get("trees", v.get("trees")),
                             train_s=l1.get("train_s", v.get("train_s")), predict_us_per_row=l1.get("predict_us_per_row", "")))
    L += [md(pd.DataFrame(rows)), ""]
    OUT.write_text("\n".join(L), encoding="utf-8"); print("wrote", OUT)


if __name__ == "__main__":
    main()
