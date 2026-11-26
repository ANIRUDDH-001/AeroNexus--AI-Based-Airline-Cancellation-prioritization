"""Real-day smoke + latency benchmark of the CoreService façade (CONFIDENTIAL, local only).

For each (day, as_of IST hour): reconstruct, forecast (all legs), simulate baseline + one cycle cancel, and
recommend_recovery at the busiest station over [as_of, as_of+6h] with 4 scenarios and a 5 s budget.
Prints statuses, counts, timings and verification outcomes only (no cost values).
Run: python research/core/watchdog.py --job-id E-CORE-07 --mem-mb 4000 --timeout-s 3600 --log runs/E-CORE-07.log -- python research/core/smoke_core_real.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

ROOT = __import__("pathlib").Path(__import__("os").environ.get("AERONEXUS_CONFIDENTIAL_ROOT") or __import__("pathlib").Path.home() / "AeroNexus-Confidential")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "packages" / "core"))
sys.path.insert(0, str(ROOT / "research"))
from aeronexus_core.adapters.canonical import snapshot_for_day  # noqa: E402
from aeronexus_core.contracts.types import Action, ActionType, ForecastRequest, LegStatus, RecoveryRequest  # noqa: E402
from aeronexus_core.network.state import e0_utc  # noqa: E402
from aeronexus_core.service import CoreService  # noqa: E402

OUT = ROOT / "experiments/CORE_07_facade_bench"
DAYS = [date(2026, 1, 14), date(2026, 1, 28), date(2026, 2, 18), date(2026, 3, 2), date(2026, 3, 3)]
HOURS = (5, 12)
if os.environ.get("SMOKE") == "1":
    DAYS, HOURS = DAYS[:1], (14,)


def t(f, *a, **k):
    t0 = time.perf_counter()
    r = f(*a, **k)
    return r, round(time.perf_counter() - t0, 3)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    svc, load_s = t(CoreService.from_env)
    out = {"load_s": load_s, "unavailable": sorted(svc.models.unavailable), "recon_threshold": svc.recon_threshold,
           "notes": svc.notes, "runs": []}
    print("loaded", out, flush=True)
    for d in DAYS:
        for h in HOURS:
            s = snapshot_for_day(d, e0_utc(d) + timedelta(hours=h), cancel_reveal="at_std", retrospective_tail=False)
            row = {"day": str(d), "asof_h_ist": h, "legs": len(s.legs)}
            cold, row["cold_service_load_s"] = t(CoreService.from_env)  # fresh service: no context / prior caches
            wide = RecoveryRequest(request_id="bench-wide", snapshot=s, stations=None, window_start_utc=s.as_of_utc,
                                   window_end_utc=None, n_scenarios=4, budget_ms=5000)
            rw, row["recovery_network_cold_s"] = t(cold.recommend_recovery, wide)
            row["recovery_network"] = {"status": rw.status.value, "plans": len(rw.plans),
                                       "all_verified": all(p.verification.passed for p in rw.plans),
                                       "improvement_positive": [p.improvement > 0 for p in rw.plans],
                                       "abstention": rw.abstention.reason_code if rw.abstention else None,
                                       "search": rw.search.model_dump() if rw.search else None}
            del cold
            rec, row["reconstruct_s"] = t(svc.reconstruct, s)
            row["recon"] = {"status": rec.status.value, "targets": len(rec.assignments),
                            "assigned": sum(not a.abstained for a in rec.assignments)}
            fc, row["forecast_s"] = t(svc.forecast, ForecastRequest(request_id="smoke", snapshot=s))
            row["forecast"] = {"status": fc.status.value, "n": len(fc.forecasts), "abstained": len(fc.abstained),
                               "horizons": dict(Counter(f.horizon.value for f in fc.forecasts)),
                               "invalid_intervals": sum(1 for f in fc.forecasts if f.dep_interval is not None and not f.dep_interval.valid)}
            base, row["simulate_baseline_s"] = t(svc.simulate, s, [], "HYBRID_D3C")
            row["sim_baseline_warnings"] = len(base.warnings)
            assert base.snapshot_id == s.snapshot_id
            si, row["inferred_tails"] = svc.with_inferred_tails(s)
            ctx = svc.context(si)
            legs = {g.leg_id: g for g in si.legs}
            cyc = None
            for tail, ch in ctx.st.chains.items():
                ids = [ctx.st.L.leg_id.iat[int(i)] for i in ch]
                for a, b in zip(ids, ids[1:]):
                    ga, gb = legs[a], legs[b]
                    if (ga.status == gb.status == LegStatus.SCHEDULED and ga.std_utc > s.as_of_utc
                            and ga.origin == gb.destination and ga.destination == gb.origin):
                        cyc = [a, b]
                        break
                if cyc:
                    break
            if cyc:
                sc, row["simulate_cycle_s"] = t(svc.simulate, si, [Action(action_type=ActionType.CANCEL_CYCLE, leg_ids=cyc)],
                                                "HYBRID_D3C")
                row["sim_cycle_kpi_cancelled"] = sc.kpis["cancelled_by_action"]
            fut = Counter(g.origin for g in s.legs if g.status == LegStatus.SCHEDULED and g.std_utc > s.as_of_utc)
            st_ = fut.most_common(1)[0][0]
            rq = RecoveryRequest(request_id="smoke", snapshot=s, stations=[st_], window_start_utc=s.as_of_utc,
                                 window_end_utc=s.as_of_utc + timedelta(hours=6), n_scenarios=4, budget_ms=5000)
            rr, row["recovery_s"] = t(svc.recommend_recovery, rq)
            row["recovery"] = {"status": rr.status.value, "plans": len(rr.plans),
                               "all_verified": all(p.verification.passed for p in rr.plans),
                               "plan_sizes": [len(p.actions) for p in rr.plans],
                               "improvement_positive": [p.improvement > 0 for p in rr.plans],
                               "abstention": rr.abstention.reason_code if rr.abstention else None,
                               "error": rr.error.code.value if rr.error else None,
                               "search": rr.search.model_dump() if rr.search else None}
            out["runs"].append(row)
            print(json.dumps(row, default=str), flush=True)
    (OUT / f"summary_{time.strftime('%Y%m%dT%H%M%S')}.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    print("max recovery_s", max(r["recovery_s"] for r in out["runs"]),
          "max recovery_network_cold_s", max(r["recovery_network_cold_s"] for r in out["runs"]))


if __name__ == "__main__":
    main()
