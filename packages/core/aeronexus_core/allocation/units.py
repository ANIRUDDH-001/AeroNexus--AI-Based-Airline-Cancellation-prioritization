"""Build cancellable allocation units (cycles or legs) and separable cost groups from a NetworkSnapshot.

Eligibility (decision-time): status SCHEDULED, STD strictly after as_of. Departed / arrived / already-cancelled legs
are never units. CYCLE units pair an outbound leg s->X (STD in the request window) with the earliest unused X->s leg
of the same ops day whose STD >= STA_out + 20 min (research O1 pairing rule; an approximation of aircraft cycles —
the same-tail share is reported per unit). LEG units are single legs departing from or arriving at s in the window.

Groups: CYCLE -> (outstation, ops day): both directed routes s->X and X->s; LEG -> (directed route, ops day).
Route counts f (scheduled legs of the ops day, any status) and n0 (already cancelled) come from the whole snapshot.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np

from aeronexus_core.allocation.solver import Group
from aeronexus_core.contracts.types import AllocationUnitType, CycleUnit, LegState, LegStatus, NetworkSnapshot
from aeronexus_core.costs.cancel import CancelParams, RouteInfo, leg_cost, route_increment

PAIR_MIN_GAP = timedelta(minutes=20)
PAIRING = "earliest_return_same_opsday_min_gap_20m"


def route_key(g: LegState) -> tuple[str, str, str]:
    return (g.origin, g.destination, g.ops_date.isoformat())


def routes_from_snapshot(s: NetworkSnapshot) -> dict[tuple[str, str, str], RouteInfo]:
    f: dict = {}
    n0: dict = {}
    intl: dict = {}
    for g in s.legs:
        k = route_key(g)
        f[k] = f.get(k, 0) + 1
        n0[k] = n0.get(k, 0) + (g.status == LegStatus.CANCELLED)
        intl[k] = intl.get(k, False) or g.is_international
    return {k: RouteInfo(f[k], n0[k], intl[k]) for k in f}


def eligible(g: LegState, as_of: datetime) -> bool:
    return g.status == LegStatus.SCHEDULED and g.std_utc > as_of


@dataclass
class LegCostInfo:
    route: tuple[str, str, str]
    lf: float
    lf_filled: bool
    minutes_to_std: float


@dataclass
class UnitSet:
    unit_type: AllocationUnitType
    units: list[CycleUnit]
    unit_group: dict[str, str]
    legs: dict[str, LegCostInfo]
    routes: dict[tuple[str, str, str], RouteInfo]
    notes: list[str] = field(default_factory=list)
    lf_fill_value: float | None = None


def _load_factors(s: NetworkSnapshot) -> tuple[dict[str, float | None], float | None]:
    lf = {}
    for g in s.legs:
        lf[g.leg_id] = (g.pax_booked / g.seats) if (g.pax_booked is not None and g.seats) else None
    known = [v for v in lf.values() if v is not None]
    return lf, (float(np.median(known)) if known else None)


def build_units(s: NetworkSnapshot, station: str, ws: datetime, we: datetime, unit_type: AllocationUnitType) -> UnitSet:
    lf_raw, fill = _load_factors(s)
    notes = []
    legs: dict[str, LegCostInfo] = {}

    def info(g: LegState) -> LegCostInfo:
        if g.leg_id not in legs:
            v = lf_raw[g.leg_id]
            legs[g.leg_id] = LegCostInfo(route_key(g), v if v is not None else (fill if fill is not None else 0.0), v is None,
                                         (g.std_utc - s.as_of_utc).total_seconds() / 60.0)
        return legs[g.leg_id]

    units: list[CycleUnit] = []
    ug: dict[str, str] = {}
    el = [g for g in s.legs if eligible(g, s.as_of_utc)]
    same = [g.leg_id for g in el if g.origin == g.destination]
    if same:  # purpose unknown (test/positioning/local sortie): never offered as a cancellation candidate
        el = [g for g in el if g.origin != g.destination]
        notes.append(f"{len(same)} same-station leg(s) (origin == destination) excluded from cancellation candidates")
    if unit_type == AllocationUnitType.LEG:
        for g in sorted(el, key=lambda x: (x.std_utc, x.leg_id)):
            if station not in (g.origin, g.destination) or not (ws <= g.std_utc < we):
                continue
            li = info(g)
            uid = f"L:{g.leg_id}"
            other = g.destination if g.origin == station else g.origin
            units.append(CycleUnit(unit_id=uid, leg_ids=[g.leg_id], anchor_station=station, outstation=other,
                                   direction="OUT" if g.origin == station else "BACK", is_international=g.is_international,
                                   load_factor_sum=li.lf, load_factor_filled=li.lf_filled, pairing=None))
            ug[uid] = f"{g.origin}-{g.destination}@{g.ops_date.isoformat()}"
    else:
        outs = sorted([g for g in el if g.origin == station and ws <= g.std_utc < we], key=lambda x: (x.std_utc, x.leg_id))
        ins_by: dict[tuple[str, str], list[LegState]] = {}
        for g in el:
            if g.destination == station:
                ins_by.setdefault((g.origin, g.ops_date.isoformat()), []).append(g)
        for v in ins_by.values():
            v.sort(key=lambda x: (x.std_utc, x.leg_id))
        used: set[str] = set()
        unpaired = 0
        for o in outs:
            cand = [b for b in ins_by.get((o.destination, o.ops_date.isoformat()), [])
                    if b.leg_id not in used and b.std_utc >= o.sta_utc + PAIR_MIN_GAP]
            if not cand:
                unpaired += 1
                continue
            b = cand[0]
            used.add(b.leg_id)
            lo, lb = info(o), info(b)
            same = "unknown" if (o.tail_id is None or b.tail_id is None) else str(o.tail_id == b.tail_id).lower()
            uid = f"C:{o.leg_id}+{b.leg_id}"
            units.append(CycleUnit(unit_id=uid, leg_ids=[o.leg_id, b.leg_id], anchor_station=station, outstation=o.destination,
                                   direction="CYCLE", is_international=o.is_international or b.is_international,
                                   load_factor_sum=lo.lf + lb.lf, load_factor_filled=lo.lf_filled or lb.lf_filled,
                                   pairing=f"{PAIRING};same_tail={same}"))
            ug[uid] = f"{o.destination}@{o.ops_date.isoformat()}"
        if unpaired:
            notes.append(f"{unpaired} outbound legs in the window had no eligible same-day return and are not CYCLE units")
    n_fill = sum(1 for u in units if u.load_factor_filled)
    if n_fill:
        notes.append(f"{n_fill} units use an imputed load factor (snapshot median {fill}); estimate, not data"
                     if fill is not None else f"{n_fill} units have no load factor; load-factor term set to 0 (capability missing)")
    return UnitSet(unit_type, units, ug, legs, routes_from_snapshot(s), notes, fill)


def build_groups(us: UnitSet, P: CancelParams, mandatory: set[str], allowed: set[str]) -> tuple[list[Group], dict[str, float]]:
    """Separable groups over the allowed units. Returns (groups, per-unit leg-cost)."""
    by: dict[str, list[CycleUnit]] = {}
    for u in us.units:
        if u.unit_id in allowed:
            by.setdefault(us.unit_group[u.unit_id], []).append(u)
    groups, ucost = [], {}
    for name in sorted(by):
        us_ = sorted(by[name], key=lambda u: u.unit_id)
        costs = []
        for u in us_:
            c = 0.0
            for lid in u.leg_ids:
                a, b = leg_cost(us.legs[lid].lf, us.legs[lid].minutes_to_std, P)
                c += a + b
            costs.append(c)
            ucost[u.unit_id] = c
        rts = sorted({us.legs[lid].route for lid in us_[0].leg_ids})
        n = len(us_)
        cc = np.zeros(n + 1)
        for r in rts:
            ri = us.routes[r]
            for m in range(1, n + 1):
                cc[m] += route_increment(m, ri.n0, ri.f, P.base(ri.is_int), P)
        groups.append(Group(name, [u.unit_id for u in us_], np.array(costs), cc,
                            frozenset(u.unit_id for u in us_ if u.unit_id in mandatory)))
    return groups, ucost
