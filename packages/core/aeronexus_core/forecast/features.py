"""Feature contracts and decision-time feature construction for the serving models.

Feature names and definitions follow the Phase II catalogue (handoff/feature_catalogue_v1.md) exactly; the serving
code recomputes them from a NetworkSnapshot + trailing history so that no research table is needed at run time.
Every feature set is versioned (`FEATURE_SCHEMA_VERSION`); model metadata pins the version it was trained with.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd

FEATURE_SCHEMA_VERSION = "fs-1.0"
IST_OFFSET_MIN = 330
HISTORY_WINDOW_DAYS = 28

H0_NUM = ["hour_ist", "dow", "month", "is_int", "wet_lease", "sched_block_min", "dep_sched_day", "dep_sched_hour",
          "arr_sched_hour", "h_sh_mean", "h_sh_p15", "h_sh_n", "h_rt_mean", "h_rt_p15", "h_fl_mean", "h_fl_p15",
          "h_fl_n", "h_st_mean", "h_st_p15"]
CAT = ["dep", "arr", "ac_type_assigned"]
H1C_NUM = H0_NUM + ["inc_arr_delay", "inc_dep_delay", "sched_turn", "leg_seq"]
H1_STATION = ["stn_delay_2h_t1", "stn_n_2h_t1", "net_delay_2h_t1"]
H1_NUM = H1C_NUM + H1_STATION
H1_CAT = CAT + ["prev_origin"]

# model_id -> (numeric features, categorical features)
FEATURE_SETS: dict[str, tuple[list[str], list[str]]] = {
    "d1_lgb_l1": (H0_NUM, CAT),
    "d3c_hybrid": (H1C_NUM, CAT),
    "d3c_lgb_l1": (H1C_NUM, CAT),
    "c15_h1": (H1_NUM, H1_CAT),
}

ROTATION_FEATURES = {"inc_arr_delay", "inc_dep_delay", "sched_turn", "leg_seq", "prev_origin"}


def feature_schema_hash(model_id: str) -> str:
    num, cat = FEATURE_SETS[model_id]
    return hashlib.sha256(("|".join(num) + "#" + "|".join(cat) + FEATURE_SCHEMA_VERSION).encode()).hexdigest()[:12]


@dataclass
class HistoryStats:
    """Trailing statistics over [ops_date - W, ops_date) (strictly earlier days)."""

    ops_date: date
    by_station_hour: pd.DataFrame
    by_route: pd.DataFrame
    by_flight: pd.DataFrame
    by_station: pd.DataFrame
    by_arr: pd.DataFrame
    global_median_dep_delay: float
    n_legs: int

    def digest(self) -> str:
        h = hashlib.sha256()
        for df in (self.by_station_hour, self.by_route, self.by_flight, self.by_station, self.by_arr):
            h.update(pd.util.hash_pandas_object(df.round(6), index=True).values.tobytes())
        return h.hexdigest()[:16]


def hour_ist_from_utc(ts_utc: pd.Series) -> pd.Series:
    m = ts_utc.dt.hour * 60 + ts_utc.dt.minute + ts_utc.dt.second / 60.0
    return ((m + IST_OFFSET_MIN) % 1440) / 60.0


def _agg(df: pd.DataFrame, key: str, val: str, name: str) -> pd.DataFrame:
    g = df.groupby(key)[val]
    p15 = df.assign(_g=(df[val] > 15).astype(float)).groupby(key)._g.sum() / g.count().where(g.count() > 0)
    return pd.DataFrame({f"{name}_mean": g.mean(), f"{name}_p15": p15, f"{name}_n": g.count().astype(float)})


def build_history_stats(history: pd.DataFrame, ops_date: date, window_days: int = HISTORY_WINDOW_DAYS) -> HistoryStats:
    """history: operated legs with columns date (ops date), flt, dep, arr, std_utc (tz-aware UTC), dep_delay_min,
    arr_delay_min, blk_dev (actual - scheduled block, may be NaN), optional ts_bad.
    Only rows with ops_date - window <= date < ops_date are used (day-shifted; no same-day information)."""
    d = pd.to_datetime(history["date"])
    lo, hi = pd.Timestamp(ops_date - timedelta(days=window_days)), pd.Timestamp(ops_date)
    H = history[(d >= lo) & (d < hi)]
    if "ts_bad" in H:
        H = H[~H.ts_bad.astype(bool)]
    H = H.assign(route=H.dep + "-" + H.arr,
                 station_hour=H.dep + "_" + (hour_ist_from_utc(H.std_utc) // 1).astype(int).astype(str))
    rt = _agg(H, "route", "dep_delay_min", "h_rt")
    rt["h_blk_mean"] = H.groupby("route").blk_dev.mean() if "blk_dev" in H else np.nan
    arr = pd.DataFrame({"h_arr_mean": H.groupby("arr").arr_delay_min.mean()})
    med = float(H.dep_delay_min.median()) if len(H) else 0.0
    return HistoryStats(ops_date, _agg(H, "station_hour", "dep_delay_min", "h_sh"), rt,
                        _agg(H, "flt", "dep_delay_min", "h_fl"), _agg(H, "dep", "dep_delay_min", "h_st"), arr, med,
                        len(H))


_HIST_COLS = {"h_sh_mean": ("by_station_hour", "station_hour"), "h_sh_p15": ("by_station_hour", "station_hour"),
              "h_sh_n": ("by_station_hour", "station_hour"), "h_rt_mean": ("by_route", "route"),
              "h_rt_p15": ("by_route", "route"), "h_fl_mean": ("by_flight", "flt"), "h_fl_p15": ("by_flight", "flt"),
              "h_fl_n": ("by_flight", "flt"), "h_st_mean": ("by_station", "dep"), "h_st_p15": ("by_station", "dep"),
              "h_blk_mean": ("by_route", "route"), "h_arr_mean": ("by_arr", "arr")}


def attach_h0_features(L: pd.DataFrame, hist: HistoryStats | None) -> pd.DataFrame:
    """L: state table (network.state). Adds the H0 feature columns in place and returns L.
    Schedule counts use the legs not cancelled as of the snapshot (research counted operated legs: disclosed shift)."""
    L["hour_ist"] = hour_ist_from_utc(L.std_utc)
    od = pd.to_datetime(L.ops_date)
    L["dow"] = od.dt.dayofweek.astype(float)
    L["month"] = od.dt.month.astype(float)
    L["is_int"] = L.is_int.astype(float)
    L["wet_lease"] = L.wet_lease.astype(float)
    L["sched_block_min"] = L.block.astype(float)
    sta_hour = hour_ist_from_utc(L.sta_utc) // 1
    L["station_hour"] = L.dep + "_" + (L.hour_ist // 1).astype(int).astype(str)
    live = (~L.cancelled_snapshot).astype(float)
    key_day = L.ops_date.astype(str)
    L["dep_sched_day"] = live.groupby([key_day, L.dep]).transform("sum")
    L["dep_sched_hour"] = live.groupby([key_day, L.station_hour]).transform("sum")
    L["arr_sched_hour"] = live.groupby([key_day, L.arr, sta_hour]).transform("sum")
    L["route"] = L.dep + "-" + L.arr
    for c, (tab, key) in _HIST_COLS.items():
        L[c] = L[key].map(getattr(hist, tab)[c]).astype(float) if hist is not None else np.nan
        if c.endswith("_n") and hist is not None:
            L[c] = L[c].fillna(0.0)  # training definition: no history => count 0 (means/rates stay NaN)
    return L


def station_window_features(L: pd.DataFrame, t: np.ndarray, window_min: float = 120.0):
    """Mean dep delay / count of legs that DEPARTED from the same station in [t - W, t), and the network-wide
    mean, using only realised departures in the snapshot (atd known). t: per-row time in state minutes (NaN = none)."""
    n = len(L)
    st_mean = np.full(n, np.nan)
    st_cnt = np.zeros(n)
    net = np.full(n, np.nan)
    done = L[L.atd_m.notna()].sort_values("atd_m")
    if done.empty:
        return st_mean, st_cnt, net
    av = done.atd_m.to_numpy(float)
    cs = np.concatenate([[0.0], np.cumsum(done.obs_dep_delay.to_numpy(float))])
    ok = ~np.isnan(t)
    hi = np.searchsorted(av, t[ok], "left")
    lo = np.searchsorted(av, t[ok] - window_min, "left")
    net[ok] = np.where(hi - lo > 0, (cs[hi] - cs[lo]) / np.maximum(hi - lo, 1), np.nan)
    deps = L.dep.to_numpy()
    for s, g in done.groupby("dep"):
        a = g.atd_m.to_numpy(float)
        c = np.concatenate([[0.0], np.cumsum(g.obs_dep_delay.to_numpy(float))])
        idx = np.flatnonzero((deps == s) & ok)
        if len(idx) == 0:
            continue
        hh = np.searchsorted(a, t[idx], "left")
        ll = np.searchsorted(a, t[idx] - window_min, "left")
        k = hh - ll
        st_cnt[idx] = k
        st_mean[idx] = np.where(k > 0, (c[hh] - c[ll]) / np.maximum(k, 1), np.nan)
    return st_mean, st_cnt, net


def model_frame(F: pd.DataFrame, model_id: str, categories: dict[str, list]) -> pd.DataFrame:
    """Exact model input frame; categoricals pinned to the training categories (unseen -> NaN, as in LightGBM)."""
    num, cat = FEATURE_SETS[model_id]
    X = pd.DataFrame({c: F[c].to_numpy(float) for c in num})
    for c in cat:
        src = "ac_type" if c == "ac_type_assigned" else c
        X[c] = pd.Categorical(F[src].astype(object).to_numpy(), categories=categories.get(c))
    return X
