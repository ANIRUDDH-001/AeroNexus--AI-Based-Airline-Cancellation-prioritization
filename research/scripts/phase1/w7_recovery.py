"""W7 comparative recovery under the controller-directed (cut-target) mode (E-P2-W7-01).

Instances: every (date, station) with >=1 fully cancelled cycle and >=1 operated cycle, FY24-25 + FY25-26 (same as
O1v2; pax gap excluded). K = number of cycles IndiGo actually cut. Policies choose K cycles:
  ACTUAL   IndiGo's historical choice
  OPT      exact optimum of the cancel-cost model (greedy; exactness verified E-P2-W5-01)
  RANDOM   mean of 20 uniform draws
  LOWLOAD  cut the K lowest-load cycles (pax-minimising heuristic)
  FREQ     cut cycles to destinations with most remaining frequencies first (alternatives heuristic), ties by load
  PERSIST  cut cycles on routes with highest trailing-90-day cancellation rate (strictly before the day)
Metrics: cost under default / no_load_term / load_x5 parameter sets, regret vs OPT (%), P@k vs ACTUAL (imitation).
Fair-baseline note: all policies receive the same K (controller-directed); none sees same-day outcomes except ACTUAL.
Part 2 (analytic): delay-vs-cancel break-even under three readings of the unverified delay-cost semantics.
"""
from __future__ import annotations
import sys, pathlib, json
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger, runtime, opt_o1 as o  # noqa: E402

ROOT = runtime.ROOT; OUT = ROOT / "experiments/W7_recovery"; OUT.mkdir(parents=True, exist_ok=True)
SEED = 7; SETS = ["default", "no_load_term", "load_x5"]


def persistence_rates(L):
    d = L.groupby(["dep", "arr", "date"]).y.agg(["sum", "size"])
    dates = pd.date_range(L.date.min(), L.date.max()); out = {}
    for (a, b), g in d.groupby(level=[0, 1]):
        g = g.droplevel([0, 1]).reindex(dates, fill_value=0)
        r = g.rolling(90, min_periods=1).sum().shift(1); out[(a, b)] = (r["sum"] / r["size"].where(r["size"] > 0)).fillna(0.0)
    return out


def main():
    rng = np.random.default_rng(SEED)
    with runtime.Job("J-W7-recovery", "E-P2-W7-01", 3, "stages", ["experiments/W7_recovery/summary.json"], 2400, 3500) as job:
        L, _ = o.load(); PR = persistence_rates(L); job.tick(stage="load+persistence")
        days = sorted(L[L.y.eq(1)].date.unique()); rows = []
        for i, d in enumerate(days):
            Ca = o.cycles(L[L.date.eq(d)])
            for s, C in Ca.groupby("s"):
                C = C.reset_index(drop=True); act = (C.y_out.eq(1) & C.y_back.eq(1)).to_numpy(); K = int(act.sum()); n = len(C)
                if K == 0 or K == n:
                    continue
                pol = {"ACTUAL": act}
                T = o.tables(C, o.SENS["default"]); m, _ = o.greedy(T, K); pol["OPT"] = o.chosen_from(C, m)
                lo = np.zeros(n, bool); lo[np.argsort(C.lf_sum.to_numpy(), kind="stable")[:K]] = True; pol["LOWLOAD"] = lo
                fr = np.zeros(n, bool); fr[np.lexsort((C.lf_sum.to_numpy(), -C.f_out.to_numpy()))[:K]] = True; pol["FREQ"] = fr
                pr = np.array([PR.get((s, x), pd.Series(dtype=float)).get(pd.Timestamp(d), 0.0) for x in C.X])
                pe = np.zeros(n, bool); pe[np.lexsort((C.lf_sum.to_numpy(), -pr))[:K]] = True; pol["PERSIST"] = pe
                R = np.zeros((20, n), bool)
                for j in range(20):
                    R[j, rng.choice(n, K, replace=False)] = True
                row = dict(date=str(pd.Timestamp(d).date()), station=s, n=n, K=K)
                for ps in SETS:
                    P = o.SENS[ps]; A = o.prep(C)
                    if ps != "default":
                        Tp = o.tables(C, P); mp, _ = o.greedy(Tp, K); optp = o.chosen_from(C, mp)
                    else:
                        optp = pol["OPT"]
                    row[f"{ps}_OPT"] = o.set_cost(C, optp, P, A)
                    for nm, ch in pol.items():
                        if nm != "OPT":
                            row[f"{ps}_{nm}"] = o.set_cost(C, ch, P, A)
                    row[f"{ps}_RANDOM"] = float(o.set_cost_batch(A, R, P).mean())
                for nm, ch in pol.items():
                    row[f"pk_{nm}"] = float((ch & act).sum() / K)
                row["pk_RANDOM"] = K / n
                rows.append(row)
            if i % 25 == 0:
                job.beat(stage=f"day {i}/{len(days)}", instances=len(rows))
        D = pd.DataFrame(rows); D.to_csv(OUT / "instances.csv", index=False); job.tick(stage="policies")
        pols = ["ACTUAL", "RANDOM", "LOWLOAD", "FREQ", "PERSIST"]; summ = {"instances": len(D), "K_total": int(D.K.sum())}
        for ps in SETS:
            tot = D[f"{ps}_OPT"].sum()
            summ[ps] = {p: dict(total_cost_rel_opt=round(float(D[f"{ps}_{p}"].sum() / tot), 4),
                                median_regret_pct=round(float(((D[f"{ps}_{p}"] / D[f"{ps}_OPT"].clip(lower=1)) - 1).median() * 100), 2),
                                share_instances_eq_opt=round(float((np.abs(D[f"{ps}_{p}"] - D[f"{ps}_OPT"]) <= 1e-6 * D[f"{ps}_OPT"].clip(lower=1)).mean()), 4))
                        for p in pols}
        summ["p_at_k_vs_actual"] = {p: round(float(D[f"pk_{p}"].mean()), 4) for p in ["OPT", "LOWLOAD", "FREQ", "PERSIST", "RANDOM"]}
        # day-block bootstrap of total-cost ratio ACTUAL/OPT and PERSIST/OPT (default)
        byd = D.groupby("date")[["default_OPT", "default_ACTUAL", "default_PERSIST", "default_LOWLOAD"]].sum(); idx = rng.integers(0, len(byd), (1000, len(byd)))
        for p in ("ACTUAL", "PERSIST", "LOWLOAD"):
            r = byd[f"default_{p}"].to_numpy()[idx].sum(1) / byd.default_OPT.to_numpy()[idx].sum(1)
            summ["default"][p]["ratio_ci95"] = [round(float(np.quantile(r, .025)), 4), round(float(np.quantile(r, .975)), 4)]
        # Part 2: delay vs cancel break-even (domestic cycle = 2 legs, 186 seats, LF from data median)
        P = o.SENS["default"]; lf = float(np.median(L.lf[L.y.eq(0)])); pax = 186 * lf
        cancel_cycle = 2 * 75_000 + P["FULL"] * 2 * lf  # no frequency reduction (f=1); with reductions it is lower
        cancel_cycle_maxred = 2 * 75_000 * (1 - P["MAXRED"]) + P["FULL"] * 2 * lf
        readings = {"per_flight": lambda dmin: 2 * (25_000 + 125 * dmin), "per_pax": lambda dmin: 2 * (25_000 + 125 * dmin * pax),
                    "per_flight_no_base": lambda dmin: 2 * 125 * dmin}
        be = {}
        for nm, f in readings.items():
            grid = np.arange(0, 1441); c = np.array([f(x) for x in grid])
            be[nm] = {"break_even_delay_min_vs_cancel_nored": int(grid[np.argmax(c >= cancel_cycle)]) if (c >= cancel_cycle).any() else None,
                      "break_even_delay_min_vs_cancel_maxred": int(grid[np.argmax(c >= cancel_cycle_maxred)]) if (c >= cancel_cycle_maxred).any() else None}
        summ["delay_vs_cancel"] = {"assumptions": f"domestic out-and-back, both legs delayed equally, seats 186, LF {lf:.3f} (median operated), max allowed delay 5:00 = 300 min",
                                   "cancel_cycle_cost_nored": cancel_cycle, "cancel_cycle_cost_maxred": cancel_cycle_maxred, "readings": be}
        job.tick(stage="metrics")
        runtime.atomic_write(OUT / "summary.json", json.dumps(summ, indent=1, default=str))
        ledger.append("experiments", {"title": "W7 comparative recovery (controller-directed): ACTUAL/OPT/RANDOM/LOWLOAD/FREQ/PERSIST + delay-vs-cancel break-even",
            "status": "completed", "category": "experimentally_validated", "executed_at": runtime._now(), "preregistered": True, "code_version": ledger.code_version(),
            "seed": SEED, "results": summ, "results_path": "experiments/W7_recovery", "reproduce": "python research/w7_recovery.py",
            "caveats": "cost model = unverified-semantics cancel-cost family only; OPT is optimal for THIS model, not for IndiGo's real objective (crew, pax connections, maintenance, curfews absent); lower model cost than ACTUAL is not evidence IndiGo chose badly"})
        print(json.dumps(summ, indent=1, default=str))


if __name__ == "__main__":
    main()
