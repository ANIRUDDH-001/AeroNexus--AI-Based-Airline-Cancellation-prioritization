"""E-CORE-06: reliability of the decision-time tail reconstruction r2_sweep_v1 (CONFIDENTIAL, local).

Pre-registered (written before running):
* snapshots: canonical adapter, cancel_reveal=at_std, DECISION-TIME tails (no retrospective tails), as_of = ops-day
  05:00 IST and 12:00 IST;
* truth = operated tail (reg) of the target leg; legs cancelled in reality have no truth (excluded from accuracy,
  still consume aircraft in the sweep, as they would at decision time);
* variants: PRIMARY no_type (aircraft_type of targets ignored: product snapshots withhold equipment, issue #7);
  SECONDARY with_type (snapshot aircraft_type = ASSIGNED type, an outcome proxy -> optimistic, reported only);
* threshold chosen on the CALIBRATION days only: smallest t in {0.50,0.55,...,0.95} whose conditional accuracy
  (assigned with conf >= t) >= 0.90, pooled over both as_of; if none -> capability UNAVAILABLE (threshold 1.01);
* evaluation days disjoint (F4 period incl. its 3 highest-cancellation days); metrics at the chosen threshold:
  coverage, conditional accuracy, top-3, ECE (10 bins) of the confidence among assigned.
Writes experiments/CORE_06_reconstruction/summary.json and the method card models/serving/reconstruction/r2_sweep_v1.json.
Run: python research/core/watchdog.py --job-id E-CORE-06 --mem-mb 3000 --timeout-s 3600 --log runs/E-CORE-06.log -- python research/core/eval_reconstruct.py
"""
from __future__ import annotations

import json
import os
import time
from datetime import date, timedelta

import numpy as np
import pandas as pd

from aeronexus_core.adapters.canonical import (  # noqa: E402
    canonical_legs,
    rotation_history_for_day,
    snapshot_for_day,
)
from aeronexus_core.network.reconstruct import METHOD, RotationPriors, reconstruct  # noqa: E402
from aeronexus_core.network.state import e0_utc  # noqa: E402
from pipelines._root import ROOT_DIR as ROOT  # noqa: E402

OUT = ROOT / "experiments/CORE_06_reconstruction"
CAL = [date(2025, 10, 8), date(2025, 10, 22), date(2025, 11, 12), date(2025, 11, 26), date(2025, 12, 10), date(2025, 12, 17)]
EVAL_BASE = [date(2026, 1, 14), date(2026, 1, 28), date(2026, 2, 4), date(2026, 2, 18), date(2026, 3, 11), date(2026, 3, 18)]
ASOF_H = (5, 12)
GRID = [round(float(x), 2) for x in np.arange(0.50, 0.951, 0.05)]
SMOKE = os.environ.get("SMOKE") == "1"


def ece(conf, ok):
    b = np.clip((conf * 10).astype(int), 0, 9)
    return float(sum((b == i).mean() * abs(ok[b == i].mean() - conf[b == i].mean()) for i in range(10) if (b == i).any()))


def run_day(d, h, use_type, truth):
    s = snapshot_for_day(d, e0_utc(d) + timedelta(hours=h), cancel_reveal="at_std", retrospective_tail=False)
    pri = RotationPriors.from_history(rotation_history_for_day(d), d)
    t0 = time.perf_counter()
    r = reconstruct(s, pri, threshold=0.0, use_type=use_type)
    sec = time.perf_counter() - t0
    rows = []
    for a in r.assignments:
        tr = truth.get(a.leg_id)
        cand = [c for c, _ in a.candidates]
        rows.append(dict(day=str(d), asof_h=h, use_type=use_type, leg_id=a.leg_id, truth=tr,
                         guess=None if a.abstained else a.tail_id,
                         conf=a.confidence if a.confidence is not None else np.nan,
                         top3=(tr in cand) if tr else None, n_cand=len(cand), solve_s=sec))
    return rows


def summarise(R, thr):
    T = R[R.truth.notna()]
    asg = T[T.guess.notna()]
    sel = asg[asg.conf >= thr]
    ok = (sel.guess == sel.truth).to_numpy()
    a_ok = (asg.guess == asg.truth).to_numpy(float)
    return {"targets_with_truth": int(len(T)), "targets_all": int(len(R)),
            "assigned_share": round(float(len(asg) / max(len(T), 1)), 4),
            "accuracy_all_assigned": round(float(a_ok.mean()), 4) if len(asg) else None,
            "coverage_at_thr": round(float(len(sel) / max(len(T), 1)), 4),
            "cond_accuracy_at_thr": round(float(ok.mean()), 4) if len(sel) else None,
            "top3_among_truth": round(float(T.top3.astype(bool).mean()), 4) if len(T) else None,
            "ece_assigned": round(ece(asg.conf.to_numpy(float), a_ok), 4) if len(asg) else None,
            "solve_s_per_snapshot_mean": round(float(R.drop_duplicates(["day", "asof_h", "use_type"]).solve_s.mean()), 3) if len(R) else None}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    L = canonical_legs()
    op = L[L.movement_class.isin(["operated", "diverted"]) & L.reg.notna()]
    truth = dict(zip(op.record_id.astype(str), op.reg.astype(str), strict=True))
    cn = L[L.movement_class.eq("cancelled")]
    f4 = cn[(cn.ops_date >= date(2026, 1, 1)) & (cn.ops_date < date(2026, 4, 1))].groupby("ops_date").size().sort_values(ascending=False)
    dis = [d for d in f4.index if d not in EVAL_BASE][:3]
    cal, ev = (CAL[:1], EVAL_BASE[:1]) if SMOKE else (CAL, EVAL_BASE + list(dis))
    rows = []
    for split, days in (("cal", cal), ("eval", ev)):
        for d in days:
            for h in ASOF_H:
                for ut in (False, True):
                    for r in run_day(d, h, ut, truth):
                        r["split"] = split
                        rows.append(r)
            print(split, d, len(rows), flush=True)
    R = pd.DataFrame(rows)
    if SMOKE:
        for t in (0.0, 0.5, 0.9):
            print(t, summarise(R[~R.use_type], t))
        return
    R.to_parquet(OUT / "units.parquet", index=False)
    C = R[(R.split == "cal") & ~R.use_type]
    curve, chosen = {}, None
    for t in GRID:
        sm = summarise(C, t)
        curve[str(t)] = {k: sm[k] for k in ("coverage_at_thr", "cond_accuracy_at_thr")}
        if chosen is None and sm["cond_accuracy_at_thr"] is not None and sm["cond_accuracy_at_thr"] >= 0.90:
            chosen = t
    thr = chosen if chosen is not None else 1.01
    res = {"method": METHOD, "preregistered_target_cond_accuracy": 0.90, "threshold": thr, "cal_days": [str(d) for d in cal],
           "eval_days": [str(d) for d in ev], "eval_disruption_days": [str(d) for d in dis], "cal_curve_no_type": curve,
           "results": {}}
    for split in ("cal", "eval"):
        for ut in (False, True):
            for h in (*ASOF_H, "all"):
                S = R[(R.split == split) & (R.use_type == ut)]
                if h != "all":
                    S = S[S.asof_h == h]
                res["results"][f"{split}|{'with_type' if ut else 'no_type'}|asof{h}"] = summarise(S, thr)
    S = R[(R.split == "eval") & ~R.use_type & R.day.isin([str(d) for d in dis])]
    res["results"]["eval_disruption_days|no_type|asofall"] = summarise(S, thr)
    (OUT / "summary.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    card = {"method": METHOD, "experiment": "E-CORE-06", "threshold": thr, "variant": "no_type",
            "reliability_at_threshold": res["results"]["eval|no_type|asofall"],
            "reliability_disruption_days": res["results"]["eval_disruption_days|no_type|asofall"],
            "capability": "AVAILABLE_ESTIMATE" if chosen is not None else "UNAVAILABLE",
            "caveats": "retrospective evaluation on canonical decision-time snapshots; truth = operated tail; "
                       "cancellations unknown at as_of consume aircraft as they would at decision time"}
    cp = ROOT / "models/serving/reconstruction"
    cp.mkdir(parents=True, exist_ok=True)
    (cp / f"{METHOD}.json").write_text(json.dumps(card, indent=1, default=str), encoding="utf-8")
    from pipelines import ledger
    ledger.append("experiments", {"title": "E-CORE-06 decision-time tail reconstruction r2_sweep_v1 reliability",
                                  "status": "completed", "category": "experimentally_validated", "preregistered": True,
                                  "results": {"threshold": thr, "eval": card["reliability_at_threshold"],
                                              "eval_disruption": card["reliability_disruption_days"]},
                                  "results_path": "experiments/CORE_06_reconstruction/summary.json",
                                  "reproduce": "research/core/watchdog.py ... -- python research/core/eval_reconstruct.py",
                                  "caveats": card["caveats"]})
    print(json.dumps(res, indent=1, default=str)[:6000])


if __name__ == "__main__":
    main()
