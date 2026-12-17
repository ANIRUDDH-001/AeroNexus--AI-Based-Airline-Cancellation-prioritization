"""Disruption event catalogue v2 (confidential). v2 vs v1: legs v1.1, scheduled pax service types J/Y/Z,
baseline from earlier NON-event days only (a long event cannot inflate its own threshold),
merge rule stated as implemented (at most one non-event day between event days).

Rule (pre-registered here, not tuned on results):
  a day is an *event day* if cancellations >= max(50, rolling-28-day median + 5 * MAD) (trailing window, excludes the day).
  Event days separated by at most one non-event day merge into one event.
Per event: span, cancellations, dominant reason family (+ share), top 5 departure stations by cancellations,
share of cancellations whose reverse leg was also cancelled that day, dep OTP15 on event days vs the
28 days before, and the cancellation share of scheduled final legs.
Output: reports/eda/events_v2.csv, reports/eda/event_days_v2.csv
"""
from __future__ import annotations

import json
import time

import numpy as np
import pandas as pd

from pipelines import ledger  # noqa: E402
from pipelines._root import ROOT_DIR

ROOT = ROOT_DIR
OUT = ROOT / "reports" / "eda"; OUT.mkdir(parents=True, exist_ok=True)
MIN_ABS, K_MAD, WIN = 50, 5.0, 28

t0 = time.perf_counter()
L = pd.read_parquet(ROOT / "data/canonical/legs_v1_1.parquet",
                    columns=["date", "dep", "arr", "movement_class", "is_final_movement", "reason_family", "dep_delay_min", "svc_type"])
L = L[L.svc_type.isin(["J", "Y", "Z"])]  # Y/Z = cancelled scheduled pax flights in Q1-Q3 FY24-25 (see ledger)
L["date"] = pd.to_datetime(L.date)
fin = L[L.is_final_movement | L.movement_class.eq("cancelled")]
cn = fin[fin.movement_class.eq("cancelled")]
ops = fin[fin.movement_class.isin(["operated", "diverted"])]

days = pd.date_range(fin.date.min(), fin.date.max())
c = cn.groupby("date").size().reindex(days, fill_value=0)
sched = fin.groupby("date").size().reindex(days, fill_value=0)
otp = ops[ops.dep_delay_min.ge(-180)].groupby("date").dep_delay_min.apply(lambda s: (s <= 15).mean()).reindex(days)
# sequential: baseline = median / MAD of the last WIN non-event days before d
vals, flags, thrs = c.to_numpy(), [], []
hist: list[float] = []
for v in vals:
    if len(hist) >= 14:
        h = np.array(hist[-WIN:]); m = np.median(h); t = max(MIN_ABS, m + K_MAD * np.median(np.abs(h - m)))
    else:
        t = float(MIN_ABS)
    f = v >= t; flags.append(f); thrs.append(t)
    if not f:
        hist.append(v)
flag = pd.Series(flags, index=c.index); thr = pd.Series(thrs, index=c.index)
day_tab = pd.DataFrame({"cancellations": c, "scheduled_final": sched, "cancel_rate": (c / sched).round(4),
                        "threshold": thr.round(1), "event_day": flag, "dep_otp15": otp.round(4)})
day_tab.index.name = "date"

# merge consecutive event days (gap <= 1)
ev_days = list(day_tab.index[day_tab.event_day])
events, cur = [], []
for d in ev_days:
    if cur and (d - cur[-1]).days > 2:
        events.append(cur); cur = []
    cur.append(d)
if cur:
    events.append(cur)

cset = set(zip(cn.date, cn.dep, cn.arr))
rows = []
for i, ds in enumerate(events, 1):
    s, e = ds[0], ds[-1]
    sub = cn[cn.date.between(s, e)]
    fam = sub.reason_family.fillna("unknown").value_counts()
    rev = np.mean([(d, a, b) in cset for d, b, a in zip(sub.date, sub.dep, sub.arr)]) if len(sub) else np.nan
    pre = day_tab.loc[s - pd.Timedelta(days=WIN): s - pd.Timedelta(days=1), "dep_otp15"].mean()
    rows.append(dict(event_id=f"EV-{i:03d}", start=s.date(), end=e.date(), n_days=(e - s).days + 1,
                     n_event_days=len(ds), cancellations=len(sub),
                     peak_day=day_tab.loc[s:e, "cancellations"].idxmax().date(),
                     peak_cancellations=int(day_tab.loc[s:e, "cancellations"].max()),
                     cancel_rate=round(len(sub) / day_tab.loc[s:e, "scheduled_final"].sum(), 4),
                     dominant_family=fam.index[0], dominant_share=round(fam.iloc[0] / fam.sum(), 3),
                     families=json.dumps(fam.head(4).to_dict()),
                     top_dep_stations=json.dumps(sub.dep.value_counts().head(5).to_dict()),
                     n_dep_stations=int(sub.dep.nunique()),
                     reverse_leg_cancelled_share=round(float(rev), 3),
                     otp15_event=round(float(day_tab.loc[s:e, "dep_otp15"].mean()), 4),
                     otp15_prior28=round(float(pre), 4)))
E = pd.DataFrame(rows)
E.to_csv(OUT / "events_v2.csv", index=False)
day_tab.to_csv(OUT / "event_days_v2.csv")
el = round(time.perf_counter() - t0, 1)
ledger.append("experiments", {"title": "Disruption event catalogue v2 (J/Y/Z, v1.1, non-event baseline)", "status": "completed", "category": "directly_observed",
                              "dataset_version": "v1.1", "supersedes": "events v1", "code_version": ledger.code_version(),
                              "params": {"MIN_ABS": MIN_ABS, "K_MAD": K_MAD, "WIN": WIN, "merge": "<=1 non-event day between", "svc": "J,Y,Z", "baseline": "last 28 non-event days"},
                              "results": {"events": len(E), "event_days": int(flag.sum()),
                                          "cancellations_in_events": int(E.cancellations.sum()) if len(E) else 0,
                                          "total_cancellations": int(c.sum())},
                              "results_path": "reports/eda/events_v2.csv", "runtime_s": el,
                              "reproduce": "python -m pipelines.events"})
pd.set_option("display.width", 250); pd.set_option("display.max_colwidth", 60)
print(E.drop(columns=["families"]).to_string(index=False))
print("event_days", int(flag.sum()), "events", len(E), "cancels_in_events", int(E.cancellations.sum()), "of", int(c.sum()), "runtime", el)
