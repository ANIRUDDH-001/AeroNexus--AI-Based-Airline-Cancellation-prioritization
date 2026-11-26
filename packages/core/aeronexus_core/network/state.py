"""Array-backed decision-time network state built from a NetworkSnapshot (or an equivalent frame).

Time unit: float minutes relative to E0 = ops_date 00:00 IST expressed in UTC. Context legs of the previous ops day
(e.g. the last arrival of a tail) get negative times. Rows are legs; rotations ("chains") are index arrays per tail,
ordered by STD, built only from legs that are not cancelled at the snapshot and have a tail.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, timezone

import numpy as np
import pandas as pd

from aeronexus_core.contracts.types import LegStatus, NetworkSnapshot
from aeronexus_core.forecast.features import HistoryStats, attach_h0_features, station_window_features

LINK_GAP_MIN = 18 * 60  # research chain link: next STD within 18 h of previous STD


def e0_utc(ops_date: date) -> datetime:
    return datetime.combine(ops_date, time(0, 0), tzinfo=timezone(timedelta(minutes=330))).astimezone(UTC)


def snapshot_frame(s: NetworkSnapshot) -> pd.DataFrame:
    rows = []
    for g in s.legs:
        rows.append({
            "leg_id": g.leg_id, "flt": g.flight_number, "ops_date": g.ops_date, "dep": g.origin, "arr": g.destination,
            "std_utc": g.std_utc, "sta_utc": g.sta_utc, "is_int": bool(g.is_international),
            "wet_lease": np.nan if g.wet_lease is None else float(g.wet_lease), "ac_type": g.aircraft_type,
            "status": g.status.value, "atd_utc": g.atd_utc, "ata_utc": g.ata_utc, "tail_id": g.tail_id,
            "tail_prov": g.tail_provenance.value, "tail_conf": g.tail_confidence, "seats": g.seats, "pax": g.pax_booked,
            "svc": g.service_type, "ts_quality": g.timestamp_quality})
    F = pd.DataFrame(rows)
    for c in ("std_utc", "sta_utc", "atd_utc", "ata_utc"):
        F[c] = pd.to_datetime(F[c], utc=True)
    return F


@dataclass
class NetworkState:
    L: pd.DataFrame  # one row per leg (static attributes + H0 features)
    ops_date: date
    as_of_m: float
    snapshot_id: str
    snapshot_hash: str
    retrospective_tail: bool
    chains: dict[str, np.ndarray] = field(default_factory=dict)
    leg_index: dict[str, int] = field(default_factory=dict)

    @property
    def n(self) -> int:
        return len(self.L)


def build_state(F: pd.DataFrame, ops_date: date, as_of_utc: datetime, history: HistoryStats | None,
                snapshot_id: str = "frame", retrospective_tail: bool = False) -> NetworkState:
    """F: frame with the snapshot_frame() columns. Adds minutes, chain links, H0 + station-window features."""
    L = F.copy().reset_index(drop=True)
    E0 = pd.Timestamp(e0_utc(ops_date))

    def to_m(s):
        return (pd.to_datetime(s, utc=True) - E0).dt.total_seconds() / 60.0

    L["std_m"], L["sta_m"] = to_m(L.std_utc), to_m(L.sta_utc)
    L["atd_m"], L["ata_m"] = to_m(L.atd_utc), to_m(L.ata_utc)
    L["block"] = L.sta_m - L.std_m
    L["obs_dep_delay"] = L.atd_m - L.std_m
    L["obs_arr_delay"] = L.ata_m - L.sta_m
    L["cancelled_snapshot"] = L.status.eq(LegStatus.CANCELLED.value)
    L["is_context"] = pd.to_datetime(L.ops_date).dt.date.ne(ops_date)
    L["wet_lease"] = L.wet_lease.astype(float)
    as_of_m = float((pd.Timestamp(as_of_utc) - E0).total_seconds() / 60.0)
    if (L.atd_m > as_of_m + 1e-9).any() or (L.ata_m > as_of_m + 1e-9).any():
        raise ValueError("LEAKAGE_DETECTED: actual time after as_of in state frame")
    live = L[~L.cancelled_snapshot & L.tail_id.notna()].sort_values(["tail_id", "std_m"], kind="stable")
    prev = np.full(len(L), -1)
    link_ok = np.zeros(len(L), bool)
    chains: dict[str, np.ndarray] = {}
    dep, arr, std = L.dep.to_numpy(), L.arr.to_numpy(), L.std_m.to_numpy()
    for t, g in live.groupby("tail_id", sort=False):
        idx = g.index.to_numpy()
        chains[t] = idx
        if len(idx) > 1:
            prev[idx[1:]] = idx[:-1]
            link_ok[idx[1:]] = (dep[idx[1:]] == arr[idx[:-1]]) & (std[idx[1:]] - std[idx[:-1]] < LINK_GAP_MIN)
    L["prev"] = prev
    L["linked"] = link_ok
    pm = np.maximum(prev, 0)
    L["sched_turn_static"] = np.where(prev >= 0, L.std_m.to_numpy() - L.sta_m.to_numpy()[pm], np.nan)
    L["prev_origin"] = np.where(prev >= 0, dep[pm], None)
    L["leg_seq_static"] = np.nan
    if len(live):
        seq = live.groupby(["tail_id", live.ops_date.astype(str)]).cumcount()
        L.loc[seq.index, "leg_seq_static"] = seq.to_numpy(float)
    attach_h0_features(L, history)
    t1 = np.where(prev >= 0, L.ata_m.to_numpy(float)[pm], np.nan)
    L["stn_delay_2h_t1"], L["stn_n_2h_t1"], L["net_delay_2h_t1"] = station_window_features(L, t1)
    h = hashlib.sha256(pd.util.hash_pandas_object(
        L[["leg_id", "std_m", "status", "tail_id", "atd_m", "ata_m"]].astype(str), index=False).values.tobytes()).hexdigest()[:16]
    return NetworkState(L, ops_date, as_of_m, snapshot_id, h, retrospective_tail, chains,
                        {k: i for i, k in enumerate(L.leg_id)})


def state_from_snapshot(s: NetworkSnapshot, history: HistoryStats | None) -> NetworkState:
    return build_state(snapshot_frame(s), s.ops_date, s.as_of_utc, history, s.snapshot_id,
                       bool(s.attributes.get("retrospective_tail", False)))
