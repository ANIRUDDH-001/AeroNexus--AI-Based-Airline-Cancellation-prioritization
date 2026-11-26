"""Minimal hand-written fixtures for core unit tests. NOT operational data and never presented as evidence.

The cost rows use the registry's neutral term keys with round test values chosen for hand-checkable arithmetic.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from aeronexus_core.contracts.types import LegState, LegStatus, NetworkSnapshot, TailProvenance

UTC = UTC
D = date(2030, 1, 15)
T0 = datetime(2030, 1, 15, 0, 0, tzinfo=UTC)  # fixture clock origin

TEST_COST_ROWS = [  # neutral term keys as labels (generic test rows, not the airline's dictionary)
    {"scope": "Solver", "label": "cancel_dom", "value_raw": "100"},
    {"scope": "Solver", "label": "cancel_int", "value_raw": "200"},
    {"scope": "Solver", "label": "freq_on", "value_raw": "TRUE"},
    {"scope": "Solver", "label": "freq_red_pct", "value_raw": "20"},
    {"scope": "Solver", "label": "freq_max_pct", "value_raw": "75"},
    {"scope": "Solver", "label": "full_booked", "value_raw": "50"},
    {"scope": "Solver", "label": "ccn_cost", "value_raw": "1000"},
    {"scope": "Solver", "label": "ccn_period_min", "value_raw": "5:00"},
    {"scope": "Solver", "label": "delay_pm_dom", "value_raw": "2"},
    {"scope": "Solver", "label": "delay_pm_int", "value_raw": "3"},
    {"scope": "Solver", "label": "delay_base", "value_raw": "10"},
    {"scope": "Solver", "label": "otp_break", "value_raw": "20"},
    {"scope": "Solver", "label": "otp_thr_min", "value_raw": "0:15"},
    {"scope": "Solver", "label": "otp_svc", "value_raw": "J"},
    {"scope": "Solver", "label": "otp_stations", "value_raw": "AAA"},
    {"scope": "Solver", "label": "max_delay_min", "value_raw": "5:00"},
]


def leg(lid, o, d, std_min, blk=60, status=LegStatus.SCHEDULED, tail=None, pax=None, seats=None, intl=False,
        atd=None, ata=None, ops=D, flt=None) -> LegState:
    std = T0 + timedelta(minutes=std_min)
    return LegState(leg_id=lid, flight_number=flt or lid, ops_date=ops, origin=o, destination=d, std_utc=std,
                    sta_utc=std + timedelta(minutes=blk), is_international=intl, status=status,
                    atd_utc=None if atd is None else T0 + timedelta(minutes=atd),
                    ata_utc=None if ata is None else T0 + timedelta(minutes=ata), tail_id=tail,
                    tail_provenance=TailProvenance.ACTUAL_KNOWN if tail else TailProvenance.UNASSIGNED,
                    seats=seats, pax_booked=pax, service_type="J", aircraft_type="320")


def snapshot(legs, as_of_min=0, sid="fx") -> NetworkSnapshot:
    return NetworkSnapshot(snapshot_id=sid, as_of_utc=T0 + timedelta(minutes=as_of_min), ops_date=D,
                           data_version="fixture", legs=legs)


def hub_day() -> NetworkSnapshot:
    """Hub AAA with out-and-back cycles to BBB (4/day), CCC (2/day), DDD (1/day, international)."""
    L = []
    for i, t in enumerate((60, 180, 300, 420)):
        L.append(leg(f"B{i}o", "AAA", "BBB", t, tail=f"T{i}", pax=100 + 10 * i, seats=180))
        L.append(leg(f"B{i}b", "BBB", "AAA", t + 90, tail=f"T{i}", pax=120, seats=180))
    for i, t in enumerate((120, 360)):
        L.append(leg(f"C{i}o", "AAA", "CCC", t, tail=f"U{i}", pax=170, seats=180))
        L.append(leg(f"C{i}b", "CCC", "AAA", t + 90, tail=f"U{i}" if i == 0 else "U9", pax=90, seats=180))
    L.append(leg("D0o", "AAA", "DDD", 200, tail="V0", pax=150, seats=180, intl=True))
    L.append(leg("D0b", "DDD", "AAA", 290, tail="V0", pax=150, seats=180, intl=True))
    L.append(leg("X0", "AAA", "BBB", 30, status=LegStatus.CANCELLED))  # already cancelled (sunk)
    L.append(leg("Y0", "AAA", "CCC", 10, tail="W0", status=LegStatus.DEPARTED, atd=12))  # departed: never a unit
    return snapshot(L, as_of_min=15)
