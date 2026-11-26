"""W4 engine profiling + fidelity on a RESTRICTED real-data instance (E-P2-W4-01).

Adapter (all assumptions labelled, nothing invented as if it were IndiGo data):
  flights   = the day's OPERATED/diverted final movements with an observed tail (cancelled legs excluded: their
              planned tail is not in the data -> observed-action instance)
  times     = minutes from 00:00 IST of `date` (engine convention); sta = std + scheduled block (engine invariant)
  seats/pax = observed seats / pax_booked (booked clipped to seats; missing -> 0 booked, type max seats)
  types     = ac_type_assigned; min turnaround hub=spoke=M_TURN (ENGINEERING ASSUMPTION from W6 fit m=40, not spec)
  airports  = codes only; lat/lon=0 PLACEHOLDER; slot/stand capacity 999 (= disabled, data absent); no curfews
  crews     = rosters absent (R-001). The engine has NO crew-agnostic mode (a leg without crew is force-cancelled),
              so each tail gets ONE PLACEHOLDER crew 'PH-<tail>' following its own rotation, rated on its type, no
              duty limit -> crew constraints NEUTRALISED (modelling device, not a roster); itineraries = 1 aggregate local itinerary
              per flight with booked pax (connections absent)
  disruption (fidelity test) = FLIGHT_DELAY on every tail's FIRST leg with its observed departure delay
Profiling: forecast + recommend latency vs instance size (tail subsets), cProfile of full-day recommend.
Fidelity: engine forecast departure delay vs observed (depth>=1), and vs the W6 physical rule.
Engine code is imported read-only from the engine repo; no data or output is written there.
"""
from __future__ import annotations
import sys, pathlib, json, time, cProfile, pstats, io, os, re
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger, runtime  # noqa: E402
ENG = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ENG / "packages/core"))
from aeronexus_core.model import Crew, Airport, AircraftType, Aircraft, Flight, Itinerary, Instance, Disruption, HourlyCapacity  # noqa: E402
from aeronexus_core.config.registry import load_config  # noqa: E402
from aeronexus_core.simulator import Simulator  # noqa: E402
from aeronexus_core.search import recommend  # noqa: E402

ROOT = runtime.ROOT; OUT = ROOT / "experiments/W4_engine"; OUT.mkdir(parents=True, exist_ok=True)
HUBS = {"DEL", "BOM", "BLR", "HYD", "MAA", "CCU"}; M_TURN = 40
SMOKE = os.environ.get("SMOKE") == "1"
SIZES = [int(x) for x in os.environ.get("SIZES", "10,30,100,300,0").split(",")]  # tails; 0 = full day


def day_legs(date):
    L = pd.read_parquet(ROOT / "data/canonical/legs_v1_1.parquet", filters=[("date", "==", pd.Timestamp(date))],
                        columns=["record_id", "date", "flt", "dep", "arr", "reg", "ac_type_assigned", "std_utc", "atd_utc", "sched_block_min",
                                 "dep_delay_min", "seats", "pax_booked", "movement_class", "is_final_movement"])
    if len(L) == 0:
        L = pd.read_parquet(ROOT / "data/canonical/legs_v1_1.parquet", columns=["record_id", "date", "flt", "dep", "arr", "reg", "ac_type_assigned", "std_utc",
                            "atd_utc", "sched_block_min", "dep_delay_min", "seats", "pax_booked", "movement_class", "is_final_movement"])
        L = L[pd.to_datetime(L.date) == pd.Timestamp(date)]
    L = L[L.is_final_movement & L.movement_class.isin(["operated", "diverted"]) & L.reg.notna() & L.ac_type_assigned.notna()
          & L.sched_block_min.gt(0) & L.dep.ne(L.arr)].copy()
    d0 = pd.Timestamp(date).tz_localize("Asia/Kolkata").tz_convert("UTC")
    L["stdm"] = ((L.std_utc - d0).dt.total_seconds() // 60).astype(int)
    L = L[L.stdm >= 0].sort_values(["reg", "stdm"]).reset_index(drop=True)
    TS = pd.read_parquet(ROOT / "data/features/ts_confidence_v1.parquet", columns=["record_id", "ts_conf"])
    L = L.merge(TS, on="record_id", how="left")
    L["k"] = L.groupby("reg").cumcount()
    return L


def build(L, tails=None, with_delay=True):
    if tails is not None:
        L = L[L.reg.isin(tails)]
    tmax = L.groupby("ac_type_assigned").seats.max().fillna(186).astype(int).clip(lower=1).to_dict()
    types = [AircraftType(code=t, seats=int(s), min_turnaround_min={"hub": M_TURN, "spoke": M_TURN}) for t, s in tmax.items()]
    codes = sorted(set(L.dep) | set(L.arr))
    aps = [Airport(code=c, name=c, lat=0.0, lon=0.0, is_hub=c in HUBS, slot_capacity_per_hour=HourlyCapacity(dep=999, arr=999), stand_capacity=999)
           for c in codes]
    fl, it = [], []
    for r in L.itertuples():
        seats = int(r.seats) if pd.notna(r.seats) and r.seats > 0 else tmax[r.ac_type_assigned]
        bk = int(min(r.pax_booked, seats)) if pd.notna(r.pax_booked) and r.pax_booked > 0 else 0
        fid = str(r.record_id)
        fl.append(Flight(id=fid, number=str(r.flt), origin=r.dep, dest=r.arr, std=int(r.stdm), sta=int(r.stdm + r.sched_block_min),
                         block_min=int(r.sched_block_min), aircraft_type=r.ac_type_assigned, tail=r.reg, crew_id=f"PH-{r.reg}", seats=seats, booked_pax=bk))
        if bk > 0:
            it.append(Itinerary(id=f"I{fid}", legs=[fid], pax_count=bk, category="local"))
    first = L[L.k == 0]
    crews = [Crew(id=f"PH-{t}", base=g.dep.iloc[0], type_ratings=sorted(g.ac_type_assigned.unique()), special_quals=["CAT3"], fdp_limit_min=100_000,
                  location=g.dep.iloc[0], pairing=[str(x) for x in g.record_id], attributes={"placeholder": True}) for t, g in L.groupby("reg")]
    ac = [Aircraft(tail=r.reg, type_code=r.ac_type_assigned, location=r.dep) for r in first.itertuples()]
    dis = [Disruption(id=f"D{r.record_id}", type="FLIGHT_DELAY", target=str(r.record_id), start=int(r.stdm), severity={"delay_min": int(r.dep_delay_min)})
           for r in first.itertuples() if with_delay and pd.notna(r.dep_delay_min) and r.dep_delay_min > 0]
    return Instance(name=f"restricted-{L.date.iloc[0]:%Y-%m-%d}", day_start=pd.Timestamp(L.date.iloc[0]).date(), airports=aps, aircraft_types=types,
                    aircraft=ac, flights=fl, crews=crews, itineraries=it, disruptions=dis,
                    metadata={"adapter": "w4_engine restricted real-data (see module docstring)", "source": "IndiGo legs_v1_1 (confidential)"})


def fidelity(L, inst, cfg):
    sim = Simulator(inst, cfg); t = time.perf_counter(); fc = sim.forecast(); t_fc = time.perf_counter() - t
    D = L.copy(); D["eng_delay"] = D.record_id.astype(str).map({k: v.delay_min for k, v in fc.items()})
    D["eng_status"] = D.record_id.astype(str).map({k: v.status for k, v in fc.items()})
    # W6 physical rule (fitted FY24-25: m=40,a=1,c=-5) with scheduled block (same information as engine)
    phys = np.full(len(D), np.nan); arr = {}
    for i, r in enumerate(D.itertuples()):
        if r.k == 0:
            phys[i] = r.dep_delay_min
        else:
            prev = D.iloc[i - 1]; turn = r.stdm - (prev.stdm + prev.sched_block_min)
            phys[i] = max(0, arr[i - 1] - (turn - 40)) - 5.0
        arr[i] = phys[i]
    D["phys"] = phys
    g = D[(D.k > 0) & D.ts_conf.isin(["verified", "corrected_high"]) & D.eng_delay.notna() & D.eng_status.eq("OPERATED")]  # forced-cancelled legs carry delay 0: excluded from MAE
    yo = g.dep_delay_min; yc = yo.clip(lower=0)
    return dict(legs_depth_ge1=len(g), forecast_s=round(t_fc, 3),
                engine_MAE=round(float((g.eng_delay - yo).abs().mean()), 2), engine_MAE_vs_clipped_obs=round(float((g.eng_delay - yc).abs().mean()), 2),
                engine_bias=round(float((g.eng_delay - yo).mean()), 2), phys_MAE=round(float((g.phys - yo).abs().mean()), 2),
                engine_vs_phys_MAE=round(float((g.eng_delay - g.phys.clip(lower=0)).abs().mean()), 2),
                zero_pred_MAE=round(float(yo.abs().mean()), 2),
                engine_forced_cancel=int((D.eng_status == "CANCELLED_FORCED").sum()), legs=len(D),
                forced_reasons=pd.Series([re.sub(r"[A-Z]{3}|VT\w+|\d+", "#", o.reason or "") for o in fc.values() if o.status == "CANCELLED_FORCED"]).value_counts().head(4).to_dict())


def main():
    cfg = load_config(ENG / "configs")
    E = pd.read_csv(ROOT / "reports/eda/event_days_v2.csv", parse_dates=["date"])
    ev = E[E.event_day & (E.date >= "2025-04-01")].sort_values("cancel_rate").iloc[-1].date
    days = [pd.Timestamp("2026-03-02"), ev][:1 if SMOKE else 2]
    with runtime.Job("J-W4-engine-smoke" if SMOKE else "J-W4-engine", "E-P2-W4-01", len(days) * (len(SIZES) + 2), "units", ["experiments/W4_engine/summary.json"], 2400, 3000) as job:
        res = {"config_hash": str(cfg.hash), "M_TURN": M_TURN, "days": {}}
        for day in days:
            L = day_legs(day); tails = sorted(L.reg.unique()); R = {"tails": len(tails), "legs": len(L), "date": str(day.date())}
            t = time.perf_counter(); inst = build(L); R["build_full_s"] = round(time.perf_counter() - t, 3)
            R["fidelity"] = fidelity(L, inst, cfg)
            sens = {}
            for mt in (25, 30, 35):
                globals()["M_TURN"] = mt; sens[mt] = fidelity(L, build(L), cfg)
            globals()["M_TURN"] = 40; R["fidelity_min_turn_sensitivity_POST_HOC"] = sens; job.tick(stage=f"{day.date()} fidelity")
            prof = []
            for n in SIZES:
                sub = tails if n == 0 else tails[:n]
                inst_n = build(L, sub); sim = Simulator(inst_n, cfg)
                t = time.perf_counter(); sim.forecast(); fc = time.perf_counter() - t
                t = time.perf_counter(); run = recommend(inst_n, cfg, clock=360, seed=0); rc = time.perf_counter() - t
                prof.append(dict(tails=len(sub), flights=len(inst_n.flights), forecast_s=round(fc, 3), recommend_s=round(rc, 3),
                                 latency_ms=round(run.latency_ms, 1), plans=len(run.plans), plans_evaluated=run.plans_evaluated,
                                 depth=run.depth_reached, at_risk=len(run.at_risk), effective=run.effective, notes=run.notes[:4]))
                job.tick(stage=f"{day.date()} size {len(sub)}")
            R["scaling"] = prof
            if SMOKE:
                res["days"][str(day.date())] = R; continue
            pr = cProfile.Profile(); pr.enable(); recommend(inst, cfg, clock=360, seed=0); pr.disable()
            s = io.StringIO(); pstats.Stats(pr, stream=s).sort_stats("cumulative").print_stats(30)
            runtime.atomic_write(OUT / f"cprofile_{day.date()}.txt", s.getvalue()); job.tick(stage=f"{day.date()} cprofile")
            res["days"][str(day.date())] = R
        if SMOKE:
            print(json.dumps(res, indent=1, default=str)); return
        runtime.atomic_write(OUT / "summary.json", json.dumps(res, indent=1, default=str))
        ledger.append("experiments", {"title": "W4 engine profiling and fidelity on restricted real-data instance (no crews/connections)", "status": "completed",
            "category": "experimentally_validated", "executed_at": runtime._now(), "preregistered": "partially: min-turn sensitivity added post hoc after smoke", "code_version": ledger.code_version(),
            "results": res, "results_path": "experiments/W4_engine", "reproduce": "python research/w4_engine.py",
            "caveats": "restricted instance: no crews, no connections, capacities disabled, observed-action (cancelled legs absent), min turn 40 assumed; engine latency at clock 06:00 IST, default search config"})
        print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
