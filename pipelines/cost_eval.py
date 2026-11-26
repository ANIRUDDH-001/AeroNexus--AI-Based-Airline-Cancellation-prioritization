"""Pre-registered real-data evaluation: exact cut allocation vs the frequency-first baseline (FREQ).

PROTOCOL (fixed before the run; seed 20261126; nothing is dropped from the distribution):
  Days      every distinct event peak day of the Phase II catalogue (disruption days) + 8 seeded random NORMAL days of
            the canonical extract that are > 2 days from any event peak.
  Cutoffs   06:00 and 12:00 IST; action window = cutoff .. 24:00 IST of the same operating day.
  Stations  per (day, cutoff): the 3 stations with the most eligible departures + 2 seeded random stations with >= 8.
  Configs   CYCLE K=1,3,5 and LEG K=3,5; default product ranking (alternatives_mode="plans").
  Path      the product's own allocate() (same eligibility, snapshot masking, verification and consistency checks).
  Outcome   status (OK / INFEASIBLE / ABSTAIN / ERROR) kept for every case; for OK: optimum, FREQ objective (same
            eligible set, target, snapshot, interpretation o1_cancel_family_v1, solver_units_unverified).
  Impact    for EVERY OK case with optimum < FREQ (cap 80, in case order) and for a seeded sample of 30 OK cases with
            optimum == FREQ: deterministic HYBRID_D3C simulation of do-nothing, optimizer rank 1 and FREQ on the
            IDENTICAL snapshot (overnight context + decision-time inferred tails, as in /allocation-impact), decomposed
            into (a) modeled positive departure delay removed with the cancelled legs, (b) change on continuing
            flights, (c) continuity warnings added, (d) other legs whose operated status changed, (e) remaining
            same-day frequency on the affected routes.
AMENDMENT 1 (2026-11-26, after the first run was killed at its 1600 MB RSS cap during the impact phase,
  before any impact result was produced or read; the allocation phase is unchanged and re-run identically):
  (i) impact cases = seeded stratified sample, not "first 80 in case order" (which over-weighted early event days):
      strata (unit_type, K, day kind); round-robin over strata with a per-stratum seeded shuffle, up to 80;
  (ii) cycle actions are built from the optimizer's unit_ids via the unit->legs map (not by slicing a flat leg list);
  (iii) one inferred snapshot held in memory at a time (cases processed grouped by (day, cutoff)).
Interpretation limits: objective values are configured solver units (not money); bookings are masked at the cutoff so
the load-factor term is 0; simulated delays are model expectations on a reconstructed network, not outcomes.

Run (repo root as cwd, PYTHONPATH="packages/core;packages/data;apps/api;.", under the watchdog with --light):
    python -m pipelines.cost_eval     # writes <confidential root>/experiments/cost_eval/
"""
from __future__ import annotations

import json
import random
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from pipelines._root import ROOT_DIR

HERE = ROOT_DIR / "experiments" / "cost_eval"  # outputs stay in the confidential workspace
IST = timezone(timedelta(hours=5, minutes=30))
SEED = 20261126
CONFIGS = [("CYCLE", 1), ("CYCLE", 3), ("CYCLE", 5), ("LEG", 3), ("LEG", 5)]
CUTOFFS = (6, 12)


def q(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def main() -> None:
    from fastapi.testclient import TestClient

    from aeronexus_api import operations as ops
    from aeronexus_api.operations_schemas import AllocationInput
    from aeronexus_core.contracts.types import Action, ActionType, LegStatus, SimulationResult

    rng = random.Random(SEED)
    t_run = time.perf_counter()
    with TestClient(ops.app, base_url="http://127.0.0.1:8000") as client:
        app = ops.app

        def shim():
            return SimpleNamespace(app=app, state=SimpleNamespace(request_id=uuid.uuid4().hex))

        src = client.get("/v1/ready").json()["data"]
        first, last = date.fromisoformat(src["first_day"]), date.fromisoformat(src["last_day"])
        events = client.get("/v1/events").json()["data"]
        peaks = sorted({date.fromisoformat(e["peak"]) for e in events})
        all_days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
        normal_pool = [d for d in all_days if all(abs((d - p).days) > 2 for p in peaks) and d >= first + timedelta(days=30)]
        normal = sorted(rng.sample(normal_pool, min(8, len(normal_pool))))
        days = [(d, "event") for d in peaks] + [(d, "normal") for d in normal]
        print(f"days: {len(peaks)} event + {len(normal)} normal", flush=True)

        cases = []
        snaps = {}
        for d, kind in days:
            for h in CUTOFFS:
                cutoff = datetime(d.year, d.month, d.day, h, tzinfo=IST)
                base = dict(day=d.isoformat(), as_of_utc=cutoff.isoformat(), start_minute=h * 60, end_minute=1440)
                try:
                    snap = ops.decision_snapshot(shim(), d, cutoff)
                except Exception as e:  # recorded, never silently dropped
                    cases.append({"day": str(d), "kind": kind, "cutoff_h": h, "status": "ERROR_SNAPSHOT",
                                  "error": str(getattr(e, "detail", type(e).__name__))})
                    continue
                dep = Counter(g.origin for g in snap.legs
                              if g.status == LegStatus.SCHEDULED and g.std_utc > snap.as_of_utc and g.origin != g.destination)
                top = [s for s, _ in dep.most_common(3)]
                pool = sorted(s for s, n in dep.items() if n >= 8 and s not in top)
                stations = top + sorted(rng.sample(pool, min(2, len(pool))))
                snaps[(d, h)] = snap
                for st in stations:
                    for unit, k in CONFIGS:
                        body = AllocationInput(**base, station=st, cut_target=k, unit_type=unit)
                        row = {"day": str(d), "kind": kind, "cutoff_h": h, "station": st,
                               "station_rank": "top3" if st in top else "random", "unit_type": unit, "K": k}
                        t0 = time.perf_counter()
                        try:
                            _, res = ops.allocate(shim(), body)
                        except Exception as e:
                            row.update(status="ERROR", error=str(getattr(e, "detail", type(e).__name__)))
                            cases.append(row)
                            continue
                        row["ms"] = round((time.perf_counter() - t0) * 1000, 1)
                        row["status"] = res.status.value
                        row["eligible_units"] = len(res.units)
                        if res.status.value == "OK":
                            p1 = res.plans[0]
                            comp = res.comparator or {}
                            row.update(optimum=p1.objective.value, freq=comp.get("objective"),
                                       optimal_class_size=res.validation.get("optimal_class_size"),
                                       recompute_ok=res.validation.get("recompute_ok"))
                            if row["freq"] is not None:
                                row["gap"] = row["freq"] - row["optimum"]
                                row["rel_gap"] = row["gap"] / row["freq"] if row["freq"] else 0.0
                                units = {u.unit_id: u.leg_ids for u in res.units}
                                row["_opt_units"] = [list(units[u]) for u in p1.unit_ids]
                                row["_freq_units"] = [list(units[u]) for u in comp["unit_ids"]]
                        else:
                            row["reason"] = (res.error.code.value if res.error else
                                             res.abstention.reason_code if res.abstention else None)
                        cases.append(row)
            print(f"{d} {kind}: {len(cases)} cases so far ({time.perf_counter() - t_run:.0f}s)", flush=True)

        ok = [c for c in cases if c.get("gap") is not None]
        better_all = [c for c in ok if c["gap"] > 1e-6]
        strata = defaultdict(list)
        for c in better_all:
            strata[(c["unit_type"], c["K"], c["kind"])].append(c)
        for key in sorted(strata):
            rng.shuffle(strata[key])
        better, i = [], 0
        while len(better) < min(80, len(better_all)):
            for key in sorted(strata):
                if i < len(strata[key]) and len(better) < 80:
                    better.append(strata[key][i])
            i += 1
        ties = [c for c in ok if abs(c["gap"]) <= 1e-6]
        tie_sample = rng.sample(ties, min(30, len(ties)))
        print(f"impact: {len(better)} distinct-cost + {len(tie_sample)} tie cases", flush=True)

        inferred = {}

        def sim(snap, groups, unit):
            at = ActionType.CANCEL_CYCLE if unit == "CYCLE" else ActionType.CANCEL_LEG
            acts = [Action(action_type=at, leg_ids=g) for g in groups]
            return ops.compute(shim(), "simulate", SimulationResult, snap, acts, "HYBRID_D3C")

        def decompose(snap, b, s, legs):
            B = {o.leg_id: o for o in b.outcomes}
            P = {o.leg_id: o for o in s.outcomes}
            C = set(legs)
            pos = lambda x: max(0.0, x) if x is not None else 0.0  # noqa: E731
            assert {o.leg_id for o in s.outcomes if o.cancelled_by == "ACTION"} == C
            removed = sum(pos(B[x].dep_delay) for x in C)
            cont = [x for x in P if x not in C and B[x].operated and P[x].operated]
            d_cont = sum(pos(P[x].dep_delay) - pos(B[x].dep_delay) for x in cont)
            n_changed = sum(1 for x in cont if B[x].dep_delay is not None and P[x].dep_delay is not None
                            and abs(P[x].dep_delay - B[x].dep_delay) >= 0.1)
            other_status = sum(1 for x in B if x not in C and B[x].operated != P[x].operated)
            tot = (sum(pos(o.dep_delay) for o in s.outcomes if o.operated)
                   - sum(pos(o.dep_delay) for o in b.outcomes if o.operated))
            wb, ws = Counter(b.warnings), Counter(s.warnings)
            new_w = sum((ws - wb).values())
            cont_w = sum(v for k, v in (ws - wb).items() if "CONTINU" in k.upper() or "POSITION" in k.upper())
            by = {g.leg_id: g for g in snap.legs}
            f, n0, m = Counter(), Counter(), Counter()
            for g in snap.legs:
                k = (g.origin, g.destination, g.ops_date)
                f[k] += 1
                n0[k] += g.status == LegStatus.CANCELLED
            for x in C:
                g = by[x]
                m[(g.origin, g.destination, g.ops_date)] += 1
            rem = {k: f[k] - n0[k] - m[k] for k in m}
            return {"legs_cancelled": len(C), "delay_removed_with_cancelled": round(removed, 1),
                    "delta_continuing": round(d_cont, 1), "continuing_legs_changed": n_changed,
                    "other_status_changes": other_status, "new_warnings": new_w, "new_continuity_warnings": cont_w,
                    "total_delta_positive_dep_delay": round(tot, 1),
                    "new_warning_kinds": sorted({k.split(":")[0].split(" ")[0] for k in (ws - wb)}),
                    "routes_affected": len(m), "min_remaining_route_frequency": min(rem.values()) if rem else None,
                    "routes_left_without_service": sum(1 for v in rem.values() if v <= 0),
                    "share_of_route_frequency_removed": round(sum(m.values()) / max(1, sum(f[k] for k in m)), 3)}

        for c in sorted(better + tie_sample, key=lambda c: (c["day"], c["cutoff_h"])):
            d, h = date.fromisoformat(c["day"]), c["cutoff_h"]
            try:
                if (d, h) not in inferred:
                    inferred.clear()
                    sn = ops.with_overnight_context(shim(), snaps[(d, h)])
                    sn, _ = ops.inferred_snapshot(shim(), sn)
                    b = ops.compute(shim(), "simulate", SimulationResult, sn, [], "HYBRID_D3C")
                    inferred[(d, h)] = (sn, b)
                sn, b = inferred[(d, h)]
                ol = [x for g in c["_opt_units"] for x in g]
                fl = [x for g in c["_freq_units"] for x in g]
                so = sim(sn, c["_opt_units"], c["unit_type"])
                sf = sim(sn, c["_freq_units"], c["unit_type"])
                c["impact"] = {"optimizer": decompose(sn, b, so, ol),
                               "freq": decompose(sn, b, sf, fl), "snapshot_id": sn.snapshot_id}
            except Exception as e:
                c["impact_error"] = str(getattr(e, "detail", type(e).__name__))
        for c in cases:
            c.pop("_opt_units", None)
            c.pop("_freq_units", None)

    # ------------------------------------------------------------------ aggregate (no flight-level rows)
    st = Counter(c["status"] for c in cases)
    okc = [c for c in cases if c.get("gap") is not None]
    rel = [c["rel_gap"] for c in okc]
    pos_rel = [r for r in rel if r > 1e-9]
    strata = defaultdict(list)
    for c in okc:
        strata[(c["kind"], c["unit_type"], c["K"])].append(c["rel_gap"])
    imp = [c for c in cases if "impact" in c]
    imp_better = [c for c in imp if c["gap"] > 1e-6]

    def imp_sum(sel, who, key):
        v = [c["impact"][who][key] for c in sel if c["impact"][who][key] is not None]
        return {"median": q(v, .5), "p10": q(v, .1), "p90": q(v, .9), "n": len(v)}

    def paired(key, lower_is="better"):
        o = sum(1 for c in imp_better if c["impact"]["optimizer"][key] < c["impact"]["freq"][key] - 0.05)
        f = sum(1 for c in imp_better if c["impact"]["freq"][key] < c["impact"]["optimizer"][key] - 0.05)
        return {"optimizer_lower": o, "freq_lower": f, "equal": len(imp_better) - o - f}

    keys = ("delay_removed_with_cancelled", "delta_continuing", "continuing_legs_changed", "other_status_changes",
            "new_warnings", "total_delta_positive_dep_delay", "new_continuity_warnings",
            "min_remaining_route_frequency", "routes_left_without_service", "share_of_route_frequency_removed")
    summary = {
        "protocol_seed": SEED, "cases": len(cases), "status_counts": dict(st),
        "reasons": dict(Counter(c.get("reason") for c in cases if c.get("reason"))),
        "errors": dict(Counter(str(c.get("error")) for c in cases if c.get("error"))),
        "ok_with_freq": len(okc), "optimum_equals_freq": sum(1 for r in rel if r <= 1e-9),
        "optimum_below_freq": len(pos_rel), "optimum_above_freq": sum(1 for c in okc if c["gap"] < -1e-6),
        "rel_gap_all": {"median": q(rel, .5), "p75": q(rel, .75), "p90": q(rel, .9), "max": max(rel) if rel else None},
        "rel_gap_when_better": {"median": q(pos_rel, .5), "p25": q(pos_rel, .25), "p75": q(pos_rel, .75),
                                "max": max(pos_rel) if pos_rel else None},
        "by_stratum": {f"{k[0]}|{k[1]}|K={k[2]}": {"n": len(v), "share_better": round(sum(x > 1e-9 for x in v) / len(v), 3),
                                                     "median_rel_gap": q(v, .5)} for k, v in sorted(strata.items())},
        "new_warning_kinds": dict(Counter(k for c in imp for w in ("optimizer", "freq")
                                          for k in c["impact"][w]["new_warning_kinds"])),
        "impact_errors": dict(Counter(c["impact_error"] for c in cases if "impact_error" in c)),
        "recompute_ok_all": all(c.get("recompute_ok") for c in okc),
        "allocation_ms": {"median": q([c["ms"] for c in cases if "ms" in c], .5),
                          "p95": q([c["ms"] for c in cases if "ms" in c], .95)},
        "impact_cases": {"distinct_cost": len(imp_better), "ties": len(imp) - len(imp_better),
                         "errors": sum(1 for c in cases if "impact_error" in c)},
        "impact_distinct_cost": {who: {k: imp_sum(imp_better, who, k) for k in keys} for who in ("optimizer", "freq")},
        "paired_distinct_cost": {k: paired(k) for k in ("total_delta_positive_dep_delay", "delta_continuing",
                                                         "routes_left_without_service", "new_continuity_warnings")},
        "wall_s": round(time.perf_counter() - t_run, 1),
    }
    HERE.mkdir(parents=True, exist_ok=True)
    (HERE / "cost_eval_cases.json").write_text(json.dumps(cases, indent=1, default=str), encoding="utf-8")
    (HERE / "cost_eval_summary.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    print(json.dumps(summary, indent=1, default=str))


if __name__ == "__main__":
    sys.exit(main())
