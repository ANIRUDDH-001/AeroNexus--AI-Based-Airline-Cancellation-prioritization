"""Experiment O1 v2: cut-target cycle cancellation under IndiGo's stated cost terms (confidential, retrospective, MODELLED).

v2 vs v1 (v1 was stopped before producing results): legs v1.1, svc J/Y/Z, all dates outside the pax gap; each
station pair is anchored only at its busier station so no leg is counted in two instances; load fill derived from
data; random-K reference distribution; cycle-pairing validated against tails on operated legs; precomputed cost tables.

Instance: (date, anchor station s) with >=1 fully cancelled and >=1 fully operated out-and-back cycle.
Cycle  : out leg s->X paired with the earliest return X->s departing >= STA_out + 20 min, same day.
Target : K = cycles IndiGo cancelled at (d, s). Decision: which K cycles.
Cost (interpretation of Data_Indigo.pdf; semantics UNVERIFIED, A-005), per route r with n of f legs cancelled:
     n * base * (1 - min(MAXRED, RED * (f - n)))   +   FULL * sum(load factor of cancelled legs)
  base 75k dom / 150k intl, RED 20 %/alternative, MAXRED 75 %, FULL 40k.  Not modelled: cancel-close-to-now,
  weather reductions, connections, crew, curfew, tails.
Because each destination's cost depends only on how many (and which lowest-load) cycles are cut and is convex in the
count, greedy marginal allocation is exact for this model; CP-SAT is run to verify that claim.
Reported: realised share of modelled saving = (E[random] - actual) / (E[random] - optimal); agreement P@K.
"""
from __future__ import annotations

import sys, pathlib, time, json, heapq
import numpy as np, pandas as pd
from ortools.sat.python import cp_model

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
import os
FORCED = os.environ.get("O1_FORCED", "0") == "1"  # O2 variant: closed destinations are fixed, not chosen
FORCED_THR = 0.80  # pre-registered: destination lost >= 80 % of its scheduled departures network-wide that day
FLOOR = int(os.environ.get("O1_FLOOR", "0"))  # POST HOC (review 2): closed only if destination had >= FLOOR scheduled deps
OUT = ROOT / "experiments" / (("O2_cut_target_forced" + (f"_floor{FLOOR}" if FLOOR else "")) if FORCED else "O1v2_cut_target"); OUT.mkdir(parents=True, exist_ok=True)
GAP = (pd.Timestamp("2024-04-01"), pd.Timestamp("2024-05-13"))
BASE = {0: 75_000, 1: 150_000}
SENS = {"default": dict(RED=0.20, MAXRED=0.75, FULL=40_000), "no_load_term": dict(RED=0.20, MAXRED=0.75, FULL=0),
        "no_freq_reduction": dict(RED=0.0, MAXRED=0.0, FULL=40_000), "load_x5": dict(RED=0.20, MAXRED=0.75, FULL=200_000)}
N_RANDOM, SEED = 200, 20261125
RNG = np.random.default_rng(SEED)


def load():
    L = pd.read_parquet(ROOT / "data/canonical/legs_v1_1.parquet",
                        columns=["date", "flt", "dep", "arr", "std_utc", "sta_utc", "is_int", "ac_type_planned", "reg",
                                 "svc_type", "movement_class", "is_final_movement", "pax_booked", "pax_status", "seats"])
    L["date"] = pd.to_datetime(L.date)
    L = L[(L.is_final_movement | L.movement_class.eq("cancelled")) & L.svc_type.isin(["J", "Y", "Z"])
          & L.movement_class.isin(["operated", "diverted", "cancelled"]) & ~L.date.between(*GAP)].copy()
    L["y"] = L.movement_class.eq("cancelled").astype(int)
    cap = L[L.y.eq(0) & L.seats.gt(0)].groupby("ac_type_planned").seats.agg(lambda s: s.mode().iloc[0])
    L["lf"] = (L.pax_booked.where(L.pax_status.eq("reported")) / L.ac_type_planned.map(cap)).clip(0, 1)
    fill = float(L[L.y.eq(0)].lf.median())
    L["lf_filled"] = L.lf.isna()
    L["lf"] = L.lf.fillna(fill)
    L["is_int"] = L.is_int.astype(int)
    L["f_route"] = L.groupby(["date", "dep", "arr"]).flt.transform("size")
    L["dep_size"] = L.groupby(["date", "dep"]).flt.transform("size")
    L["dep_cancel_share"] = L.groupby(["date", "dep"]).y.transform("mean")
    for c in ("std_utc", "sta_utc"):  # integer minutes (UTC) for fast pairing
        L[c[:3] + "_min"] = (L[c].dt.tz_convert("UTC").dt.tz_localize(None) - pd.Timestamp("2024-01-01")).dt.total_seconds() // 60
    return L.reset_index(drop=True), fill


def cycles_slow(day: pd.DataFrame) -> pd.DataFrame:
    """reference implementation (pandas), kept for equivalence testing."""
    size = day.groupby("dep").size().to_dict()
    rows = []
    for (s, X), outs in day.groupby(["dep", "arr"]):
        a, b = size.get(s, 0), size.get(X, 0)
        if (a, X) < (b, s):
            continue
        ins = day[(day.dep == X) & (day.arr == s)].sort_values("std_utc")
        used = set()
        for o in outs.sort_values("std_utc").itertuples():
            c = ins[(ins.std_utc >= o.sta_utc + pd.Timedelta(minutes=20)) & ~ins.index.isin(used)]
            if c.empty:
                continue
            bk = c.iloc[0]; used.add(c.index[0])
            rows.append(dict(s=s, X=X, is_int=int(o.is_int or bk.is_int), lf_sum=o.lf + bk.lf,
                             f_out=o.f_route, f_back=bk.f_route, y_out=o.y, y_back=bk.y,
                             same_reg=(o.reg == bk.reg) if (o.y == 0 and bk.y == 0 and pd.notna(o.reg)) else np.nan))
    return pd.DataFrame(rows)


def cycles(day: pd.DataFrame) -> pd.DataFrame:
    """all out-and-back cycles of a day, anchored at the busier station of each pair (ties: alphabetical).
    Out leg s->X paired with the earliest not-yet-used X->s leg with STD >= STA_out + 20 min (outs in STD order)."""
    size = day.groupby("dep").size().to_dict()
    xshare = day.groupby("dep").y.mean().to_dict()
    day = day.sort_values("std_utc", kind="stable")
    grp = {k: g for k, g in day.groupby(["dep", "arr"], sort=False)}
    rows = []
    for (s, X), outs in grp.items():
        if (size.get(s, 0), X) < (size.get(X, 0), s) or (X, s) not in grp:
            continue
        ins = grp[(X, s)]
        in_std = ins.std_min.to_numpy(); used = np.zeros(len(ins), bool)
        I = ins[["is_int", "lf", "f_route", "y", "reg"]].to_numpy(object)
        for o_sta, o_int, o_lf, o_f, o_y, o_reg in outs[["sta_min", "is_int", "lf", "f_route", "y", "reg"]].itertuples(index=False):
            ok = np.flatnonzero((in_std >= o_sta + 20) & ~used)
            if len(ok) == 0:
                continue
            k = ok[0]; used[k] = True
            b_int, b_lf, b_f, b_y, b_reg = I[k]
            rows.append(dict(s=s, X=X, x_closed=bool(xshare.get(X, 0) >= FORCED_THR and size.get(X, 0) >= FLOOR), is_int=int(o_int or b_int), lf_sum=o_lf + b_lf, f_out=o_f, f_back=b_f,
                             y_out=o_y, y_back=b_y,
                             same_reg=(o_reg == b_reg) if (o_y == 0 and b_y == 0 and pd.notna(o_reg)) else np.nan))
    return pd.DataFrame(rows)


def route_cost(n, f, base, P):
    return n * base * (1 - min(P["MAXRED"], P["RED"] * (f - n)))


def prep(C: pd.DataFrame):
    """numpy arrays for fast cost evaluation of arbitrary cycle sets."""
    codes, uniq = pd.factorize(C.X)
    g = C.assign(code=codes).groupby("code")
    base = g.is_int.max().map(BASE).to_numpy(float)
    return codes, C.lf_sum.to_numpy(float), base, g.f_out.first().to_numpy(float), g.f_back.first().to_numpy(float), len(uniq)


def set_cost_batch(A, chosen: np.ndarray, P) -> np.ndarray:
    """chosen: (R, N) bool -> (R,) modelled cost. Same formula as route_cost, vectorised."""
    codes, lf, base, fo, fb, D = A
    onehot = np.zeros((len(codes), D)); onehot[np.arange(len(codes)), codes] = 1
    n = chosen.astype(float) @ onehot  # (R, D)
    rc = lambda f: n * base * (1 - np.minimum(P["MAXRED"], P["RED"] * (f - n)))  # noqa: E731
    return (rc(fo) + rc(fb)).sum(1) + P["FULL"] * (chosen.astype(float) @ lf)


def set_cost(C: pd.DataFrame, chosen: np.ndarray, P, A=None) -> float:
    return float(set_cost_batch(A if A is not None else prep(C), chosen[None, :], P)[0])


def tables(C, P):
    """per destination: cost of cutting the m lowest-load cycles, m = 0..n."""
    T = {}
    for X, cx in C.groupby("X"):
        base = BASE[int(cx.is_int.max())]; lf = np.sort(cx.lf_sum.to_numpy()); pre = np.concatenate([[0], np.cumsum(lf)])
        T[X] = np.array([route_cost(m, cx.f_out.iloc[0], base, P) + route_cost(m, cx.f_back.iloc[0], base, P) + P["FULL"] * pre[m]
                         for m in range(len(lf) + 1)])
    return T


def greedy(T, K):
    m = {X: 0 for X in T}
    h = [(T[X][1] - T[X][0], X) for X in T if len(T[X]) > 1]; heapq.heapify(h)
    for _ in range(K):
        d, X = heapq.heappop(h); m[X] += 1
        if m[X] + 1 < len(T[X]):
            heapq.heappush(h, (T[X][m[X] + 1] - T[X][m[X]], X))
    return m, sum(T[X][m[X]] for X in T)


def cpsat(T, K):
    md = cp_model.CpModel(); z = {}
    for X, t in T.items():
        z[X] = [md.NewBoolVar(f"{X}_{i}") for i in range(len(t))]; md.AddExactlyOne(z[X])
    md.Add(sum(i * v for X in T for i, v in enumerate(z[X])) == K)
    md.Minimize(sum(int(round(T[X][i])) * v for X in T for i, v in enumerate(z[X])))
    sv = cp_model.CpSolver(); sv.parameters.max_time_in_seconds = 10; sv.parameters.num_workers = 4
    st = sv.Solve(md)
    return sv.ObjectiveValue(), sv.StatusName(st), sv.WallTime()


def chosen_from(C, m):
    ch = np.zeros(len(C), bool)
    for X, k in m.items():
        if k:
            idx = C.index[C.X == X]; order = C.loc[idx].lf_sum.argsort().to_numpy()[:k]; ch[C.index.get_indexer(idx[order])] = True
    return ch


def main():
    t0 = time.perf_counter()
    L, fill = load()
    cdays = L[L.y.eq(1)].date.unique()
    rows, pair_check = [], []
    by_day = dict(tuple(L.groupby("date")))
    days = sorted(cdays)
    for i, d in enumerate(days):
        if i % 50 == 0:
            print(f"progress day {i}/{len(days)} instances={len(rows)} t={time.perf_counter() - t0:.0f}s", flush=True)
        C_all = cycles(by_day[d])
        if C_all.empty:
            continue
        pair_check.append(C_all.same_reg.dropna())
        for s, C in C_all.groupby("s"):
            C = C.reset_index(drop=True)
            n_forced = 0
            if FORCED:  # cycles to closed destinations are fixed; optimise only the discretionary rest
                n_forced = int((C.x_closed & C.y_out.eq(1) & C.y_back.eq(1)).sum())
                C = C[~C.x_closed].reset_index(drop=True)
                if C.empty:
                    continue
            act = (C.y_out.eq(1) & C.y_back.eq(1)).to_numpy()
            K = int(act.sum())
            if K == 0 or K == len(C):
                continue
            rec = dict(date=pd.Timestamp(d).date(), station=s, n_cycles=len(C), K=K, n_dest=C.X.nunique(),
                       partial_cycles=int((C.y_out != C.y_back).sum()), forced_cycles=n_forced)
            A = prep(C)
            base_row = np.r_[np.ones(K, bool), np.zeros(len(C) - K, bool)]
            RND = np.array([RNG.permutation(base_row) for _ in range(N_RANDOM)])
            for name, P in SENS.items():
                T = tables(C, P); m, opt = greedy(T, K); g = chosen_from(C, m)
                a = set_cost(C, act, P, A)
                rnd = float(set_cost_batch(A, RND, P).mean())
                rec.update({f"{name}_actual": a, f"{name}_opt": opt, f"{name}_random": rnd,
                            f"{name}_p_at_k": (g & act).sum() / K})
                if name == "default":
                    ov, st, wt = cpsat(T, K)
                    rec.update(cpsat_obj=ov, cpsat_status=st, cpsat_s=round(wt, 4), greedy_eq_cpsat=abs(ov - round(opt)) <= len(T) + 1)
            rec["random_p_at_k"] = K / len(C)
            rows.append(rec)
    R = pd.DataFrame(rows)
    E = pd.read_csv(ROOT / "reports/eda/events_v2.csv", parse_dates=["start", "end"])
    R["date"] = pd.to_datetime(R.date); R["event"] = "none"
    for r in E.itertuples():
        R.loc[R.date.between(r.start, r.end), "event"] = r.event_id
    R.to_csv(OUT / "instances.csv", index=False)
    pc = pd.concat(pair_check)
    summ = {"forced_mode": FORCED, "floor_post_hoc": FLOOR, "forced_cycles_total": int(R.forced_cycles.sum()), "instances": len(R), "cycles": int(R.n_cycles.sum()), "K_total": int(R.K.sum()),
            "partial_cycle_share": round(R.partial_cycles.sum() / R.n_cycles.sum(), 4),
            "pairing_same_tail_share_operated": round(float(pc.mean()), 4), "pairing_checked": int(len(pc)),
            "lf_fill_value_median_operated": round(fill, 4),
            "greedy_equals_cpsat_share": round(float(R.greedy_eq_cpsat.mean()), 4),
            "cpsat_status": R.cpsat_status.value_counts().to_dict(), "cpsat_wall_s_max": float(R.cpsat_s.max()),
            "random_p_at_k": round(R.random_p_at_k.mean(), 4)}

    def block(D):
        out = {}
        for n in SENS:
            ra, ac, op = D[f"{n}_random"].sum(), D[f"{n}_actual"].sum(), D[f"{n}_opt"].sum()
            out[n] = {"p_at_k": round(D[f"{n}_p_at_k"].mean(), 4),
                      "realised_share_of_modelled_saving": round((ra - ac) / (ra - op), 4) if ra > op else None,
                      "actual_vs_random": round(ac / ra, 4), "opt_vs_actual": round(op / ac, 4)}
        out["random_p_at_k"] = round(D.random_p_at_k.mean(), 4); out["instances"] = len(D)
        return out
    summ["all"] = block(R)
    summ["per_event"] = {e: block(D) for e, D in R.groupby("event") if len(D) >= 5}
    big = R[R.event != "none"].event.value_counts().idxmax()
    summ["excl_largest_event"] = {"excluded": big, **block(R[R.event != big])}
    summ["runtime_s"] = round(time.perf_counter() - t0, 1)
    (OUT / "summary.json").write_text(json.dumps(summ, indent=1, default=str), encoding="utf-8")
    ledger.append("experiments", {
        "title": ("O2 cut-target, closed destinations fixed (>=80% dep cancelled network-wide)" if FORCED else "O1 v2 cut-target cycle cancellation vs IndiGo actual (modelled, retrospective)"), "status": "completed",
        "category": "experimentally_validated", "dataset_version": "v1.1", "code_version": ledger.code_version(),
        "question": "Does IndiGo's stated cost model reproduce its actual choices; how much modelled saving does history leave?",
        "params": SENS, "results": {k: v for k, v in summ.items() if k != "per_event"},
        "caveats": "cost semantics UNVERIFIED (A-005); decision time unknown; no connections/crew/curfew/tails; load term relies on ambiguous pax timing; cycle pairing heuristic",
        "results_path": str(OUT.relative_to(ROOT)), "reproduce": "python research/opt_o1.py"})
    print(json.dumps({k: v for k, v in summ.items() if k != "per_event"}, indent=1, default=str))
    print(pd.DataFrame({e: {"n": v["instances"], "p@k": v["default"]["p_at_k"], "rand": v["random_p_at_k"],
                            "realised": v["default"]["realised_share_of_modelled_saving"],
                            "realised_noload": v["no_load_term"]["realised_share_of_modelled_saving"]}
                        for e, v in summ["per_event"].items()}).T.to_string())


if __name__ == "__main__":
    main()
