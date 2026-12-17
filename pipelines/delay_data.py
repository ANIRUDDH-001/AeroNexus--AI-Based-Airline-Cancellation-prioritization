"""W2 delay feature table (E-P2-W2-00). One row per operated/diverted final leg with a tail.

Availability horizons (feature catalogue: handoff/feature_catalogue_v1.md):
  H0 schedule-time  : known from the published schedule + strictly-earlier history (trailing 28 d, day-shifted)
  H1 incoming-known : the incoming aircraft's actual arrival is known (decision time t1 = previous leg ATA)
                      -> incoming delays, scheduled ground time, same-day station delays with ATD < t1
  H2 post-departure : own ATD known (arrival-delay task D2)
Tail chain = OPERATED rotation (actual tail). At H0 the operated rotation is not the published plan; features that
use it (sched_turn, leg_seq) are tagged 'rotation_observed' and only used at H1+ in the headline H0 model.
Targets: dep_delay_min, arr_delay_min. Rows with ts_conf in {unresolved, alt_plus1440_high} are flagged (ts_bad).
Delay codes, cancellation fields, pax checked-in and actual block are NOT features (post-hoc / leakage).
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from pipelines import ledger, runtime  # noqa: E402

ROOT = runtime.ROOT; OUT = ROOT / "data/features/delay_v1.parquet"
NB = pd.Timedelta(hours=18); W = 28
E0 = pd.Timestamp("2024-01-01", tz="UTC")


def mins(s):
    return ((s - E0).dt.total_seconds() / 60).astype("float64")


def trailing(df, key, val, name, W=W):
    """trailing W-day mean of `val` and share>15 per key, strictly before the day (day-level shift)."""
    d = df.groupby([key, "date"])[val].agg(["sum", "count"]).rename(columns={"sum": "s", "count": "n"})
    d["g15"] = df.assign(_g=(df[val] > 15).astype(float)).groupby([key, "date"])._g.sum()
    d = d.reset_index()
    dates = pd.date_range(df.date.min(), df.date.max())
    full = pd.MultiIndex.from_product([d[key].unique(), dates], names=[key, "date"])
    d = d.set_index([key, "date"]).reindex(full, fill_value=0)
    r = d.groupby(level=0).rolling(W, min_periods=1).sum().droplevel(0)
    r = r.groupby(level=0).shift(1)  # strictly earlier days
    out = pd.DataFrame({f"{name}_mean": r.s / r.n.where(r.n > 0), f"{name}_p15": r.g15 / r.n.where(r.n > 0),
                        f"{name}_n": r.n}).reset_index()
    return out


def station_window(df, tcol, W_min=120):
    """for each leg: mean dep delay and count of departures from the same station with ATD in [t-W, t)."""
    mean = np.full(len(df), np.nan); cnt = np.zeros(len(df))
    dep_all = df.loc[~df.ts_bad, ["dep", "atd_m", "dep_delay_min"]].dropna()
    by = {s: g.sort_values("atd_m") for s, g in dep_all.groupby("dep")}
    for s, idx in df.groupby("dep").indices.items():
        if s not in by:
            continue
        g = by[s]; a = g.atd_m.to_numpy(); c = np.concatenate([[0], np.cumsum(g.dep_delay_min.to_numpy())])
        t = df[tcol].to_numpy()[idx]; ok = ~np.isnan(t)
        hi = np.searchsorted(a, t[ok], "left"); lo = np.searchsorted(a, t[ok] - W_min, "left")
        n = hi - lo; sm = c[hi] - c[lo]
        ii = idx[ok]; cnt[ii] = n; mean[ii] = np.where(n > 0, sm / np.maximum(n, 1), np.nan)
    return mean, cnt


with runtime.Job("J-W2-data", "E-P2-W2-00", 8, "stages", ["data/features/delay_v1.parquet"], 600, 6000) as job:
    L = pd.read_parquet(ROOT / "data/canonical/legs_v1_1.parquet", columns=[
        "record_id", "date", "flt", "dep", "arr", "reg", "ac_type_assigned", "ac_owner", "svc_type", "is_int",
        "std_utc", "sta_utc", "atd_utc", "ata_utc", "sched_block_min", "dep_delay_min", "arr_delay_min",
        "movement_class", "is_final_movement", "pax_booked", "pax_status", "seats"])
    ts = pd.read_parquet(ROOT / "data/features/ts_confidence_v1.parquet")
    O = L[L.movement_class.isin(["operated", "diverted"]) & L.reg.notna() & L.is_final_movement].merge(ts[["record_id", "ts_conf"]], on="record_id", how="left")
    O["date"] = pd.to_datetime(O.date); O = O.sort_values(["reg", "std_utc"]).reset_index(drop=True)
    for c in ("std_utc", "sta_utc", "atd_utc", "ata_utc"):
        O[c[:3] + "_m"] = mins(O[c])
    job.tick(stage="loaded")
    g = O.groupby("reg")
    prev = {c: g[c].shift() for c in ["sta_m", "ata_m", "std_m", "dep_delay_min", "arr_delay_min", "dep", "arr", "record_id"]}
    linked = prev["std_m"].notna() & ((O.std_m - prev["std_m"]) < NB.total_seconds() / 60) & prev["arr"].eq(O.dep)
    O["has_prev"] = linked
    O["prev_record_id"] = prev["record_id"].where(linked)
    O["inc_arr_delay"] = prev["arr_delay_min"].where(linked)
    O["inc_dep_delay"] = prev["dep_delay_min"].where(linked)
    O["sched_turn"] = (O.std_m - prev["sta_m"]).where(linked)          # scheduled ground time (rotation_observed)
    O["t1"] = prev["ata_m"].where(linked)                                 # H1 decision time
    O["avail_slack"] = (O.std_m - prev["ata_m"]).where(linked)            # actual arrival -> STD
    O["leg_seq"] = O.groupby(["reg", "date"]).cumcount()                  # rotation_observed
    O["prev_origin"] = prev["dep"].where(linked)
    job.tick(stage="chain")
    O["hour_ist"] = ((O.std_m + 330) % 1440) / 60; O["dow"] = O.date.dt.dayofweek; O["month"] = O.date.dt.month
    O["route"] = O.dep + "-" + O.arr; O["wet_lease"] = (~O.ac_owner.eq("6E")).astype(int)
    O["is_int"] = O.is_int.astype(float)
    O["sta_hour_ist"] = ((O.sta_m + 330) % 1440) / 60
    O["station_hour"] = O.dep + "_" + (O.hour_ist // 1).astype(int).astype(str)
    O["dep_sched_day"] = O.groupby(["date", "dep"]).flt.transform("size")
    O["dep_sched_hour"] = O.groupby(["date", "station_hour"]).flt.transform("size")
    O["arr_sched_hour"] = O.groupby(["date", "arr", (O.sta_hour_ist // 1)]).flt.transform("size")
    job.tick(stage="calendar")
    O["blk_dev"] = (O.ata_m - O.atd_m) - O.sched_block_min                   # target-side quantity for D2 history
    good = ~O.ts_conf.isin(["unresolved", "alt_plus1440_high"])
    H = O[good]
    for key, name in (("station_hour", "h_sh"), ("route", "h_rt"), ("flt", "h_fl"), ("dep", "h_st")):
        T = trailing(H, key, "dep_delay_min", name)
        O = O.merge(T, on=[key, "date"], how="left")
        job.beat(stage=f"history {name}")
    Tb = trailing(H.assign(bd=H.blk_dev), "route", "bd", "h_blk")[["route", "date", "h_blk_mean"]]
    O = O.merge(Tb, on=["route", "date"], how="left")
    Ta = trailing(H, "arr", "arr_delay_min", "h_arr")[["arr", "date", "h_arr_mean"]]
    O = O.merge(Ta, on=["arr", "date"], how="left")
    job.tick(stage="history")
    O = O.sort_values(["reg", "std_utc"]).reset_index(drop=True)
    O["ts_bad"] = O.ts_conf.isin(["unresolved", "alt_plus1440_high"])
    O["stn_delay_2h_t1"], O["stn_n_2h_t1"] = station_window(O, "t1")
    O["t0_std_m120"] = O.std_m - 120.0                                       # H1' fixed horizon: STD-2h
    O["stn_delay_2h_std120"], O["stn_n_2h_std120"] = station_window(O, "t0_std_m120")
    # network-wide realised mean dep delay over the 2 h before t1 (all stations)
    a = O.loc[~O.ts_bad, ["atd_m", "dep_delay_min"]].dropna().sort_values("atd_m"); av = a.atd_m.to_numpy(); cs = np.concatenate([[0], np.cumsum(a.dep_delay_min.to_numpy())])
    t1 = O.t1.to_numpy(); ok = ~np.isnan(t1); hi = np.searchsorted(av, t1[ok]); lo = np.searchsorted(av, t1[ok] - 120)
    net = np.full(len(O), np.nan); net[ok] = (cs[hi] - cs[lo]) / np.maximum(hi - lo, 1); O["net_delay_2h_t1"] = net
    job.tick(stage="same-day realised")
    keep = [c for c in O.columns if c not in ("std_utc", "sta_utc", "atd_utc", "ata_utc", "movement_class", "is_final_movement", "pax_status", "t0_std_m120")]
    runtime.atomic_parquet(O[keep], OUT)
    job.tick(stage="written")
    res = {"rows": len(O), "has_prev": round(float(O.has_prev.mean()), 4), "ts_bad": int(O.ts_bad.sum()),
           "cols": len(keep), "date_range": [str(O.date.min().date()), str(O.date.max().date())]}
    ledger.append("data", {"title": "Delay feature table v1 (horizon-tagged)", "category": "directly_observed",
        "dataset_version": "features/delay_v1", "code_version": ledger.code_version(), "executed_at": runtime._now(),
        "results": res, "artifact": "data/features/delay_v1.parquet", "reproduce": "python -m pipelines.delay_data"})
    job.tick(stage="done"); print(json.dumps(res))
