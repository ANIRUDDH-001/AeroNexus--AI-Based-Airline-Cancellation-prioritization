"""Experiment C1 v2: station-day conditional cancellation selection (confidential).
v2: legs v1.1; scheduled pax = svc J/Y/Z (Y/Z encode cancelled pax flights in Q1-Q3 FY24-25); events v2;
ablations for ac_type_planned (sub-variants seen only on operated legs) and pax; per-event output.

Decision framing (matches the cut-target optimiser): on day d, station s had to cancel k of its scheduled 6E
passenger departures. Given k, rank the station's departures so the top-k match the ones IndiGo cancelled.

Pre-registered (fixed before any test result is seen):
  groups   : (date, dep) with >= 2 cancelled and >= 2 operated 6E svc-J final legs
  split    : train date < 2025-07-01 ; test date >= 2025-07-01   (time-forward, prospective)
  primary  : macro mean P@k (k = actual cancellations in group); secondary: macro AP, lift = P@k / base rate
  controls : random ranking (expected), shuffled-label LightGBM (negative control)
  features : only attributes known before the day of operation (see FEATURES); historical rates use
             strictly earlier days (180-day trailing window). pax_booked is AMBIGUOUS in timing -> ablation.
"""
from __future__ import annotations

import sys, pathlib, time, json
import numpy as np, pandas as pd
import lightgbm as lgb
from catboost import CatBoostClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from sklearn.compose import ColumnTransformer
from sklearn.pipeline import make_pipeline
from sklearn.metrics import average_precision_score

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "experiments" / "C1v2_station_day_selection"; OUT.mkdir(parents=True, exist_ok=True)
SPLIT = pd.Timestamp("2025-07-01"); SEED = 20261125; HIST = 180
HUBS = {"DEL", "BOM", "BLR", "HYD", "MAA", "CCU"}

CAT = ["arr", "ac_type_planned", "dep"]
NUM = ["std_ist_hour", "dow", "sched_block_min", "is_int", "wet_lease", "route_freq_day", "route_rank_day",
       "is_last_on_route_day", "is_first_on_route_day", "dep_deps_day", "reverse_exists", "arr_is_hub",
       "pax_booked", "booked_over_cap", "hist_route_cancel_rate", "hist_flt_cancel_rate", "hist_route_n"]
PAX = ["pax_booked", "booked_over_cap"]
HISTF = ["hist_route_cancel_rate", "hist_flt_cancel_rate", "hist_route_n"]


def build() -> pd.DataFrame:
    L = pd.read_parquet(ROOT / "data/canonical/legs_v1_1.parquet",
                        columns=["date", "flt", "dep", "arr", "std_utc", "sched_block_min", "is_int", "ac_type_planned",
                                 "ac_owner", "svc_type", "movement_class", "is_final_movement", "pax_booked",
                                 "pax_status", "seats", "ac"])
    L["date"] = pd.to_datetime(L.date)
    L = L[(L.is_final_movement | L.movement_class.eq("cancelled")) & L.svc_type.isin(["J", "Y", "Z"])]
    L = L[L.movement_class.isin(["operated", "diverted", "cancelled"])].copy()
    L["y"] = L.movement_class.eq("cancelled").astype(int)
    # history features from 6E+wet-lease passenger legs, strictly before the day
    L["route"] = L.dep + "-" + L.arr
    for key, name in (("route", "route"), ("flt", "flt")):
        dly = L.groupby([key, "date"]).y.agg(["sum", "size"]).reset_index().sort_values([key, "date"])
        parts = []
        for k, g in dly.groupby(key, sort=False):
            g = g.set_index("date")[["sum", "size"]].asfreq("D", fill_value=0)
            r = g.rolling(f"{HIST}D", closed="left").sum()
            r[key] = k
            parts.append(r.reset_index())
        R = pd.concat(parts)
        R[f"hist_{name}_cancel_rate"] = R["sum"] / R["size"].where(R["size"] > 0)
        if name == "route":
            R["hist_route_n"] = R["size"]
            L = L.merge(R[[key, "date", "hist_route_cancel_rate", "hist_route_n"]], on=[key, "date"], how="left")
        else:
            L = L.merge(R[[key, "date", "hist_flt_cancel_rate"]], on=[key, "date"], how="left")
    L["std_ist_hour"] = ((L.std_utc.dt.hour * 60 + L.std_utc.dt.minute + 330) % 1440) / 60
    L["dow"] = L.date.dt.dayofweek
    L["wet_lease"] = (~L.ac_owner.eq("6E")).astype(int)
    L["route_freq_day"] = L.groupby(["date", "route"]).flt.transform("size")
    L = L.sort_values(["date", "route", "std_utc"])
    L["route_rank_day"] = L.groupby(["date", "route"]).cumcount() + 1
    L["is_first_on_route_day"] = (L.route_rank_day == 1).astype(int)
    L["is_last_on_route_day"] = (L.route_rank_day == L.route_freq_day).astype(int)
    L["dep_deps_day"] = L.groupby(["date", "dep"]).flt.transform("size")
    rs = set(zip(L.date, L.dep, L.arr))
    L["reverse_exists"] = [int((d, a, b) in rs) for d, b, a in zip(L.date, L.dep, L.arr)]
    L["arr_is_hub"] = L.arr.isin(HUBS).astype(int)
    cap = L[L.y.eq(0) & L.seats.gt(0)].groupby("ac_type_planned").seats.agg(lambda s: s.mode().iloc[0])
    L["cap"] = L.ac_type_planned.map(cap)
    L.loc[~L.pax_status.eq("reported"), "pax_booked"] = np.nan
    L["booked_over_cap"] = L.pax_booked / L.cap
    L["is_int"] = L.is_int.astype("float").fillna(0).astype(int)  # null IS_INT -> 0 (count logged)
    # groups
    L = L[L.ac_owner.eq("6E") | L.wet_lease.eq(1)]
    g = L.groupby(["date", "dep"]).y.agg(["sum", "size"])
    keep = g[(g["sum"] >= 2) & (g["size"] - g["sum"] >= 2)].index
    G = L.set_index(["date", "dep"]).loc[keep].reset_index()
    G["dep_col"] = G.dep
    G["gid"] = G.groupby(["date", "dep"]).ngroup()
    return G


def group_metrics(df: pd.DataFrame, score: str) -> pd.DataFrame:
    rows = []
    for gid, g in df.groupby("gid"):
        k = int(g.y.sum())
        top = g.sort_values(score, ascending=False).head(k)
        rows.append(dict(gid=gid, n=len(g), k=k, base=k / len(g), p_at_k=top.y.mean(),
                         ap=average_precision_score(g.y, g[score])))
    return pd.DataFrame(rows)


def summarize(m: pd.DataFrame) -> dict:
    return dict(groups=len(m), p_at_k=round(m.p_at_k.mean(), 4), ap=round(m.ap.mean(), 4),
                base=round(m.base.mean(), 4), lift=round(m.p_at_k.mean() / m.base.mean(), 3))


def main():
    t0 = time.perf_counter()
    G = build()
    G["dep"] = G.dep_col
    tr, te = G[G.date < SPLIT].copy(), G[G.date >= SPLIT].copy()
    ev = pd.read_csv(ROOT / "reports/eda/event_days_v2.csv", parse_dates=["date"])
    evd = set(ev.date[ev.event_day])
    te["event_day"] = te.date.isin(evd)
    rng = np.random.default_rng(SEED)
    res, scores = {}, {}

    # ---- baselines (no training)
    te["s_random"] = rng.random(len(te))
    te["s_low_pax"] = -te.pax_booked.fillna(te.pax_booked.median())
    te["s_late"] = te.std_ist_hour
    te["s_hist_route"] = te.hist_route_cancel_rate.fillna(0)
    te["s_high_freq"] = te.route_freq_day + 0.01 * te.is_last_on_route_day
    for b in ["s_random", "s_low_pax", "s_late", "s_hist_route", "s_high_freq"]:
        scores[b] = b

    def feats(cols_drop=()):
        num = [c for c in NUM if c not in cols_drop]
        cat = [c for c in CAT if c not in cols_drop]
        return num, cat

    def to_lgb(df, num, cat):
        X = df[num + cat].copy()
        for c in cat:
            X[c] = pd.Categorical(X[c], categories=sorted(G[c].dropna().unique()))
        return X

    P = dict(n_estimators=400, learning_rate=0.03, num_leaves=31, min_child_samples=50, subsample=0.8,
             subsample_freq=1, colsample_bytree=0.8, random_state=SEED, verbose=-1)

    def run_lgb(name, drop=(), shuffle=False, rank=False):
        num, cat = feats(drop)
        ytr = tr.y.to_numpy()
        if shuffle:
            ytr = tr.groupby("gid").y.transform(lambda s: rng.permutation(s.to_numpy())).to_numpy()
        if rank:
            o = tr.sort_values("gid"); ytr_o = ytr[o.index.map(tr.index.get_loc)] if not shuffle else ytr
            m = lgb.LGBMRanker(objective="lambdarank", **P)
            m.fit(to_lgb(o, num, cat), o.y, group=o.groupby("gid", sort=True).size().to_numpy())
        else:
            m = lgb.LGBMClassifier(objective="binary", **P)
            m.fit(to_lgb(tr, num, cat), ytr)
        te[name] = m.predict(to_lgb(te, num, cat)) if rank else m.predict_proba(to_lgb(te, num, cat))[:, 1]
        scores[name] = name
        return m

    m_full = run_lgb("lgb_bin")
    run_lgb("lgb_rank", rank=True)
    run_lgb("lgb_shuffled_control", shuffle=True)
    run_lgb("lgb_no_pax", drop=PAX)
    run_lgb("lgb_no_hist", drop=HISTF)
    run_lgb("lgb_no_stations", drop=("arr", "dep", "arr_is_hub"))
    run_lgb("lgb_no_actype", drop=("ac_type_planned",))
    run_lgb("lgb_no_pax_no_actype", drop=tuple(PAX) + ("ac_type_planned",))
    run_lgb("lgb_no_time", drop=("std_ist_hour", "is_last_on_route_day", "is_first_on_route_day", "route_rank_day"))

    # logistic regression
    num, cat = feats()
    pre = ColumnTransformer([("n", make_pipeline(StandardScaler()), num),
                             ("c", OneHotEncoder(handle_unknown="ignore", min_frequency=30), cat)])
    lr = make_pipeline(pre, LogisticRegression(max_iter=2000, C=0.5))
    fill = lambda d: d.assign(**{c: d[c].fillna(tr[c].median()) for c in num})  # noqa: E731
    lr.fit(fill(tr)[num + cat], tr.y)
    te["logreg"] = lr.predict_proba(fill(te)[num + cat])[:, 1]; scores["logreg"] = "logreg"

    # catboost
    cb = CatBoostClassifier(iterations=600, learning_rate=0.05, depth=6, random_seed=SEED, verbose=0, thread_count=6)
    Xc = lambda d: d[num + cat].assign(**{c: d[c].fillna("NA").astype(str) for c in cat})  # noqa: E731
    cb.fit(Xc(tr), tr.y, cat_features=cat)
    te["catboost"] = cb.predict_proba(Xc(te))[:, 1]; scores["catboost"] = "catboost"

    rows = []
    for name in scores:
        for subset, d in (("all", te), ("event_days", te[te.event_day]), ("non_event_days", te[~te.event_day])):
            if d.gid.nunique() == 0:
                continue
            s = summarize(group_metrics(d, name)); s.update(method=name, subset=subset); rows.append(s)
    S = pd.DataFrame(rows)[["method", "subset", "groups", "p_at_k", "ap", "base", "lift"]]
    # calibration of probability models on test (pooled)
    cal = {n: dict(brier=round(float(np.mean((te[n] - te.y) ** 2)), 5)) for n in ["lgb_bin", "logreg", "catboost"]}
    cal["base_rate_brier"] = round(float(np.mean((tr.y.mean() - te.y) ** 2)), 5)
    imp = pd.Series(m_full.booster_.feature_importance("gain"), index=m_full.booster_.feature_name()).sort_values(ascending=False)
    S.to_csv(OUT / "summary.csv", index=False)
    te[["date", "dep", "flt", "arr", "gid", "y", "event_day"] + list(scores)].to_parquet(OUT / "test_scores.parquet", index=False)
    meta = dict(train_rows=len(tr), train_groups=int(tr.gid.nunique()), test_rows=len(te), test_groups=int(te.gid.nunique()),
                train_pos_rate=round(tr.y.mean(), 4), test_pos_rate=round(te.y.mean(), 4), calibration=cal,
                gain_importance_top=(imp / imp.sum()).round(4).head(12).to_dict(),
                runtime_s=round(time.perf_counter() - t0, 1))
    (OUT / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    ledger.append("experiments", {
        "title": "C1 v2 station-day conditional cancellation selection (P@k given k; J/Y/Z, v1.1)", "status": "completed",
        "category": "experimentally_validated", "dataset_version": "v1.1", "supersedes": "C1 v1 (J-only labels dropped FY24-25 cancellations)", "code_version": ledger.code_version(),
        "question": "Given how many departures a station cancelled on a day, can we predict which ones?",
        "split": f"time-forward train<{SPLIT.date()} test>=; groups (date,dep) with >=2 cancelled & >=2 operated",
        "metrics_preregistered": "macro P@k (primary), macro AP, lift vs base; shuffled-label control",
        "seed": SEED, "results_path": "experiments/C1v2_station_day_selection/summary.csv", "meta": meta,
        "caveats": "pax_booked timing unknown (may be post-cancellation); learns IndiGo's historical choices, not optimal choices",
        "reproduce": "python research/ml_c1.py"})
    E = pd.read_csv(ROOT / "reports/eda/events_v2.csv", parse_dates=["start", "end"])
    te["event"] = "none"
    for r in E.itertuples():
        te.loc[te.date.between(r.start, r.end), "event"] = r.event_id
    pe = []
    for evn, d in list(te.groupby("event")) + [("ALL_excl_largest", te[te.event != te[te.event != "none"].event.value_counts().idxmax()])]:
        row = dict(event=evn, groups=int(d.gid.nunique()))
        for n in scores:
            row[n] = round(group_metrics(d, n).p_at_k.mean(), 3)
        pe.append(row)
    PE = pd.DataFrame(pe); PE.to_csv(OUT / "per_event.csv", index=False)
    pd.set_option("display.width", 250)
    print(S[S.subset.eq("all")].to_string(index=False)); print(json.dumps(meta, indent=1))
    print(PE[["event", "groups", "s_random", "s_hist_route", "s_low_pax", "lgb_rank", "lgb_no_pax", "lgb_no_pax_no_actype", "lgb_no_actype", "lgb_shuffled_control"]].to_string(index=False))


if __name__ == "__main__":
    main()
