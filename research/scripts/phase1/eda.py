"""EDA v1 on canonical legs v1 (confidential). Writes reports/eda/eda_v1.json + figures; prints a compact summary.

Each block states what is measured; interpretation lives in the report, not here.
"""
from __future__ import annotations

import json, sys, pathlib, time
import numpy as np, pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIG = ROOT / "reports" / "figures"; FIG.mkdir(parents=True, exist_ok=True)
OUT = ROOT / "reports" / "eda"; OUT.mkdir(parents=True, exist_ok=True)
R: dict = {}


def savefig(name):
    plt.tight_layout(); plt.savefig(FIG / f"{name}.png", dpi=110); plt.close()


t0 = time.perf_counter()
L = pd.read_parquet(ROOT / "data/canonical/legs_v1_1.parquet")  # v1.1 midnight EARLY fix
L["date"] = pd.to_datetime(L.date)
L["month"] = L.date.dt.to_period("M")
L["fy"] = np.where(L.date < "2025-04-01", "FY24-25", "FY25-26")
fin = L[L.is_final_movement | L.movement_class.eq("cancelled")]
ops = fin[fin.movement_class.isin(["operated", "diverted"])]
cn = fin[fin.movement_class.eq("cancelled")]
D = pd.read_parquet(ROOT / "data/canonical/delays_v1.parquet")

# ---------------- network & fleet
dep_share = ops.dep.value_counts(normalize=True)
routes = ops.groupby(["dep", "arr"]).size()
per_tail_day = ops[ops.reg.notna()].groupby(["reg", "date"]).agg(n=("flt", "size"), blk=("block_min", "sum"))
R["network"] = {
    "stations": int(ops.dep.nunique()), "routes": int(len(routes)),
    "top10_station_departure_share": round(float(dep_share.head(10).sum()), 3),
    "top3_stations": dep_share.head(3).round(3).to_dict(),
    "legs_per_day_median_by_fy": ops.groupby("fy").apply(lambda g: g.groupby("date").size().median()).to_dict(),
    "tails_per_day_median_by_fy": ops[ops.reg.notna()].groupby("fy").apply(lambda g: g.groupby("date").reg.nunique().median()).to_dict(),
    "legs_per_tail_day": per_tail_day.n.describe().round(2).to_dict(),
    "block_hours_per_tail_day": (per_tail_day.blk / 60).describe().round(2).to_dict(),
    "owners_share": ops.ac_owner.value_counts(normalize=True).round(4).head(8).to_dict(),
    "ac_types_share": ops.ac.value_counts(normalize=True).round(4).head(8).to_dict(),
}

# ---------------- OTP & delay
o = ops[ops.dep_delay_min.notna() & ops.dep_delay_min.ge(-180)]  # exclude 451 unresolved
R["otp"] = {
    "dep_otp15": round(float((o.dep_delay_min <= 15).mean()), 4),
    "arr_otp15": round(float((o.arr_delay_min <= 15).mean()), 4),
    "dep_delay_quantiles": o.dep_delay_min.quantile([.1, .5, .9, .99]).round(1).to_dict(),
    "dep_otp15_by_fy": o.groupby("fy").dep_delay_min.apply(lambda s: round(float((s <= 15).mean()), 4)).to_dict(),
}
m = o.groupby("month").dep_delay_min.apply(lambda s: (s > 15).mean())
plt.figure(figsize=(9, 3)); m.plot(); plt.ylabel("share dep >15 min"); plt.title("Monthly departure delay rate"); savefig("otp_monthly")
o_ist_hour = ((o.std_utc.dt.hour * 60 + o.std_utc.dt.minute + 330) // 60) % 24
hr = o.groupby(o_ist_hour).dep_delay_min.apply(lambda s: (s > 15).mean())
R["otp"]["late_share_by_IST_hour"] = hr.round(3).to_dict()

# delay anatomy: minutes by code; reactionary share by hour (hypothesis RA/RB = reactionary)
Dm = D.merge(ops[["record_id", "std_utc"]], on="record_id")
mins = Dm.groupby("code").minutes.sum().sort_values(ascending=False)
R["delay_codes"] = {"top_share_of_minutes": (mins / mins.sum()).head(12).round(4).to_dict(),
                    "n_codes": int(mins.size)}
Dm["ist_hour"] = ((Dm.std_utc.dt.hour * 60 + Dm.std_utc.dt.minute + 330) // 60) % 24
Dm["R_family"] = Dm.code.isin(["RA", "RB"])
rh = Dm.groupby("ist_hour").apply(lambda g: g.minutes[g.R_family].sum() / g.minutes.sum())
R["delay_codes"]["RA_RB_minute_share_by_IST_hour"] = rh.round(3).to_dict()
plt.figure(figsize=(8, 3)); rh.plot(marker="o"); plt.ylabel("RA+RB share of delay minutes"); plt.xlabel("IST hour of STD"); savefig("reactionary_share_by_hour")

# ---------------- propagation: incoming arrival delay vs next departure delay along tail chains
ch = ops[ops.reg.notna()].sort_values(["reg", "std_utc"])
prev = ch.groupby("reg").shift()
same = prev.arr.eq(ch.dep) & ((ch.std_utc - prev.sta_utc).dt.total_seconds() < 6 * 3600)
P = pd.DataFrame({"inc": prev.arr_delay_min[same].where(prev.arr_delay_min[same] >= -180), "out": ch.dep_delay_min[same].where(ch.dep_delay_min[same] >= -180),
                  "buf": ((ch.std_utc - prev.sta_utc).dt.total_seconds() / 60)[same]}).dropna()
P["inc_b"] = pd.cut(P.inc, [-60, 0, 15, 30, 60, 120, 240, 1440])
P["buf_b"] = pd.cut(P.buf, [0, 35, 45, 60, 90, 360])
tab = P.groupby(["inc_b", "buf_b"], observed=True).out.median().unstack()
R["propagation"] = {"pairs": int(len(P)), "median_out_delay_by_incoming_and_buffer": {str(k): {str(c): (None if pd.isna(v) else round(float(v), 1)) for c, v in row.items()} for k, row in tab.iterrows()},
                    "corr_inc_out": round(float(P[["inc", "out"]].corr().iloc[0, 1]), 3), "spearman_inc_out": round(float(P[["inc", "out"]].corr("spearman").iloc[0, 1]), 3)}
# absorption: out ≈ max(0, inc - (buf - min_turn)); fit min_turn by grid on late arrivals
late = P[P.inc > 15]
best = min(range(15, 70, 5), key=lambda mt: float((late.out - np.maximum(0, late.inc - (late.buf - mt))).abs().median()))
pred = np.maximum(0, late.inc - (late.buf - best))
R["propagation"]["buffer_absorption_fit"] = {"min_turn_min": best, "MAE": round(float((late.out - pred).abs().mean()), 1),
                                             "median_AE": round(float((late.out - pred).abs().median()), 1), "n": int(len(late))}
plt.figure(figsize=(5, 4)); s = P.sample(min(40000, len(P)), random_state=0)
plt.scatter(s.inc.clip(-30, 240), s.out.clip(-30, 240), s=2, alpha=.15); plt.xlabel("incoming arr delay"); plt.ylabel("next dep delay"); savefig("propagation_scatter")

# ---------------- cancellations
cpd = cn.groupby("date").size().reindex(pd.date_range(L.date.min(), L.date.max()), fill_value=0)
R["cancellations"] = {
    "total": int(len(cn)), "rate_of_final_legs": round(len(cn) / len(fin), 4),
    "by_family": cn.reason_family.value_counts().to_dict(),
    "by_svc_type": cn.svc_type.value_counts().head(8).to_dict(),
    "days_ge_50": int((cpd >= 50).sum()), "days_ge_200": int((cpd >= 200).sum()), "share_top10_days": round(float(cpd.sort_values().tail(10).sum() / cpd.sum()), 3),
}
plt.figure(figsize=(10, 3)); cpd.plot(); plt.yscale("symlog"); plt.ylabel("cancellations/day"); savefig("cancellations_daily")
fam_m = cn.groupby([cn.month, cn.reason_family]).size().unstack(fill_value=0)
fam_m.plot(kind="bar", stacked=True, figsize=(11, 4), width=.9); plt.ylabel("cancellations"); savefig("cancellations_family_month")

# round-trip structure of cancellations (same day, reverse pair cancelled)
cset = set(zip(cn.date, cn.dep, cn.arr))
cn_rt = np.mean([(d, a, b) in cset for d, b, a in zip(cn.date, cn.dep, cn.arr)])
R["cancellations"]["reverse_leg_also_cancelled_same_day"] = round(float(cn_rt), 4)

# who gets cancelled? compare cancelled vs operated SAME route SAME day (decision-relevant attributes)
key = ["date", "dep", "arr"]
both = fin[fin.movement_class.isin(["operated", "cancelled"])].copy()
both["cancel"] = both.movement_class.eq("cancelled")
grp = both.groupby(key).cancel.agg(["sum", "size"])
mixed = grp[(grp["sum"] > 0) & (grp["sum"] < grp["size"])].index
mx = both.set_index(key).loc[mixed].reset_index()
mx["route_freq"] = mx.groupby(key).flt.transform("size")
mx["ist_hour"] = ((mx.std_utc.dt.hour * 60 + mx.std_utc.dt.minute + 330) // 60) % 24
pr = mx[mx.pax_status.eq("reported")]
R["who_is_cancelled_same_route_day"] = {
    "route_days_with_mixed_outcome": int(len(mixed)),
    "booked_pax_median": pr.groupby("cancel").pax_booked.median().to_dict(),
    "load_factor_median": pr.groupby("cancel").load_factor.median().round(3).to_dict(),
    "share_cancelled_is_lowest_booked_on_route_day": round(float(pr[pr.cancel].groupby(key).pax_booked.min().reset_index().merge(
        pr.groupby(key).pax_booked.min().rename("mn").reset_index(), on=key).eval("pax_booked==mn").mean()), 3),
    "ist_hour_median": mx.groupby("cancel").ist_hour.median().to_dict(),
}
# route daily frequency of cancelled vs all legs (alternatives exist?)
fin2 = both.copy(); fin2["freq"] = fin2.groupby(key).flt.transform("size")
R["cancellations"]["route_daily_freq_median"] = fin2.groupby("cancel").freq.median().to_dict()
R["cancellations"]["share_cancelled_on_routes_with_freq_ge2"] = round(float((fin2[fin2.cancel].freq >= 2).mean()), 3)
R["cancellations"]["int_share_cancelled_vs_all"] = [round(float(fin2[fin2.cancel].is_int.mean()), 4), round(float(fin2.is_int.mean()), 4)]

# ---------------- pax
pp = ops[ops.pax_status.eq("reported") & ops.svc_type.eq("J")]
R["pax"] = {"lf_quantiles": pp.load_factor.quantile([.1, .25, .5, .75, .9]).round(3).to_dict(),
            "booked_gt_seats_share": round(float((pp.pax_booked > pp.seats).mean()), 4),
            "booked_gt_seats_by_ac": pp.assign(o=pp.pax_booked > pp.seats).groupby("ac").o.mean().round(4).to_dict(),
            "seats_by_ac_mode": pp.groupby("ac").seats.agg(lambda s: s.mode().iloc[0]).to_dict(),
            "pax_status_counts": fin.pax_status.value_counts().to_dict()}

# ---------------- turn buffers (scheduled ground time between consecutive legs of a tail)
gt = ((ch.std_utc - prev.sta_utc).dt.total_seconds() / 60)[same]
R["turns"] = {"scheduled_ground_time_quantiles": gt.quantile([.01, .05, .25, .5, .75]).round(0).to_dict(),
              "by_ac_p05": ch[same].assign(g=gt).groupby("ac").g.quantile(.05).round(0).to_dict()}

# ---------------- distribution shift FY24-25 vs FY25-26
R["shift"] = {"cancel_rate_by_fy": fin.groupby("fy").movement_class.apply(lambda s: round(float((s == "cancelled").mean()), 4)).to_dict(),
              "int_share_by_fy": ops.groupby("fy").is_int.mean().round(4).to_dict(),
              "ac_mix_by_fy": ops.groupby("fy").ac.value_counts(normalize=True).round(3).unstack().fillna(0).to_dict()}

# ---------------- crew pools vs flying (descriptive only; NOT availability)
cq = pd.read_parquet(ROOT / "data/canonical/crew_quals_v1.parquet")
day = pd.Timestamp("2025-10-15")
act = cq[(cq.valid_from <= day) & (cq.valid_to >= day)]
pilots = act[act.code.isin(["CP", "FO"])].groupby("base").crew_id.nunique()
deps = ops[ops.date.between(day - pd.Timedelta(days=3), day + pd.Timedelta(days=3))].groupby("dep").size() / 7
R["crew_pool_descriptive"] = {"date": str(day.date()), "active_CP_FO_by_base": pilots.sort_values(ascending=False).head(10).to_dict(),
                              "daily_departures_at_base": deps.reindex(pilots.index).round(0).dropna().sort_values(ascending=False).head(10).to_dict(),
                              "warning": "qualification validity counts, not rostered availability or FDTL legality"}

(OUT / "eda_v1.json").write_text(json.dumps(R, indent=1, default=str), encoding="utf-8")
el = round(time.perf_counter() - t0, 1)
ledger.append("experiments", {"title": "EDA v1 (network, OTP, delay anatomy, propagation, cancellations, pax, turns, shift)",
                              "status": "completed", "category": "directly_observed", "dataset_version": "v1.1",
                              "code_version": ledger.code_version(), "results_path": "reports/eda/eda_v1.json",
                              "figures": "reports/figures/", "runtime_s": el, "reproduce": "python research/eda.py"})
print(json.dumps(R, indent=0, default=str)[:9000]); print("runtime", el)
