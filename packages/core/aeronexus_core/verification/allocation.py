"""Independent verification of a cut-allocation plan.

Deliberately does NOT reuse the solver's groups, tables or unit costs: eligibility is re-derived from the raw
snapshot legs and the objective is recomputed from a flat leg list (costs.cancel.recompute_cancel_objective).
A plan that fails any check is never returned as a valid recommendation (status FAILED_VERIFICATION).
"""
from __future__ import annotations

import math
import numbers

from aeronexus_core.capability.registry import NOT_APPLICABLE_TO_CANCELLATION, UNKNOWN_FOR_DECISIONS
from aeronexus_core.contracts.types import (
    CutAllocationRequest,
    FeasibilityScope,
    LegStatus,
    VerificationCheck,
    VerificationReport,
)
from aeronexus_core.costs.cancel import CancelParams, RouteInfo, recompute_cancel_objective

REL_TOL = 1e-6


def _lf(g) -> float | None:
    return (g.pax_booked / g.seats) if (g.pax_booked is not None and g.seats) else None


PAIR_GAP_S = 20 * 60  # O1 schedule-pairing rule (minimum scheduled gap); NOT a confirmed minimum-turn rule


def independent_units(req: CutAllocationRequest) -> dict[frozenset, str]:
    """Re-derive admissible units from raw snapshot legs, written independently of allocation.units.

    Returns {frozenset(leg_ids): expected unit id}. Eligible leg: SCHEDULED, STD strictly after as_of,
    origin != destination. CYCLE: outbound station->X with STD in [window_start, window_end), taken in (STD, leg_id)
    order, paired with the earliest not-yet-paired X->station leg of the same ops day whose STD >= outbound STA +
    20 min. This is a SCHEDULE pairing; it does not establish that one aircraft flies both legs.
    LEG: eligible leg departing from or arriving at the station with STD in the window.
    """
    s = req.snapshot
    ok = [g for g in s.legs
          if g.status == LegStatus.SCHEDULED and g.std_utc > s.as_of_utc and g.origin != g.destination]
    in_win = [g for g in ok if req.window_start_utc <= g.std_utc < req.window_end_utc]
    out: dict[frozenset, str] = {}
    if req.unit_type.value == "LEG":
        for g in in_win:
            if req.station in (g.origin, g.destination):
                out[frozenset([g.leg_id])] = f"L:{g.leg_id}"
        return out
    back: dict[tuple, list] = {}
    for g in ok:
        if g.destination == req.station:
            back.setdefault((g.origin, g.ops_date), []).append(g)
    for lst in back.values():
        lst.sort(key=lambda g: (g.std_utc, g.leg_id))
    taken: set[str] = set()
    for o in sorted((g for g in in_win if g.origin == req.station), key=lambda g: (g.std_utc, g.leg_id)):
        for b in back.get((o.destination, o.ops_date), []):
            if b.leg_id not in taken and (b.std_utc - o.sta_utc).total_seconds() >= PAIR_GAP_S:
                taken.add(b.leg_id)
                out[frozenset([o.leg_id, b.leg_id])] = f"C:{o.leg_id}+{b.leg_id}"
                break
    return out


def _shape_errors(unit_ids, unit_legs, claimed_objective, eligible_ids, P=None) -> list[str]:
    errs = [] if isinstance(P, CancelParams) else ["cost parameters missing: the objective cannot be recomputed"]
    if not isinstance(unit_ids, (list, tuple)) or not all(isinstance(u, str) and u for u in unit_ids):
        errs.append("unit ids must be a list of non-empty strings")
    if not isinstance(unit_legs, dict):
        return errs + ["unit->legs mapping is not a mapping"]
    if not isinstance(eligible_ids, (set, frozenset, list, tuple)):
        errs.append("eligible unit set is not a collection")
    for u, legs in unit_legs.items():
        if not isinstance(legs, (list, tuple)) or not legs:
            errs.append(f"unit {u!s:.40} has no legs")
        elif not all(isinstance(x, str) and x for x in legs):
            errs.append(f"unit {u!s:.40} has non-string leg ids")
    if isinstance(unit_ids, (list, tuple)):
        absent = [u for u in unit_ids if isinstance(u, str) and u not in unit_legs]
        if absent:
            errs.append("units without a leg mapping: " + ",".join(absent[:5]))
    ok = (isinstance(claimed_objective, numbers.Real) and not isinstance(claimed_objective, bool)
          and math.isfinite(claimed_objective))
    if not ok:
        errs.append("claimed objective is not a finite number")
    return errs


def verify_allocation(req: CutAllocationRequest, unit_ids: list[str], unit_legs: dict[str, list[str]],
                      claimed_objective: float, P: CancelParams, lf_fill: float | None,
                      eligible_ids: set[str]) -> VerificationReport:
    s = req.snapshot
    by_id = {g.leg_id: g for g in s.legs}
    checks: list[VerificationCheck] = []

    def ck(cid: str, ok: bool, detail: str = ""):
        checks.append(VerificationCheck(check_id=cid, passed=bool(ok), detail=detail))

    # Input shape is checked before anything indexes into it: malformed, empty or contradictory input is a structured
    # verification failure, never an exception and never an accepted plan.
    shape_err = _shape_errors(unit_ids, unit_legs, claimed_objective, eligible_ids, P)
    if shape_err:
        ck("input_well_formed", False, "; ".join(shape_err[:5]))
        return VerificationReport(passed=False, checks=checks, feasibility_scope=FeasibilityScope.INFEASIBLE_SUPPORTED,
                                  unknown_constraints=[k for k in UNKNOWN_FOR_DECISIONS
                                                       if k not in NOT_APPLICABLE_TO_CANCELLATION],
                                  recomputed_objective=None)
    unit_legs = {u: list(v) for u, v in unit_legs.items()}
    eligible_ids = set(eligible_ids)
    ck("input_well_formed", True)

    # ST-02: the solver's unit -> leg mapping and unit ids are not trusted; each unit must be reproducible from raw
    # legs (cardinality, direction, ops day, window, pairing gap / station touch) under its own expected id.
    derived = independent_units(req)
    kind = "cycle" if req.unit_type.value == "CYCLE" else "leg"
    bad_struct = [u for u in unit_ids if derived.get(frozenset(unit_legs.get(u, []))) != u]
    ck(f"{kind}_structure_rederived", not bad_struct,
       ("not reproducible from the snapshot under the stated rule: " + ",".join(bad_struct[:5])) if bad_struct
       else f"{len(unit_ids)} unit(s) re-derived from raw legs")
    if req.eligible_unit_ids is not None:
        extra = sorted(set(unit_ids) - set(req.eligible_unit_ids))
        ck("request_eligibility_respected", not extra, ",".join(extra[:5]))
    if kind == "cycle" and not bad_struct and unit_ids:
        conf = sum(1 for u in unit_ids
                   if len({by_id[x].tail_id for x in unit_legs[u]}) == 1 and by_id[unit_legs[u][0]].tail_id is not None)
        ck("cycle_aircraft_basis", True, f"schedule-paired; same aircraft confirmed in snapshot for {conf}/{len(unit_ids)}; "
           "otherwise aircraft continuity is unknown, not assumed")

    ck("cut_target_met", len(unit_ids) == req.cut_target, f"{len(unit_ids)} units vs target {req.cut_target}")
    ck("no_duplicate_units", len(set(unit_ids)) == len(unit_ids))
    missing = [u for u in unit_ids if u not in unit_legs]
    ck("units_known", not missing, ",".join(missing[:5]))
    ck("mandatory_included", set(req.mandatory_unit_ids) <= set(unit_ids),
       ",".join(sorted(set(req.mandatory_unit_ids) - set(unit_ids))[:5]))
    ck("excluded_respected", not (set(req.excluded_unit_ids) & set(unit_ids)),
       ",".join(sorted(set(req.excluded_unit_ids) & set(unit_ids))[:5]))
    ck("within_eligible_set", set(unit_ids) <= eligible_ids, ",".join(sorted(set(unit_ids) - eligible_ids)[:5]))
    legs = [lid for u in unit_ids if u in unit_legs for lid in unit_legs[u]]
    ck("no_duplicate_legs", len(set(legs)) == len(legs))
    bad = [lid for lid in legs if lid not in by_id or by_id[lid].status != LegStatus.SCHEDULED
           or by_id[lid].std_utc <= s.as_of_utc]
    ck("legs_cancellable_at_as_of", not bad, "not SCHEDULED or STD <= as_of: " + ",".join(bad[:5]))
    stn = [lid for lid in legs if lid in by_id and req.station not in (by_id[lid].origin, by_id[lid].destination)]
    ck("legs_touch_station", not stn, ",".join(stn[:5]))
    first_legs = [unit_legs[u][0] for u in unit_ids if u in unit_legs]
    win = [lid for lid in first_legs if lid in by_id and not (req.window_start_utc <= by_id[lid].std_utc < req.window_end_utc)]
    ck("first_leg_in_window", not win, ",".join(win[:5]))
    recomputed = None
    if not bad and not missing:
        routes: dict = {}
        for g in s.legs:
            k = (g.origin, g.destination, g.ops_date.isoformat())
            f, n0, it = routes.get(k, (0, 0, False))
            routes[k] = (f + 1, n0 + (g.status == LegStatus.CANCELLED), it or g.is_international)
        ri = {k: RouteInfo(*v) for k, v in routes.items()}
        info = {}
        for lid in legs:
            g = by_id[lid]
            v = _lf(g)
            info[lid] = {"route": (g.origin, g.destination, g.ops_date.isoformat()),
                         "lf": v if v is not None else (lf_fill if lf_fill is not None else 0.0),
                         "minutes_to_std": (g.std_utc - s.as_of_utc).total_seconds() / 60.0}
        try:
            recomputed = recompute_cancel_objective(legs, info, ri, P)["total"]
            ok = abs(recomputed - claimed_objective) <= REL_TOL * max(1.0, abs(claimed_objective))
            ck("objective_recomputed", ok, f"claimed {claimed_objective:.4f} recomputed {recomputed:.4f}")
        except (ValueError, KeyError, TypeError, AttributeError, ZeroDivisionError) as e:
            ck("objective_recomputed", False, f"{type(e).__name__}: {e}")
    else:
        ck("objective_recomputed", False, "skipped: invalid legs")
    passed = all(c.passed for c in checks)
    return VerificationReport(passed=passed, checks=checks,
                              feasibility_scope=(FeasibilityScope.SUPPORTED_CONSTRAINTS_ONLY if passed
                                                 else FeasibilityScope.INFEASIBLE_SUPPORTED),
                              unknown_constraints=[k for k in UNKNOWN_FOR_DECISIONS if k not in NOT_APPLICABLE_TO_CANCELLATION], recomputed_objective=recomputed)
