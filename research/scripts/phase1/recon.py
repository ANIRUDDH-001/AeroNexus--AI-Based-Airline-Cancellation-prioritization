"""Experiment R: reconstruct which aircraft (tail) a leg was planned on when its tail is unknown.

Ground truth is only available for OPERATED legs, so we mask operated legs and try to recover the tail that
flew them. Recovering the operated tail is NOT proof of recovering the original planned tail (OCC swaps tails).

Methods
  P-weekly   (prospective)  tail that flew the same flight number from the same station 7 days earlier.
  P-line     (prospective)  history d-28..d-1 gives the usual predecessor flight; if that predecessor operated
                            today before the masked leg, take its tail.
  P-vote     (prospective)  P-line, else P-weekly; abstain if neither.
  R-gap      (retrospective) tails whose remaining same-day chain has an idle window at the right station
                            that fits the masked unit (scheduled times, min-turn tolerance); unique -> assign.
  R-global   (retrospective) min-cost assignment of all masked units of a day to feasible tail windows
                            (each window used once); cost = -log(prior) with prior from weekly/line agreement.
Masks: single leg, round trip (A-B-A), block of 4 consecutive legs, and 'mass' (15 % of a day's legs in
round-trip units, mimicking a heavy cancellation day). Day sets: normal days and the top cancellation days.
"""
from __future__ import annotations

import json, sys, time, pathlib
import numpy as np, pandas as pd
from scipy.optimize import linear_sum_assignment

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
TURN_TOL = 20  # minutes: minimum scheduled ground time accepted when fitting a unit into a window
RNG = np.random.default_rng(20261125)


def load() -> tuple[pd.DataFrame, pd.DataFrame]:
    L = pd.read_parquet(ROOT / "data/canonical/legs_v1.parquet",
                        columns=["record_id", "date", "flt", "suff", "dep", "arr", "std_utc", "sta_utc", "reg",
                                 "movement_class", "is_final_movement", "ac_type_planned", "ac_owner"])
    for c in ("std_utc", "sta_utc"):  # canonical times are tz-aware UTC; work in naive UTC throughout
        if getattr(L[c].dt, "tz", None) is not None:
            L[c] = L[c].dt.tz_convert("UTC").dt.tz_localize(None)
    op = L[L.movement_class.isin(["operated", "diverted"]) & L.reg.notna() & L.is_final_movement].copy()
    op = op.sort_values(["reg", "std_utc"]).reset_index(drop=True)
    op["date"] = pd.to_datetime(op.date)
    cn = L[L.movement_class.eq("cancelled")].copy()
    cn["date"] = pd.to_datetime(cn.date)
    return op, cn


def history_tables(op: pd.DataFrame):
    """(flt,dep,date)->reg and predecessor pairs with dates."""
    key_reg = dict(zip(zip(op.flt, op.dep, op.date), op.reg))
    prev = op.groupby("reg")[["flt", "dep", "date"]].shift()
    same_day = prev.date.eq(op.date)
    pairs = pd.DataFrame({"flt": op.flt, "dep": op.dep, "pflt": prev.flt, "pdep": prev.dep, "date": op.date})[same_day]
    return key_reg, pairs


def line_prior(pairs: pd.DataFrame, day: pd.Timestamp) -> dict:
    h = pairs[(pairs.date < day) & (pairs.date >= day - pd.Timedelta(days=28))]
    c = h.groupby(["flt", "dep", "pflt", "pdep"]).size().rename("n").reset_index()
    c = c.sort_values("n", ascending=False).drop_duplicates(["flt", "dep"])
    return {(r.flt, r.dep): (r.pflt, r.pdep) for r in c.itertuples()}


def make_units(day_ops: pd.DataFrame, kind: str, n: int) -> list[list[int]]:
    """Return lists of row indices (consecutive legs of one tail) to mask."""
    units, used = [], set()
    by_tail = {t: g.index.to_list() for t, g in day_ops.groupby("reg")}
    tails = list(by_tail)
    target = n if kind != "mass" else int(0.15 * len(day_ops) / 2)
    tries = 0
    while len(units) < target and tries < target * 50:
        tries += 1
        t = tails[RNG.integers(len(tails))]
        idx = by_tail[t]
        size = {"single": 1, "roundtrip": 2, "block4": 4, "mass": 2}[kind]
        if len(idx) < size + 1:
            continue
        s = int(RNG.integers(0, len(idx) - size + 1))
        u = idx[s:s + size]
        if any(i in used for i in u):
            continue
        if kind in ("roundtrip", "mass"):
            a, b = day_ops.loc[u[0]], day_ops.loc[u[1]]
            if not (a.arr == b.dep and b.arr == a.dep):
                continue
        units.append(u)
        used.update(u)
    return units


def windows(rem: pd.DataFrame, ac_by_tail: dict) -> pd.DataFrame:
    """Idle windows per tail: (tail, station, from_t, to_t) between consecutive remaining legs, plus open
    start/end of day windows."""
    rows = []
    for t, g in rem.groupby("reg"):
        g = g.sort_values("std_utc")
        arr, sta, dep, std = g.arr.to_numpy(), g.sta_utc.to_numpy(), g.dep.to_numpy(), g.std_utc.to_numpy()
        rows.append((t, None, dep[0], pd.Timestamp("1970-01-01"), std[0]))  # before first leg (station = first dep)
        for i in range(len(g) - 1):
            rows.append((t, arr[i], dep[i + 1], sta[i], std[i + 1]))
        rows.append((t, arr[-1], None, sta[-1], pd.Timestamp("2100-01-01")))
    return pd.DataFrame(rows, columns=["reg", "in_station", "out_station", "free_from", "free_to"])


def fits(w: pd.DataFrame, unit: pd.DataFrame) -> pd.Series:
    first, last = unit.iloc[0], unit.iloc[-1]
    tol = pd.Timedelta(minutes=TURN_TOL)
    ok_in = (w.in_station.isna() & w.out_station.notna()) | (w.in_station == first.dep)
    ok_out = w.out_station.isna() | (w.out_station == last.arr)
    # window opening at day start: the unit must end where the next leg starts; closing window: unit starts where tail is
    ok_start = ~w.in_station.isna() | (w.out_station == last.arr)
    ok_t = (w.free_from + tol <= first.std_utc) & (last.sta_utc + tol <= w.free_to)
    return ok_in & ok_out & ok_start & ok_t


def run(kinds=("single", "roundtrip", "block4", "mass"), n_normal=40, n_disrupt=20, per_day=40) -> dict:
    t0 = time.perf_counter()
    op, cn = load()
    key_reg, pairs = history_tables(op)
    cpd = cn.groupby("date").size()
    all_days = sorted(op.date.unique())
    eligible = [d for d in all_days if d >= all_days[0] + pd.Timedelta(days=35)]
    disrupt = [d for d in cpd.sort_values(ascending=False).index if d in set(eligible)][:n_disrupt]
    quiet = [d for d in eligible if cpd.get(d, 0) < 10]
    normal = list(RNG.choice(quiet, size=min(n_normal, len(quiet)), replace=False))
    results = []
    for dset, days in (("normal", normal), ("disruption", disrupt)):
        for d in days:
            d = pd.Timestamp(d)
            day_ops = op[op.date == d]
            prior = line_prior(pairs, d)
            for kind in kinds:
                units = make_units(day_ops, kind, per_day)
                if not units:
                    continue
                masked = sorted(i for u in units for i in u)
                rem = day_ops.drop(index=masked)
                W = windows(rem, None)
                rem_key = dict(zip(zip(rem.flt, rem.dep), rem.reg))
                rem_std = dict(zip(zip(rem.flt, rem.dep), rem.std_utc))
                unit_rows, cost_rows = [], []
                for u in units:
                    U = day_ops.loc[u]
                    truth = U.reg.iloc[0]
                    f0 = U.iloc[0]
                    pw = key_reg.get((f0.flt, f0.dep, d - pd.Timedelta(days=7)))
                    pl = None
                    pp = prior.get((f0.flt, f0.dep))
                    if pp is not None and pp in rem_key and rem_std[pp] < f0.std_utc:
                        pl = rem_key[pp]
                    pv = pl or pw
                    ok = fits(W, U)
                    cand = W[ok]
                    cand_tails = list(dict.fromkeys(cand.reg))
                    rg = cand_tails[0] if len(cand_tails) == 1 else None
                    unit_rows.append(dict(day=d, dset=dset, kind=kind, n_legs=len(u), truth=truth, P_weekly=pw,
                                          P_line=pl, P_vote=pv, R_gap=rg, n_cand=len(cand_tails),
                                          truth_in_cand=truth in cand_tails))
                    for wi, r in cand.iterrows():
                        pr = 0.05 + 0.6 * (r.reg == pl) + 0.35 * (r.reg == pw)
                        cost_rows.append((len(unit_rows) - 1, wi, r.reg, -np.log(pr)))
                # global assignment over windows
                if cost_rows:
                    cr = pd.DataFrame(cost_rows, columns=["u", "w", "reg", "c"])
                    ui = {v: i for i, v in enumerate(sorted(cr.u.unique()))}
                    wi = {v: i for i, v in enumerate(sorted(cr.w.unique()))}
                    BIG = 1e6
                    M = np.full((len(ui), len(wi) + len(ui)), BIG)
                    M[:, len(wi):] = np.eye(len(ui)) * 0 + 50.0  # abstain column per unit (cost 50)
                    np.fill_diagonal(M[:, len(wi):], 50.0)
                    for r in cr.itertuples():
                        M[ui[r.u], wi[r.w]] = min(M[ui[r.u], wi[r.w]], r.c)
                    rr, cc = linear_sum_assignment(M)
                    wreg = {i: cr[cr.w == w].reg.iloc[0] for w, i in wi.items()}
                    for r_, c_ in zip(rr, cc):
                        k = sorted(ui, key=ui.get)[r_]
                        unit_rows[k]["R_global"] = wreg[c_] if c_ < len(wi) and M[r_, c_] < BIG else None
                results.extend(unit_rows)
    R = pd.DataFrame(results)
    R["R_global"] = R.get("R_global")
    methods = ["P_weekly", "P_line", "P_vote", "R_gap", "R_global"]
    summ = []
    for (dset, kind), g in R.groupby(["dset", "kind"]):
        for m in methods:
            a = g[m].notna()
            c = (g[m] == g.truth) & a
            summ.append(dict(dset=dset, kind=kind, method=m, units=len(g), coverage=round(a.mean(), 4),
                             accuracy=round(c.mean(), 4), cond_accuracy=round(c.sum() / max(a.sum(), 1), 4)))
        summ.append(dict(dset=dset, kind=kind, method="truth_in_feasible_set", units=len(g),
                         coverage=round(g.truth_in_cand.mean(), 4), accuracy=None,
                         cond_accuracy=round(g.n_cand.median(), 1)))
    S = pd.DataFrame(summ)
    out = ROOT / "experiments" / "R1_reconstruction"
    out.mkdir(parents=True, exist_ok=True)
    R.to_parquet(out / "units.parquet", index=False)
    S.to_csv(out / "summary.csv", index=False)
    el = round(time.perf_counter() - t0, 1)
    return {"summary": S, "runtime_s": el, "n_units": len(R), "days": {"normal": len(normal), "disruption": len(disrupt)}}


if __name__ == "__main__":
    res = run()
    pd.set_option("display.width", 200)
    print(res["summary"].to_string(index=False))
    print("runtime_s", res["runtime_s"], "units", res["n_units"], res["days"])
    ledger.append("experiments", {
        "title": "R1 tail reconstruction: 5 methods x 4 masks x normal/disruption days", "status": "completed",
        "category": "experimentally_validated", "dataset_version": "v1", "code_version": ledger.code_version(),
        "question": "How reliably can the tail of a leg with unknown aircraft be recovered?",
        "hypothesis": "Retrospective continuity fit beats pattern priors; accuracy degrades on mass-masking/disruption days.",
        "split": "masked operated legs; prospective methods use only d-28..d-1 history and same-day legs departing earlier",
        "seed": 20261125, "params": {"TURN_TOL": TURN_TOL, "per_day": 40, "n_normal": 40, "n_disrupt": 20},
        "results_path": "experiments/R1_reconstruction/summary.csv", "runtime_s": res["runtime_s"],
        "caveat": "recovers OPERATED tail of masked operated legs; not validated against original planned assignment",
        "reproduce": "python research/recon.py"})
