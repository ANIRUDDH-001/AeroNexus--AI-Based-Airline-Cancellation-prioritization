"""Capability registry: what the core can and cannot evaluate with the data actually available.

A constraint whose data is unavailable is reported UNKNOWN (never SATISFIED). Capability status changes only when
the named data dependency (J-register item) is delivered and validated. Nothing here is inferred or invented.
"""
from __future__ import annotations

from aeronexus_core.contracts.types import (
    Capability,
    CapabilityStatus,
    ConstraintBasis,
    ConstraintEvaluation,
    ConstraintStatus,
)

_U, _P, _A = CapabilityStatus.UNAVAILABLE, CapabilityStatus.PARTIAL, CapabilityStatus.AVAILABLE

CAPABILITIES: dict[str, tuple[CapabilityStatus, str, str | None]] = {
    "crew_legality": (_U, "No crew roster, pairings or duty times; qualification counts are not availability", "J#3"),
    "pax_connections": (_U, "No passenger itineraries / connection data", "J#5"),
    "maintenance": (_U, "No maintenance plan or aircraft-availability windows", "J#6"),
    "airport_slots": (_U, "No slot allocations or airport capacities", "J#7"),
    "curfews": (_P, "curfews_v1: 293 NOTAM-derived station closure rules (many with swapped/ambiguous dates, mostly "
                    "future validity); curfew cost semantics unverified; evaluated only where date resolution is unambiguous", "J#8"),
    "min_turn_confirmed": (_U, "Only empirical turn distributions; no confirmed minimum ground times", "J#4"),
    "aircraft_rotation": (_P, "Tail continuity from operated legs (retrospective) or R2 inference (confidence-scored); "
                              "planned rotations not available", "J#1"),
    "load_factor": (_P, "pax_booked / seats available per leg, but the booking-snapshot timing is undocumented", "J#2"),
    "cost_semantics": (_P, "55 cost parameters available; unit/currency/conditionality UNVERIFIED -> objectives in "
                           "solver_units_unverified, never authoritative", "A-005"),
    "cancellation_timing": (_U, "Cancellation decision timestamps unknown; retrospective replay reveals cancellations "
                                "by configured rule", "J#2"),
    "delay_forecast": (_A, "D3c hybrid / D1 day-ahead models with grouped conformal intervals", None),
    "network_simulation": (_A, "Tail-chain delay propagation (D3c hybrid residual on the physical rule)", None),
    "cut_allocation": (_A, "Exact k-best allocation of a controller cut target under the stated cost interpretation", None),
    "network_recovery": (_P, "Experimental: supported constraints only (rotation continuity, configured delay policy)", None),
}

UNKNOWN_FOR_DECISIONS = ("crew_legality", "pax_connections", "maintenance", "airport_slots", "curfews", "min_turn_confirmed")


# core operation -> the capability that states whether it can execute as advertised
OPERATION_CAPABILITY = {"forecast": "delay_forecast", "allocate_cuts": "cut_allocation", "simulate": "network_simulation",
                        "recommend_recovery": "network_recovery", "reconstruct": "aircraft_rotation"}


def capabilities(overrides: dict[str, tuple[CapabilityStatus, str]] | None = None) -> list[Capability]:
    """The static data-capability table, with `overrides` (capability_id -> (status, reason)) applied.

    The static table describes what the data can support when every artifact is present. A running service must pass
    overrides derived from what it actually loaded (CoreService.capabilities), so that nothing is advertised as
    AVAILABLE when the operation cannot execute."""
    out = []
    for k, (s, r, d) in CAPABILITIES.items():
        if overrides and k in overrides:
            s, r = overrides[k]
        out.append(Capability(capability_id=k, status=s, reason=r, data_dependency=d))
    return out


# constraints that a cancellation-only plan cannot violate (it creates no new or retimed movement)
NOT_APPLICABLE_TO_CANCELLATION = ("airport_slots", "curfews", "min_turn_confirmed")


def unknown_constraints(cancellation_only: bool = False) -> list[ConstraintEvaluation]:
    out = []
    for k in UNKNOWN_FOR_DECISIONS:
        if cancellation_only and k in NOT_APPLICABLE_TO_CANCELLATION:
            out.append(ConstraintEvaluation(constraint_id=k, status=ConstraintStatus.NOT_APPLICABLE, basis=ConstraintBasis.STRUCTURAL,
                                            detail="cancellation creates no new or retimed movement"))
        else:
            out.append(ConstraintEvaluation(constraint_id=k, status=ConstraintStatus.UNKNOWN, basis=ConstraintBasis.NONE,
                                            detail=CAPABILITIES[k][1]))
    return out
