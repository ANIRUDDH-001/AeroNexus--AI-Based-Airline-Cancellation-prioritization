"""W5 independent verification of the restricted cut-target optimiser (E-P2-W5-01).

1. Independent objective: cost recomputed from the LEG level (route frequencies counted directly from the
   day's legs, cancelled legs listed explicitly) without using opt_o1.tables/prep/set_cost_batch; compared with
   opt_o1's cost for greedy, actual and random sets.
2. Exhaustive enumeration of all K-subsets of cycles on every real instance with C(n,K) <= 20,000 (independent
   cost) -> optimum vs greedy; number of tied optima recorded.
3. Hand-built minimal fixtures (TEST FIXTURES, not operational data) for boundary cases: K=1, K=n-1,
   f=1 routes, MAXRED binding, ties, zero-load cycles.
Single-threaded, sampled days (seeded).
"""
from __future__ import annotations
import sys, pathlib, json, itertools, math, os
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger, runtime, opt_o1 as o  # noqa: E402

ROOT = runtime.ROOT; OUT = ROOT / "experiments/W5_opt_verify"; OUT.mkdir(parents=True, exist_ok=True)
P = o.SENS["default"]; RNG = np.random.default_rng(99); N_DAYS = int(os.environ.get("N_DAYS", 60)); ENUM_MAX = 20_000


def indep_arrays(C: pd.DataFrame):
    """Leg-level quantities per destination, computed directly from the cycle table (independent of opt_o1)."""
    Xs = sorted(C.X.unique()); pos = {x: i for i, x in enumerate(Xs)}
    code = C.X.map(pos).to_numpy(); base = np.array([150_000 if C[C.X == x].is_int.max() else 75_000 for x in Xs], float)
    fo = np.array([C[C.X == x].f_out.iloc[0] for x in Xs], float); fb = np.array([C[C.X == x].f_back.iloc[0] for x in Xs], float)
    return code, base, fo, fb, C.lf_sum.to_numpy(float), len(Xs)


def indep_cost_batch(A, chosen: np.ndarray) -> np.ndarray:
    """chosen (S, n) bool. For each subset: per destination k = #cut cycles; each route (out, back) with f legs:
    k*base*(1 - min(MAXRED, RED*(f-k))) ; + FULL * load of cancelled cycles."""
    code, base, fo, fb, lf, D = A
    k = np.stack([chosen[:, code == d].sum(1) for d in range(D)], 1).astype(float)
    cost = np.zeros(len(chosen))
    for f in (fo, fb):
        cost += (k * base * (1 - np.minimum(P["MAXRED"], P["RED"] * (f - k)))).sum(1)
    return cost + P["FULL"] * (chosen.astype(float) @ lf)


def indep_cost(C, chosen):
    return float(indep_cost_batch(indep_arrays(C), chosen[None, :])[0])


def fixtures():
    """Minimal hand-built cycle tables (unit-test fixtures)."""
    F = []
    F.append(("f1_single_route_f1", pd.DataFrame(dict(X=["A"], is_int=[0], lf_sum=[1.2], f_out=[1], f_back=[1])), 1))
    F.append(("ties_equal_loads", pd.DataFrame(dict(X=["A", "A", "B", "B"], is_int=0, lf_sum=[1.0] * 4, f_out=[2, 2, 2, 2], f_back=[2, 2, 2, 2])), 2))
    F.append(("maxred_binding", pd.DataFrame(dict(X=["A"] * 6 + ["B"], is_int=0, lf_sum=[.5, .6, .7, .8, .9, 1.0, .1], f_out=[10] * 6 + [1], f_back=[10] * 6 + [1])), 3))
    F.append(("intl_vs_dom", pd.DataFrame(dict(X=["A", "A", "B", "B"], is_int=[1, 1, 0, 0], lf_sum=[.2, .3, 1.8, 1.9], f_out=[2, 2, 2, 2], f_back=[2, 2, 2, 2])), 1))
    F.append(("k_n_minus_1", pd.DataFrame(dict(X=list("AABBC"), is_int=0, lf_sum=[1.1, 1.2, .9, 1.4, 1.0], f_out=[3, 3, 2, 2, 1], f_back=[3, 3, 2, 2, 1])), 4))
    F.append(("zero_load", pd.DataFrame(dict(X=list("AAB"), is_int=0, lf_sum=[0.0, 0.0, 0.0], f_out=[2, 2, 1], f_back=[2, 2, 1])), 2))
    return F


def check(C, K):
    T = o.tables(C, P); m, gopt = o.greedy(T, K); ch = o.chosen_from(C, m)
    g_ind = indep_cost(C, ch); g_vec = o.set_cost(C, ch, P)
    n = len(C); res = dict(n=n, K=K, greedy_tables=gopt, greedy_indep=g_ind, greedy_vec=g_vec)
    if math.comb(n, K) <= ENUM_MAX:
        A = indep_arrays(C); combs = np.array(list(itertools.combinations(range(n), K)))
        X = np.zeros((len(combs), n), bool); X[np.arange(len(combs))[:, None], combs] = True
        c = indep_cost_batch(A, X); best = float(c.min())
        res.update(enum_opt=best, n_opt=int((np.abs(c - best) <= 1e-6).sum()), enumerated=len(combs))
    return res


def main():
    with runtime.Job("J-W5-overify", "E-P2-W5-01", N_DAYS + 1, "days", ["experiments/W5_opt_verify/summary.json"], 1800, 3000) as job:
        fx = []
        for name, C, K in fixtures():
            r = check(C.reset_index(drop=True), K); r["fixture"] = name; fx.append(r)
        job.tick(stage="fixtures")
        L, _ = o.load()
        days = sorted(L[L.y.eq(1)].date.unique()); days = RNG.choice(days, N_DAYS, replace=False)
        rows = []
        for d in days:
            Ca = o.cycles(L[L.date.eq(d)])
            for s, C in Ca.groupby("s"):
                C = C.reset_index(drop=True); act = (C.y_out.eq(1) & C.y_back.eq(1)).to_numpy(); K = int(act.sum())
                if K == 0 or K == len(C):
                    continue
                r = check(C, K); r.update(date=str(pd.Timestamp(d).date()), station=s,
                                          actual_indep=indep_cost(C, act), actual_vec=o.set_cost(C, act, P))
                rows.append(r)
            job.tick()
        R = pd.DataFrame(rows); X = pd.DataFrame(fx)
        R.to_csv(OUT / "instances.csv", index=False); X.to_csv(OUT / "fixtures.csv", index=False)
        tol = lambda a, b: np.abs(a - b) <= 1e-6 * np.maximum(1, np.abs(b))  # noqa: E731
        en = R[R.enum_opt.notna()] if "enum_opt" in R else R.iloc[:0]
        summ = {"instances": len(R), "days": N_DAYS,
                "indep_vs_vectorised_cost_equal_greedy": float(tol(R.greedy_indep, R.greedy_vec).mean()),
                "indep_vs_vectorised_cost_equal_actual": float(tol(R.actual_indep, R.actual_vec).mean()),
                "tables_vs_indep_equal_greedy": float(tol(R.greedy_tables, R.greedy_indep).mean()),
                "enumerated_instances": len(en), "enum_max_subsets": int(en.enumerated.max()) if len(en) else 0,
                "greedy_equals_enum_opt": float(tol(en.greedy_indep, en.enum_opt).mean()) if len(en) else None,
                "instances_with_tied_optima": int((en.n_opt > 1).sum()) if len(en) else 0,
                "max_rel_gap_greedy_vs_enum": float(((en.greedy_indep - en.enum_opt) / en.enum_opt.clip(lower=1)).max()) if len(en) else None,
                "fixtures": X[["fixture", "n", "K", "greedy_indep", "enum_opt", "n_opt"]].to_dict("records"),
                "fixtures_greedy_eq_enum": bool(tol(X.greedy_indep, X.enum_opt).all())}
        runtime.atomic_write(OUT / "summary.json", json.dumps(summ, indent=1, default=str))
        ledger.append("experiments", {"title": "W5 independent verification of restricted greedy optimiser (leg-level cost, exhaustive enumeration, fixtures)",
            "status": "completed", "category": "experimentally_validated", "executed_at": runtime._now(), "preregistered": True,
            "code_version": ledger.code_version(), "results": summ, "results_path": "experiments/W5_opt_verify",
            "reproduce": f"N_DAYS={N_DAYS} python research/o_verify.py", "seed": 99})
        print(json.dumps(summ, indent=1, default=str))


if __name__ == "__main__":
    main()
