"""Cancellation-family cost terms (interpretation o1_cancel_family_v1), leg-level and route-level.

Route term (per directed route r = (origin, destination) on the ops day):
    rc(n) = n * base_r * (1 - min(MAX, RED * (f_r - n)))      if the frequent-route reduction is enabled
    rc(n) = n * base_r                                        otherwise
where f_r = scheduled legs on r in the ops day (snapshot), n = legs of r cancelled. Already-cancelled legs n0 are
sunk: the objective of a decision is the INCREMENT rc(n0 + m) - rc(n0).
Leg term: FULL * load_factor (pax_booked / seats) for every newly cancelled leg, plus (optional, off by default)
cancel-close-to-now cost when STD - as_of < period.

rc is convex in n (linear while the reduction is capped, quadratic after), so per-route marginal costs are
non-decreasing; this is checked numerically at solve time rather than assumed.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from aeronexus_core.costs.registry import Interpretation


@dataclass(frozen=True)
class CancelParams:
    base_dom: float
    base_int: float
    freq_on: bool
    red: float  # fraction per alternative
    max_red: float  # fraction
    full: float
    ccn_on: bool
    ccn_cost: float
    ccn_period_min: float

    @classmethod
    def from_interpretation(cls, it: Interpretation) -> CancelParams:
        v = it.values
        return cls(float(v["cancel_dom"]), float(v["cancel_int"]), bool(v["freq_on"]), float(v["freq_red_pct"]) / 100.0,
                   float(v["freq_max_pct"]) / 100.0, float(v["full_booked"]), bool(it.variant.get("cancel_close_to_now", False)),
                   float(v["ccn_cost"]), float(v["ccn_period_min"]))

    def base(self, is_int: bool) -> float:
        return self.base_int if is_int else self.base_dom


def route_cost(n: int | np.ndarray, f: int, base: float, P: CancelParams):
    n = np.asarray(n, float)
    if not P.freq_on:
        return n * base
    return n * base * (1.0 - np.minimum(P.max_red, P.red * (f - n)))


def route_increment(m: int, n0: int, f: int, base: float, P: CancelParams) -> float:
    return float(route_cost(n0 + m, f, base, P) - route_cost(n0, f, base, P))


def leg_cost(lf: float, minutes_to_std: float, P: CancelParams) -> tuple[float, float]:
    """(load-factor term, cancel-close-to-now term) for one newly cancelled leg."""
    ccn = P.ccn_cost if (P.ccn_on and minutes_to_std < P.ccn_period_min) else 0.0
    return P.full * lf, ccn


@dataclass(frozen=True)
class RouteInfo:
    f: int  # scheduled legs in the ops day
    n0: int  # already cancelled at the snapshot
    is_int: bool


def recompute_cancel_objective(leg_ids: list[str], legs: dict[str, dict], routes: dict[tuple[str, str], RouteInfo],
                               P: CancelParams) -> dict:
    """Independent recomputation from a flat leg list (no group tables, no solver state).

    legs: leg_id -> {"route": (o, d), "lf": float, "minutes_to_std": float}. Returns total and per-term breakdown."""
    if len(set(leg_ids)) != len(leg_ids):
        raise ValueError("duplicate leg in plan")
    by_route: dict[tuple[str, str], int] = {}
    lf_term = ccn_term = 0.0
    for lid in leg_ids:
        g = legs[lid]
        by_route[g["route"]] = by_route.get(g["route"], 0) + 1
        a, b = leg_cost(g["lf"], g["minutes_to_std"], P)
        lf_term += a
        ccn_term += b
    route_term = 0.0
    for r, m in by_route.items():
        ri = routes[r]
        if ri.n0 + m > ri.f:
            raise ValueError(f"route {r}: cancelled {ri.n0 + m} > scheduled {ri.f}")
        route_term += route_increment(m, ri.n0, ri.f, P.base(ri.is_int), P)
    return {"total": route_term + lf_term + ccn_term, "route_base": route_term, "load_factor": lf_term,
            "cancel_close_to_now": ccn_term, "legs_by_route": {"-".join(map(str, r)): m for r, m in sorted(by_route.items())}}
