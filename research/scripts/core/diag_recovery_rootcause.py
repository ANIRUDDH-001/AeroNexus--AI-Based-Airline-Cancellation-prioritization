"""E-CORE-10 (registered E-059): root cause of zero recovery plans on the E-CORE-07i benchmark (CONFIDENTIAL, local).

For each of the 10 network-wide decision-time snapshots: tail coverage, cycle eligibility, EXHAUSTIVE evaluation of every
generated same-tail round trip (no quota, no beam) on two independent draw sets + deterministic + hindsight (realised
primary departure shocks recovered by sequential inversion through the kernel), best exact per-tail subset, and route
coupling of the cancellation cost. Absolute cost values are never printed or stored: only ratios, signs and counts.
"""
from __future__ import annotations

import itertools
import json
import sys
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import numpy as np

ROOT = __import__("pathlib").Path(__import__("os").environ.get("AERONEXUS_CONFIDENTIAL_ROOT") or __import__("pathlib").Path.home() / "AeroNexus-Confidential")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "packages" / "core"))
sys.path.insert(0, str(ROOT / "research"))
import ledger  # noqa: E402
import runtime  # noqa: E402
from aeronexus_core.adapters.canonical import snapshot_for_day  # noqa: E402
from aeronexus_core.contracts.types import LegStatus, TailProvenance  # noqa: E402
from aeronexus_core.costs.cancel import CancelParams  # noqa: E402
from aeronexus_core.costs.delay import DelayParams  # noqa: E402
from aeronexus_core.costs.registry import interpretation  # noqa: E402
from aeronexus_core.forecast.calibration import GRID, group_keys  # noqa: E402
from aeronexus_core.network.propagate import run_chains  # noqa: E402
from aeronexus_core.network.simulate import scenario_uniforms  # noqa: E402
from aeronexus_core.network.state import e0_utc  # noqa: E402
from aeronexus_core.recovery.search import MAX_PER_TAIL, QUOTA, _Costing, tail_stress  # noqa: E402
from aeronexus_core.service import CoreService  # noqa: E402

OUT = ROOT / "experiments/CORE_10_recovery_rootcause"
DAYS = [date(2026, 1, 14), date(2026, 1, 28), date(2026, 2, 18), date(2026, 3, 2), date(2026, 3, 3)]
HOURS = (5, 12)
S = 32
SEED_A, SEED_B = 11, 7919 + 11
INTERP = "experimental_delay_cancel_v1"


def q(x, ps=(0.5, 0.9, 0.99, 1.0)):
    x = np.asarray(x, float)
    return {f"p{int(p * 100)}": round(float(np.quantile(x, p)), 4) for p in ps} if len(x) else None


def tail_costs(cost, prep, chains, U, mode):
    return np.stack([cost.chain_cost(r.legs, r.dep) for r in run_chains(prep, chains, [{} for _ in chains], U, mode)])


def cdf_u(table, resid, base):
    """u with table.quantile_at(u, base, 0) == resid (clipped to the grid)."""
    out = np.empty(len(resid))
    keys = group_keys(np.zeros(len(base), int), base)
    for k in np.unique(keys):
        m = keys == k
        row = table._qrow(int(k), 0)
        out[m] = np.interp(resid[m], row, GRID, left=GRID[0], right=GRID[-1])
    return out


def oracle_uniforms(ctx, actual_dep, mode, passes=14):
    """Sequential inversion: after pass p every leg at chain position < p reproduces its realised departure."""
    prep, st = ctx.prep, ctx.st
    tails = sorted(st.chains)
    chains = [np.asarray(st.chains[t]) for t in tails]
    U = np.full((1, st.n), 0.5)
    for _ in range(passes):
        res = run_chains(prep, chains, [{} for _ in chains], U, mode)
        changed = 0
        for r in res:
            for p, i in enumerate(r.legs):
                i = int(i)
                if r.kind[p] == "obs" or not np.isfinite(actual_dep[i]):
                    continue
                if r.kind[p] == "h1":
                    base, tab = float(r.inherited[0, p] + prep.phys.c + r.residual[0, p]), prep.noise
                else:
                    base, tab = float(prep.base_h0[i]), prep.noise_h0
                if tab is None:
                    continue
                u = float(cdf_u(tab, np.array([actual_dep[i] - base]), np.array([base]))[0])
                if abs(u - U[0, i]) > 1e-9:
                    changed += 1
                    U[0, i] = u
        if not changed:
            break
    res = run_chains(prep, chains, [{} for _ in chains], U, mode)
    err = [abs(r.dep[0, p] - actual_dep[int(i)]) for r in res for p, i in enumerate(r.legs)
           if r.kind[p] != "obs" and np.isfinite(actual_dep[int(i)])]
    return U, {"legs": len(err), "mae_min": round(float(np.mean(err)), 3) if err else None,
               "share_within_1min": round(float(np.mean(np.array(err) <= 1.0)), 4) if err else None}


def run_one(svc, d, h):
    s = snapshot_for_day(d, e0_utc(d) + timedelta(hours=h), cancel_reveal="at_std", retrospective_tail=False)
    si, n_inf = svc.with_inferred_tails(s)
    ctx = svc.context(si)
    st, prep, mode = ctx.st, ctx.prep, ctx.mode
    it = interpretation(svc.costs, INTERP)
    cost = _Costing(ctx, DelayParams.from_interpretation(it), CancelParams.from_interpretation(it))
    legs = {g.leg_id: g for g in si.legs}
    lid = st.L.leg_id.to_numpy(object)
    thr = svc.recon_threshold
    fut = [g for g in si.legs if g.status == LegStatus.SCHEDULED and g.std_utc > s.as_of_utc]
    prov = Counter("none" if g.tail_id is None else
                   ("inferred_ge_thr" if (g.tail_confidence or 0) >= thr else "inferred_lt_thr")
                   if g.tail_provenance == TailProvenance.INFERRED else g.tail_provenance.value for g in fut)
    chained = {int(i) for ch in st.chains.values() for i in ch}
    row = {"day": str(d), "asof_h_ist": h, "future_legs": len(fut), "tail_provenance_future": dict(prov),
           "future_legs_in_chains": sum(st.leg_index[g.leg_id] in chained for g in fut), "inferred_applied": n_inf}
    # ---- candidates exactly as the search generates them (no quota)
    cyc, rej = {}, Counter()
    for t, ch in st.chains.items():
        for p in range(len(ch) - 1):
            a, b = int(ch[p]), int(ch[p + 1])
            ga, gb = legs[lid[a]], legs[lid[b]]
            if not (ga.origin == gb.destination and ga.destination == gb.origin and ga.origin != ga.destination):
                continue
            if not (ga.status == LegStatus.SCHEDULED and ga.std_utc > s.as_of_utc and gb.status == LegStatus.SCHEDULED):
                continue
            if any(g.tail_provenance == TailProvenance.INFERRED and (g.tail_confidence or 0) < thr for g in (ga, gb)):
                rej["TAIL_INFERENCE_BELOW_THRESHOLD"] += 1
                continue
            cyc.setdefault(t, []).append((a, b))
    allc = [(t, c) for t, cs in cyc.items() for c in cs]
    row["cycles_generated"] = len(allc) + sum(rej.values())
    row["cycles_rejected"] = dict(rej)
    row["cycles_beyond_quota"] = max(0, len(allc) - QUOTA)
    # schedule-level round trips that no tail chain links (lost to reconstruction): A->B then B->A, same ops day
    nochain = [g for g in fut if st.leg_index[g.leg_id] not in chained]
    out_by = Counter((g.origin, g.destination) for g in nochain)
    row["unchained_future_legs"] = len(nochain)
    row["unchained_reverse_route_pairs"] = sum(min(n, out_by.get((b, a), 0)) for (a, b), n in out_by.items() if a < b)
    if not allc:
        return row
    tails = sorted(cyc)
    UA, UB = scenario_uniforms(st.n, S, SEED_A), scenario_uniforms(st.n, S, SEED_B)
    # actual departures (hindsight) from an end-of-day snapshot of the same day
    late = snapshot_for_day(d, e0_utc(d) + timedelta(hours=40), cancel_reveal="at_std", retrospective_tail=False)
    lctx = svc.context(late)
    act = np.full(st.n, np.nan)
    for g in fut:
        j = lctx.st.leg_index.get(g.leg_id)
        if j is not None:
            act[st.leg_index[g.leg_id]] = lctx.prep.obs_dep[j]
    del lctx
    t0 = time.perf_counter()
    UO, rep_err = oracle_uniforms(ctx, act, mode)
    row["oracle_reproduction"] = rep_err | {"seconds": round(time.perf_counter() - t0, 1)}
    chains, keys = [], []
    for t in tails:
        base = np.asarray(st.chains[t], int)
        cs = cyc[t]
        subsets = [()]
        for k in range(1, min(MAX_PER_TAIL, len(cs)) + 1):
            subsets += [c for c in itertools.combinations(cs, k) if len({x for y in c for x in y}) == 2 * k]
        for comb in subsets:
            rm = {x for c in comb for x in c}
            chains.append(np.array([i for i in base if int(i) not in rm], int))
            keys.append((t, comb))
    vals = {}
    t_screen = time.perf_counter()
    single_chains = [c for c, (t, comb) in zip(chains, keys) if len(comb) <= 1]
    tail_costs(cost, prep, single_chains, UA[:4], mode)
    row["exact_single_screen_seconds_S4"] = round(time.perf_counter() - t_screen, 3)
    for nm, U in (("A", UA), ("B", UB), ("det", None), ("oracle", UO), ("X", tail_stress(UA))):
        C = tail_costs(cost, prep, chains, U, mode)  # (n_chains, S)
        vals[nm] = C.mean(axis=1)
        if nm == "A":
            sdA = C.std(axis=1, ddof=1) if C.shape[1] > 1 else np.zeros(len(C))
    base_idx = {t: keys.index((t, ())) for t in tails}
    singles, subsets_best = [], []
    for k_i, (t, comb) in enumerate(keys):
        if not comb:
            continue
        cc = cost.cancel([lid[x] for c in comb for x in c])
        sav = {nm: float(vals[nm][base_idx[t]] - vals[nm][k_i]) for nm in vals}
        rec = {"tail": t, "k": len(comb), "cancel": cc["total"], "lf_share": cc["load_factor"] / cc["total"] if cc["total"] else None,
               **{f"sav_{nm}": v for nm, v in sav.items()}}
        (singles if len(comb) == 1 else subsets_best).append(rec)
    allrec = singles + subsets_best

    def net(r, nm):
        return r[f"sav_{nm}"] - r["cancel"]

    pos = {nm: sum(net(r, nm) > 0 for r in allrec) for nm in ("A", "B", "det", "oracle", "X")}
    ranked = sorted(singles, key=lambda r: -net(r, "A"))
    row["hindsight_positive_singles"] = [{"exante_ratio_A": round(r["sav_A"] / r["cancel"], 4),
                                          "exante_rank_of_singles": ranked.index(r) + 1, "n_singles": len(singles),
                                          "stress_ratio_X": round(r["sav_X"] / r["cancel"], 4),
                                          "hindsight_ratio": round(r["sav_oracle"] / r["cancel"], 4)}
                                         for r in singles if net(r, "oracle") > 0]
    row["stress_best_single_ratio_X"] = round(max(r["sav_X"] / r["cancel"] for r in singles if r["cancel"] > 0), 4)
    # would the shipped quota (largest baseline tail delay cost first) have kept the ex-ante best single?
    bt = {t: float(vals["A"][base_idx[t]]) for t in tails}
    qorder = sorted([(t, c) for t in tails for c in cyc[t]], key=lambda tc: (-bt[tc[0]], tc[0], tc[1]))
    kept_tails = {t for t, _c in qorder[:QUOTA]}
    row["exante_best_single_tail_within_quota"] = ranked[0]["tail"] in kept_tails if ranked else None
    both = [r for r in allrec if net(r, "A") > 0 and net(r, "B") > 0]
    ratio = np.array([r["sav_A"] / r["cancel"] for r in singles if r["cancel"] > 0])
    ratio_or = np.array([r["sav_oracle"] / r["cancel"] for r in singles if r["cancel"] > 0])
    na, nb = np.array([net(r, "A") for r in allrec]), np.array([net(r, "B") for r in allrec])
    row.update({
        "n_single_cycles": len(singles), "n_multi_cycle_subsets": len(subsets_best),
        "n_positive_net": pos, "n_positive_net_on_both_draw_sets": len(both),
        "saving_over_cancel_ratio_singles_A": q(ratio), "saving_over_cancel_ratio_singles_oracle": q(ratio_or),
        "breakeven_cancel_cost_multiplier_best_single_A": round(float(ratio.max()), 4) if len(ratio) else None,
        "breakeven_cancel_cost_multiplier_best_single_oracle": round(float(ratio_or.max()), 4) if len(ratio_or) else None,
        "share_singles_with_positive_saving_A": round(float(np.mean([r["sav_A"] > 0 for r in singles])), 4),
        "deterministic_vs_A_saving_corr": round(float(np.corrcoef([r["sav_det"] for r in singles], [r["sav_A"] for r in singles])[0, 1]), 4) if len(singles) > 2 else None,
        "search_vs_holdout_net_corr": round(float(np.corrcoef(na, nb)[0, 1]), 4) if len(na) > 2 else None,
        "search_vs_holdout_sign_agreement": round(float(np.mean(np.sign(na) == np.sign(nb))), 4),
        "per_draw_sd_over_mean_saving_A": q([sd / abs(r["sav_A"]) for sd, r in zip(sdA[[i for i, (t, c) in enumerate(keys) if len(c) == 1]], singles) if r["sav_A"]]),
        "load_factor_share_of_cancel_cost": q([r["lf_share"] for r in singles if r["lf_share"] is not None]),
    })
    # route coupling: does cancelling two top singles on the same route cost less than the two singles?
    top = sorted(singles, key=lambda r: -(r["sav_A"] - r["cancel"]))[:40]
    coup = []
    lid_of = {(r["tail"]): r for r in top}
    for r1, r2 in itertools.combinations(top, 2):
        if r1["tail"] == r2["tail"]:
            continue
        c1 = [lid[x] for c in cyc[r1["tail"]] for x in c][:2]
        c2 = [lid[x] for c in cyc[r2["tail"]] for x in c][:2]
        if {cost.leg_info[x]["route"][:2] for x in c1} & {cost.leg_info[x]["route"][:2] for x in c2}:
            joint = cost.cancel(c1 + c2)["total"]
            coup.append(joint / (cost.cancel(c1)["total"] + cost.cancel(c2)["total"]))
    del lid_of
    row["same_route_pair_joint_over_sum_cancel"] = q(coup) if coup else None
    # can coupling flip the sign? best two-tail combination net on draw set A with exact joint cancellation
    best_pair = None
    for r1, r2 in itertools.combinations(top[:20], 2):
        if r1["tail"] == r2["tail"]:
            continue
        c1 = [lid[x] for c in cyc[r1["tail"]][:1] for x in c]
        c2 = [lid[x] for c in cyc[r2["tail"]][:1] for x in c]
        v = r1["sav_A"] + r2["sav_A"] - cost.cancel(c1 + c2)["total"]
        best_pair = v if best_pair is None else max(best_pair, v)
    row["best_two_tail_combination_net_positive_A"] = None if best_pair is None else bool(best_pair > 0)
    row["best_single_net_sign"] = {nm: bool(max(net(r, nm) for r in allrec) > 0) for nm in ("A", "B", "det", "oracle", "X")}
    return row


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    with runtime.Job("J-CORE-10-rootcause", "E-CORE-10", len(DAYS) * len(HOURS), "snapshots", [str(OUT)], 3000, 3000) as job:
        svc = CoreService.from_env()
        for d in DAYS:
            for h in HOURS:
                r = run_one(svc, d, h)
                rows.append(r)
                svc._ctx.clear()  # bound memory: one snapshot context (+ its end-of-day context) at a time
                print(json.dumps(r, default=str), flush=True)
                job.tick(stage=f"{d} {h}")
        summ = {"runs": rows, "S": S, "seeds": [SEED_A, SEED_B], "interpretation": INTERP}
        runtime.atomic_write(OUT / "summary.json", json.dumps(summ, indent=1, default=str))
        agg = {"runs": len(rows),
               "runs_with_any_candidate_positive_on_both_draw_sets": sum(r.get("n_positive_net_on_both_draw_sets", 0) > 0 for r in rows),
               "runs_with_any_candidate_positive_in_hindsight": sum(r.get("best_single_net_sign", {}).get("oracle", False) for r in rows),
               "max_breakeven_multiplier_A": max((r.get("breakeven_cancel_cost_multiplier_best_single_A") or 0) for r in rows),
               "max_breakeven_multiplier_oracle": max((r.get("breakeven_cancel_cost_multiplier_best_single_oracle") or 0) for r in rows)}
        ledger.append("experiments", {
            "title": "E-CORE-10 recovery root-cause diagnostic (zero plans on 10 benchmark runs) - run 2 adds hindsight ranks, 2x tail stress, exact single-cycle screen timing; supersedes run 1 summary file", "status": "completed",
            "category": "experimentally_validated", "preregistered": True, "registration": "E-059",
            "executed_at": runtime._now(), "code_version": ledger.code_version(), "results": agg,
            "results_path": "experiments/CORE_10_recovery_rootcause/summary.json",
            "reproduce": "python research/core/diag_recovery_rootcause.py",
            "caveats": "retrospective F4 days; hindsight oracle reproduces realised DEPARTURES with scheduled block times "
                       "(arrival noise not modelled); costs under the experimental interpretation (solver_units_unverified)"})
        print(json.dumps(agg), flush=True)


if __name__ == "__main__":
    main()
