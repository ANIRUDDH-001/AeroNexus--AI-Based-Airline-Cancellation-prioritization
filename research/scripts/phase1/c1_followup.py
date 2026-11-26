"""C1 follow-up (E-P2-C1-01): leakage-controlled cancellation ML vs strong persistence baselines.

Problem framings kept separate:
  (A) general risk: P(flight cancelled) for every scheduled flight of a day, no k known  -> PR-AUC, Brier (pooled)
  (B) policy imitation / conditional ranking: given k cancellations at (date, dep), rank departures  -> P@k, AP
  (C) optimisation of what SHOULD be cut is a different problem (W5/W7), not evaluated here.
Split: train date < 2025-07-01, test >= 2025-07-01 (same as C1 v2; test period PREVIOUSLY INSPECTED, not pristine).
Feature policy: decision-time safe only. Excluded: ac_type_planned (confirmed label proxy F-013), pax_booked
(timing unknown), any same-day realised outcome. Included: schedule structure + persistence features.
Persistence features (strictly before the day, from J/Y/Z all owners): route cancel rate over 7/28/90/180 d,
EWMA (half-life 14 d, 60 d), same-weekday rate (last 8 same weekdays), flight-number 90 d rate, destination 90 d
rate, hierarchical route rate shrunk to destination rate (alpha = 20 legs).
Models: each persistence score; LightGBM binary (persistence + structure); logistic regression.
Negative control (3 seeds): labels permuted within (date, dep) groups over the WHOLE period, ALL persistence
features recomputed from permuted labels, model retrained and evaluated against permuted test labels (null => P@k ~ base).
Uncertainty: day-block bootstrap (1,000) of P@k difference best model vs best persistence; per-event P@k; discretionary
subset (legs to closed destinations removed: >=80% of destination departures cancelled and >=5 scheduled).
"""
from __future__ import annotations
import sys, pathlib, json, os
import numpy as np, pandas as pd, lightgbm as lgb
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import average_precision_score
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger, runtime  # noqa: E402

ROOT = runtime.ROOT; OUT = ROOT / "experiments/C1_followup"; OUT.mkdir(parents=True, exist_ok=True)
SPLIT = pd.Timestamp("2025-07-01"); SEED = 20261127; NT = int(os.environ.get("NT", 4)); B = 1000
STRUCT = ["std_ist_hour", "dow", "sched_block_min", "is_int", "wet_lease", "route_freq_day", "route_rank_day", "is_last_on_route_day",
          "is_first_on_route_day", "dep_deps_day", "reverse_exists", "arr_is_hub"]
HUBS = {"DEL", "BOM", "BLR", "HYD", "MAA", "CCU"}


def base_table():
    L = pd.read_parquet(ROOT / "data/canonical/legs_v1_1.parquet", columns=["date", "flt", "dep", "arr", "std_utc", "sched_block_min", "is_int",
                        "ac_owner", "svc_type", "movement_class", "is_final_movement"])
    L["date"] = pd.to_datetime(L.date)
    L = L[(L.is_final_movement | L.movement_class.eq("cancelled")) & L.svc_type.isin(["J", "Y", "Z"]) & L.movement_class.isin(["operated", "diverted", "cancelled"])].copy()
    L["y"] = L.movement_class.eq("cancelled").astype(int); L["route"] = L.dep + "-" + L.arr
    L["std_ist_hour"] = ((L.std_utc.dt.hour * 60 + L.std_utc.dt.minute + 330) % 1440) / 60; L["dow"] = L.date.dt.dayofweek
    L["wet_lease"] = (~L.ac_owner.eq("6E")).astype(int); L["is_int"] = L.is_int.astype(float).fillna(0)
    L["route_freq_day"] = L.groupby(["date", "route"]).flt.transform("size"); L = L.sort_values(["date", "route", "std_utc"])
    L["route_rank_day"] = L.groupby(["date", "route"]).cumcount() + 1
    L["is_first_on_route_day"] = (L.route_rank_day == 1).astype(int); L["is_last_on_route_day"] = (L.route_rank_day == L.route_freq_day).astype(int)
    L["dep_deps_day"] = L.groupby(["date", "dep"]).flt.transform("size")
    rs = set(zip(L.date, L.dep, L.arr)); L["reverse_exists"] = [int((d, a, b) in rs) for d, b, a in zip(L.date, L.dep, L.arr)]
    L["arr_is_hub"] = L.arr.isin(HUBS).astype(int)
    return L.reset_index(drop=True)


def daily(L, key, ycol):
    d = L.groupby([key, "date"])[ycol].agg(["sum", "size"]).rename(columns={"sum": "c", "size": "n"})
    dates = pd.date_range(L.date.min(), L.date.max())
    return d.reindex(pd.MultiIndex.from_product([d.index.levels[0], dates], names=[key, "date"]), fill_value=0)


def persistence(L, ycol="y"):
    """all persistence features, strictly before the day."""
    F = pd.DataFrame(index=L.index)
    R = daily(L, "route", ycol); g = R.groupby(level=0)
    for w in (7, 28, 90, 180):
        r = g.rolling(w, min_periods=1).sum().droplevel(0).groupby(level=0).shift(1)
        F[f"rt_rate_{w}"] = L.set_index(["route", "date"]).index.map((r.c / r.n.where(r.n > 0)).to_dict())
    rate = (R.c / R.n.where(R.n > 0))
    for hl in (14, 60):
        e = rate.groupby(level=0).transform(lambda s: s.shift(1).ewm(halflife=hl, ignore_na=True).mean())
        F[f"rt_ewm_{hl}"] = L.set_index(["route", "date"]).index.map(e.to_dict())
    # same weekday: last 8 same weekdays (lags 7..56)
    c, n = R.c.groupby(level=0), R.n.groupby(level=0)
    cs = sum(c.shift(7 * i) for i in range(1, 9)); ns = sum(n.shift(7 * i) for i in range(1, 9))
    F["rt_sameday8"] = L.set_index(["route", "date"]).index.map((cs / ns.where(ns > 0)).to_dict())
    for key, nm in (("flt", "fl_rate_90"), ("arr", "dst_rate_90")):
        Q = daily(L, key, ycol); r = Q.groupby(level=0).rolling(90, min_periods=1).sum().droplevel(0).groupby(level=0).shift(1)
        F[nm] = L.set_index([key, "date"]).index.map((r.c / r.n.where(r.n > 0)).to_dict())
        if key == "arr":
            dst_c, dst_n = L.set_index([key, "date"]).index.map(r.c.to_dict()), L.set_index([key, "date"]).index.map(r.n.to_dict())
    r90 = R.groupby(level=0).rolling(90, min_periods=1).sum().droplevel(0).groupby(level=0).shift(1)
    rc = L.set_index(["route", "date"]).index.map(r90.c.to_dict()).to_numpy(float); rn = L.set_index(["route", "date"]).index.map(r90.n.to_dict()).to_numpy(float)
    prior = np.nan_to_num(F.dst_rate_90.to_numpy(float), nan=np.nanmean(F.dst_rate_90))
    F["rt_hier_90"] = (np.nan_to_num(rc) + 20 * prior) / (np.nan_to_num(rn) + 20)
    return F


def groups(L):
    g = L.groupby(["date", "dep"]).y.agg(["sum", "size"])
    keep = g[(g["sum"] >= 2) & (g["size"] - g["sum"] >= 2)].index
    G = L.set_index(["date", "dep"]).loc[keep].reset_index(); G["gid"] = G.groupby(["date", "dep"]).ngroup()
    return G


def p_at_k(df, s, y="y"):
    v = []
    for _, g in df.groupby("gid"):
        k = int(g[y].sum()); v.append(g.nlargest(k, s)[y].mean())
    return float(np.mean(v))


def per_group(df, s, y="y"):
    rows = []
    for gid, g in df.groupby("gid"):
        k = int(g[y].sum()); rows.append((gid, g.date.iloc[0], g.nlargest(k, s)[y].mean(), k / len(g)))
    return pd.DataFrame(rows, columns=["gid", "date", "pk", "base"])


def fit_models(tr, te, feats, ycol="y"):
    out = {}
    X = lambda d: d[feats].astype(float)  # noqa: E731
    m = lgb.LGBMClassifier(n_estimators=600, learning_rate=0.03, num_leaves=31, min_child_samples=50, subsample=0.8, subsample_freq=1,
                           colsample_bytree=0.8, random_state=SEED, verbose=-1, n_jobs=NT).fit(X(tr), tr[ycol])
    out["lgb"] = m.predict_proba(X(te))[:, 1]
    med = tr[feats].median(); sc = StandardScaler().fit(X(tr).fillna(med))
    lr = LogisticRegression(max_iter=2000, C=0.5).fit(sc.transform(X(tr).fillna(med)), tr[ycol])
    out["logreg"] = lr.predict_proba(sc.transform(X(te).fillna(med)))[:, 1]
    return out, m


def main():
    with runtime.Job("J-C1-follow", "E-P2-C1-01", 8, "stages", ["experiments/C1_followup/summary.json"], 2400, 5000) as job:
        L = base_table(); job.tick(stage="base")
        F = persistence(L); L = pd.concat([L, F], axis=1); PF = list(F.columns); job.tick(stage="persistence")
        L = L[L.date >= "2024-05-14"]  # skip first 6 weeks (thin history; pax gap irrelevant here)
        L = L[L.ac_owner.notna()]
        # (A) general risk, all flights
        tr_all, te_all = L[L.date < SPLIT], L[L.date >= SPLIT]
        feats = STRUCT + PF
        preds_all, _ = fit_models(tr_all, te_all, feats)
        A = {}
        for nm in PF:
            p = te_all[nm].fillna(tr_all.y.mean()).to_numpy(); A[nm] = dict(pr_auc=round(float(average_precision_score(te_all.y, p)), 4))
        for nm, p in preds_all.items():
            A[nm] = dict(pr_auc=round(float(average_precision_score(te_all.y, p)), 4), brier=round(float(np.mean((p - te_all.y) ** 2)), 5))
        A["_base_rate_test"] = round(float(te_all.y.mean()), 4)
        job.tick(stage="general risk")
        # (B) conditional ranking given k
        G = groups(L); tr, te = G[G.date < SPLIT].copy(), G[G.date >= SPLIT].copy()
        pr, mdl = fit_models(tr, te, feats)
        for k, v in pr.items():
            te[k] = v
        prs, _ = fit_models(tr, te, STRUCT + ["rt_rate_180"])  # C1-v2-like history only (single window)
        te["lgb_struct_hist180"] = prs["lgb"]
        for nm in PF:
            te[nm] = te[nm].fillna(-1)
        te["random"] = np.random.default_rng(SEED).random(len(te))
        scores = PF + ["lgb", "logreg", "lgb_struct_hist180", "random"]
        Bk = {s: round(p_at_k(te, s), 4) for s in scores}; Bk["_base"] = round(float(te.groupby("gid").y.mean().mean()), 4); Bk["_groups"] = int(te.gid.nunique())
        job.tick(stage="conditional ranking")
        # discretionary subset
        dsz = L.groupby(["date", "dep"]).agg(n=("y", "size"), cs=("y", "mean")).reset_index().rename(columns={"dep": "arr", "n": "arr_n", "cs": "arr_cs"})
        T2 = te.merge(dsz, on=["date", "arr"], how="left"); D2 = T2[~(T2.arr_cs.ge(0.8) & T2.arr_n.ge(5))]
        gg = D2.groupby("gid").y.agg(["sum", "size"]); D2 = D2[D2.gid.isin(gg[(gg["sum"] >= 1) & (gg["sum"] < gg["size"])].index)]
        Bd = {s: round(p_at_k(D2, s), 4) for s in scores}; Bd["_base"] = round(float(D2.groupby("gid").y.mean().mean()), 4); Bd["_groups"] = int(D2.gid.nunique())
        # bootstrap best model vs best persistence
        best_p = max(PF, key=lambda s: Bk[s]); best_m = max(["lgb", "logreg"], key=lambda s: Bk[s]); rng = np.random.default_rng(SEED)
        boot = {}
        for nm, df in (("all", te), ("discretionary", D2)):
            a, b = per_group(df, best_m), per_group(df, best_p); m_ = a.merge(b, on=["gid", "date"])
            byd = m_.groupby("date").agg(sa=("pk_x", "sum"), sb=("pk_y", "sum"), n=("gid", "size"))
            idx = rng.integers(0, len(byd), (B, len(byd))); sa, sb, n = byd.sa.to_numpy(), byd.sb.to_numpy(), byd.n.to_numpy()
            dl = (sa[idx].sum(1) - sb[idx].sum(1)) / n[idx].sum(1)
            boot[nm] = dict(model=best_m, persistence=best_p, delta=round(float((sa.sum() - sb.sum()) / n.sum()), 4),
                            ci95=[round(float(np.quantile(dl, .025)), 4), round(float(np.quantile(dl, .975)), 4)], day_blocks=len(byd))
        E = pd.read_csv(ROOT / "reports/eda/events_v2.csv", parse_dates=["start", "end"]); te["event"] = "none"
        for r in E.itertuples():
            te.loc[te.date.between(r.start, r.end), "event"] = r.event_id
        PE = {ev: {"groups": int(d.gid.nunique()), **{s: round(p_at_k(d, s), 3) for s in [best_p, "rt_rate_180", best_m, "random"]}} for ev, d in te.groupby("event") if d.gid.nunique() >= 9}
        for ex in ("EV-021", "EV-022", "EV-024"):
            d = te[te.event != ex]; PE[f"excl_{ex}"] = {"groups": int(d.gid.nunique()), **{s: round(p_at_k(d, s), 3) for s in [best_p, best_m, "random"]}}
        job.tick(stage="bootstrap+events")
        # negative control: permute labels within (date,dep) over whole period, recompute ALL persistence features
        NC = []
        Lb = base_table(); Lb = Lb[Lb.ac_owner.notna()]
        for sd in (1, 2, 3):
            r = np.random.default_rng(sd); Lp = Lb.copy()
            Lp["y"] = Lp.groupby(["date", "dep"]).y.transform(lambda s: r.permutation(s.to_numpy()))
            Fp = persistence(Lp); Lp = pd.concat([Lp, Fp], axis=1); Lp = Lp[Lp.date >= "2024-05-14"]
            Gp = groups(Lp); trp, tep = Gp[Gp.date < SPLIT].copy(), Gp[Gp.date >= SPLIT].copy()
            pp, _ = fit_models(trp, tep, feats); tep["lgb"] = pp["lgb"]; tep[best_p] = tep[best_p].fillna(-1)
            NC.append(dict(seed=sd, lgb=round(p_at_k(tep, "lgb"), 4), persistence=round(p_at_k(tep, best_p), 4), base=round(float(tep.groupby("gid").y.mean().mean()), 4)))
            job.beat(stage=f"negative control seed {sd}")
        job.tick(stage="negative control")
        imp = pd.Series(mdl.booster_.feature_importance("gain"), index=feats); imp = (imp / imp.sum()).sort_values(ascending=False).round(4).head(12).to_dict()
        summ = {"A_general_risk_pr_auc": A, "B_conditional_p_at_k_all": Bk, "B_conditional_p_at_k_discretionary": Bd,
                "bootstrap_best_model_minus_best_persistence": boot, "per_event": PE, "negative_control_recomputed_history": NC,
                "lgb_gain_importance": imp, "n_train_groups": int(tr.gid.nunique()), "n_test_groups": int(te.gid.nunique())}
        runtime.atomic_write(OUT / "summary.json", json.dumps(summ, indent=1, default=str))
        ledger.append("experiments", {"title": "C1 follow-up: leakage-controlled ML vs strong persistence; general risk vs conditional ranking; recomputed-history negative control",
            "status": "completed", "category": "experimentally_validated", "executed_at": runtime._now(), "preregistered": True,
            "code_version": ledger.code_version(), "seed": SEED, "results": summ, "results_path": "experiments/C1_followup",
            "caveats": "test period previously inspected in Phase I; labels are IndiGo's historical decisions (policy imitation), not optimal choices",
            "reproduce": "python research/c1_followup.py"})
        job.tick(stage="done"); print(json.dumps(summ, indent=1, default=str))


if __name__ == "__main__":
    main()
