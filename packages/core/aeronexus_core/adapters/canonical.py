"""Reference adapter: canonical confidential tables -> decision-time NetworkSnapshot (CONTRACT §2).

Used by core benchmarks and real-data tests. The data service (Codex) may reuse or replace it; the contract is the
NetworkSnapshot, not this module. Reads only from the confidential root (never from the repo tree).

Rules applied (all stated in snapshot.attributes):
* actual times are kept only if <= as_of (future masked); status follows from the kept actuals;
* cancellation reveal: "at_std" (default, CONTRACT recommendation): a cancelled leg is CANCELLED only if STD <= as_of,
  otherwise presented as SCHEDULED without a tail; "all": every cancellation of the day is known; "none": every
  cancelled leg is presented as SCHEDULED (counterfactual baseline for cut-allocation replays);
* tails: decision-time rule (ACTUAL_KNOWN for legs departed by as_of and for the next leg of a tail whose incoming leg
  has departed; else UNASSIGNED) unless retrospective_tail=True (as-operated tails for all operated legs, labelled);
* context legs: legs of the previous ops day whose STD is within 12 h before the ops-day start (incoming aircraft).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from aeronexus_core.contracts.types import LegState, LegStatus, NetworkSnapshot, TailProvenance
from aeronexus_core.forecast.registry import confidential_root
from aeronexus_core.network.state import e0_utc

COLS = ["record_id", "date", "flt", "svc_type", "movement_class", "is_final_movement", "ac_owner", "reg",
        "ac_type_assigned", "dep", "arr", "std_utc", "sta_utc", "atd_utc", "ata_utc", "time_resolution", "pax_booked",
        "seats", "is_int", "dep_delay_min", "arr_delay_min", "sched_block_min"]
KEEP_CLASSES = ("operated", "diverted", "cancelled")


@lru_cache(maxsize=2)
def _legs(root: str) -> pd.DataFrame:
    L = pd.read_parquet(Path(root) / "data" / "canonical" / "legs_v1_1.parquet", columns=COLS)
    L = L[L.is_final_movement & L.movement_class.isin(KEEP_CLASSES)].copy()
    L["ops_date"] = pd.to_datetime(L.date).dt.date
    ts = Path(root) / "data" / "features" / "ts_confidence_v1.parquet"
    if ts.exists():
        t = pd.read_parquet(ts, columns=["record_id", "ts_conf"])
        L = L.merge(t, on="record_id", how="left")
    else:
        L["ts_conf"] = None
    return L.sort_values(["std_utc", "record_id"]).reset_index(drop=True)


def canonical_legs(root: str | Path | None = None) -> pd.DataFrame:
    return _legs(str(root or confidential_root()))


def history_for_day(ops_date: date, window_days: int = 28, root: str | Path | None = None) -> pd.DataFrame:
    """Operated legs of [ops_date - window, ops_date) with the columns build_history_stats expects."""
    L = canonical_legs(root)
    lo = ops_date - timedelta(days=window_days)
    H = L[(L.ops_date >= lo) & (L.ops_date < ops_date) & L.movement_class.isin(["operated", "diverted"]) & L.reg.notna()]
    blk = (H.ata_utc - H.atd_utc).dt.total_seconds() / 60 - H.sched_block_min
    return pd.DataFrame({"date": pd.to_datetime(H.ops_date), "flt": H.flt, "dep": H.dep, "arr": H.arr, "std_utc": H.std_utc,
                         "dep_delay_min": H.dep_delay_min, "arr_delay_min": H.arr_delay_min, "blk_dev": blk,
                         "ts_bad": H.ts_conf.isin(["unresolved", "alt_plus1440_high"]).to_numpy()})


def _i(v) -> int | None:
    return None if v is None or pd.isna(v) else int(v)


def snapshot_for_day(ops_date: date, as_of_utc: datetime, cancel_reveal: str = "at_std", retrospective_tail: bool = False,
                     root: str | Path | None = None, stations: set[str] | None = None) -> NetworkSnapshot:
    if cancel_reveal not in ("at_std", "all", "none"):
        raise ValueError("cancel_reveal must be at_std | all | none")
    L = canonical_legs(root)
    E0 = pd.Timestamp(e0_utc(ops_date))
    day = L[L.ops_date == ops_date]
    ctx = L[(L.ops_date == ops_date - timedelta(days=1)) & (L.std_utc >= E0 - pd.Timedelta(hours=12))]
    F = pd.concat([ctx, day])
    if stations:
        F = F[F.dep.isin(stations) | F.arr.isin(stations)]
    F = F.reset_index(drop=True)
    asof = pd.Timestamp(as_of_utc)
    canc = F.movement_class.eq("cancelled").to_numpy()
    std = F.std_utc
    revealed = canc & {"at_std": (std <= asof).to_numpy(), "all": np.ones(len(F), bool),
                       "none": np.zeros(len(F), bool)}[cancel_reveal]
    atd_ok = F.atd_utc.notna().to_numpy() & (F.atd_utc <= asof).fillna(False).to_numpy() & ~canc
    ata_ok = atd_ok & F.ata_utc.notna().to_numpy() & (F.ata_utc <= asof).fillna(False).to_numpy()
    reg = F.reg.to_numpy(object)
    has_reg = ~pd.isna(F.reg).to_numpy()
    if retrospective_tail:
        known_tail = has_reg & ~canc
    else:
        known_tail = atd_ok & has_reg
        last_departed: set = set()
        nxt_given: set = set()
        for i in np.argsort(F.std_utc.to_numpy(), kind="stable"):  # next leg of a tail whose incoming leg departed
            if not has_reg[i] or canc[i]:
                continue
            r = reg[i]
            if atd_ok[i]:
                last_departed.add(r)
                nxt_given.discard(r)
            elif r in last_departed and r not in nxt_given:
                known_tail[i] = True
                nxt_given.add(r)
                last_departed.discard(r)
    legs, dropped = [], 0
    for k, g in enumerate(F.to_dict("records")):
        if not (g["sta_utc"] > g["std_utc"]):  # same-station legs are kept (real operated movements)
            dropped += 1
            continue
        status = (LegStatus.CANCELLED if revealed[k] else LegStatus.ARRIVED if ata_ok[k]
                  else LegStatus.DEPARTED if atd_ok[k] else LegStatus.SCHEDULED)
        tail = str(reg[k]) if known_tail[k] and status != LegStatus.CANCELLED else None
        attrs = {}
        if g["movement_class"] == "diverted" and status == LegStatus.ARRIVED:
            attrs["diverted"] = True
        legs.append(LegState(
            leg_id=str(g["record_id"]), flight_number=str(g["flt"]), ops_date=g["ops_date"], origin=g["dep"],
            destination=g["arr"], std_utc=g["std_utc"].to_pydatetime(), sta_utc=g["sta_utc"].to_pydatetime(),
            is_international=bool(g["is_int"]) if pd.notna(g["is_int"]) else False,
            wet_lease=None if pd.isna(g["ac_owner"]) else bool(g["ac_owner"] != "6E"),
            service_type=None if pd.isna(g["svc_type"]) else str(g["svc_type"]),
            aircraft_type=None if pd.isna(g["ac_type_assigned"]) else str(g["ac_type_assigned"]), status=status,
            atd_utc=g["atd_utc"].to_pydatetime() if atd_ok[k] else None,
            ata_utc=g["ata_utc"].to_pydatetime() if ata_ok[k] else None, tail_id=tail,
            tail_provenance=TailProvenance.ACTUAL_KNOWN if tail else TailProvenance.UNASSIGNED,
            seats=_i(g["seats"]), pax_booked=_i(g["pax_booked"]),
            timestamp_quality=None if pd.isna(g["ts_conf"]) else str(g["ts_conf"]), attributes=attrs))
    return NetworkSnapshot(
        snapshot_id=f"canonical:{ops_date.isoformat()}@{asof.isoformat()}:{cancel_reveal}:{'retro' if retrospective_tail else 'dt'}",
        as_of_utc=as_of_utc, ops_date=ops_date, data_version="legs_v1_1", legs=legs,
        attributes={"retrospective_tail": retrospective_tail, "cancel_reveal": cancel_reveal, "dropped_invalid_legs": dropped,
                    "context_hours_before_ops_day": 12, "source": "aeronexus_core.adapters.canonical"})


def rotation_history_for_day(ops_date: date, window_days: int = 28, root: str | Path | None = None) -> pd.DataFrame:
    """Operated legs with their operated tail over [ops_date - max(window, 7), ops_date) — strictly earlier days —
    for the R2 reconstruction priors (line predecessor over the window, same flight 7 days earlier)."""
    L = canonical_legs(root)
    lo = ops_date - timedelta(days=max(window_days, 7))
    H = L[(L.ops_date >= lo) & (L.ops_date < ops_date) & L.movement_class.isin(["operated", "diverted"]) & L.reg.notna()]
    return pd.DataFrame({"date": pd.to_datetime(H.ops_date), "flt": H.flt.astype(str), "dep": H.dep, "reg": H.reg.astype(str),
                         "std_utc": H.std_utc}).reset_index(drop=True)
