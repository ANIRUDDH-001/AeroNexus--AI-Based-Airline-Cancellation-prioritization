"""Mode 3 — controller-directed cut-target allocation: snapshot -> units -> exact k-best -> independent verification.

The controller supplies the cut target K (how many units to cancel at a station in a window); the core decides
WHICH units minimise the stated cost interpretation. The output is ranked, explained and independently verified,
in solver_units_unverified (never INR / savings), with every constraint the data cannot evaluate marked UNKNOWN.
"""
from __future__ import annotations

from aeronexus_core.allocation.solver import solve
from aeronexus_core.allocation.units import build_groups, build_units
from aeronexus_core.capability.registry import capabilities, unknown_constraints
from aeronexus_core.contracts.types import (
    Abstention,
    AllocationPlan,
    AllocationUnitType,
    ConstraintBasis,
    ConstraintEvaluation,
    ConstraintStatus,
    CoreError,
    CostComponent,
    CutAllocationRequest,
    CutAllocationResponse,
    ErrorCode,
    MarginalCost,
    Objective,
    ResponseStatus,
    SemanticStatus,
)
from aeronexus_core.costs.cancel import CancelParams, recompute_cancel_objective
from aeronexus_core.costs.registry import CostRegistry, interpretation
from aeronexus_core.provenance import audited
from aeronexus_core.verification.allocation import verify_allocation

_STATUS = {"INFEASIBLE_TARGET": (ResponseStatus.INFEASIBLE, ErrorCode.INFEASIBLE_TARGET),
           "CONTRADICTORY_RESTRICTIONS": (ResponseStatus.INFEASIBLE, ErrorCode.CONTRADICTORY_RESTRICTIONS),
           "INVALID_INPUT": (ResponseStatus.INVALID_REQUEST, ErrorCode.INVALID_INPUT)}

ASSUMPTIONS = [
    "Objective is in solver_units_unverified: the 55 registry parameters have unverified unit/currency/conditionality (A-005).",
    "Cost interpretation o1_cancel_family_v1: route base cost with frequent-route reduction + fully-booked term x load factor; "
    "already-cancelled legs are sunk (objective = increment).",
    "Frequent-route alternatives counted over the same ops day (IST); rebooking-window end-time parameter not modelled.",
    "Crew, passenger connections, maintenance, slots, curfews and confirmed minimum turns are UNKNOWN (no data).",
    "Load factor = pax_booked / seats; booking-snapshot timing undocumented.",
]


def _err(status, code, msg, box) -> CutAllocationResponse:
    return CutAllocationResponse(status=status, error=CoreError(code=code, message=msg), capabilities=capabilities())


def allocate_cuts(req: CutAllocationRequest, registry: CostRegistry) -> CutAllocationResponse:
    with audited("allocate_cuts", req, {"snapshot_id": req.snapshot.snapshot_id, "data_version": req.snapshot.data_version,
                                        "cost_interpretation_id": req.cost_interpretation_id,
                                        "cost_registry_hash": registry.digest}) as box:
        resp = _allocate(req, registry, box)
        box["outputs"] = [p.unit_ids for p in resp.plans]
    resp.audit = box["audit"]
    return resp


def _allocate(req: CutAllocationRequest, registry: CostRegistry, box) -> CutAllocationResponse:
    if req.window_end_utc <= req.window_start_utc:
        return _err(ResponseStatus.INVALID_REQUEST, ErrorCode.INVALID_INPUT, "window_end must be after window_start", box)
    if req.cost_interpretation_id != "o1_cancel_family_v1":
        return _err(ResponseStatus.INVALID_REQUEST, ErrorCode.UNSUPPORTED_ACTION,
                    f"cut allocation supports cost interpretation o1_cancel_family_v1 only (got {req.cost_interpretation_id})", box)
    it = interpretation(registry, req.cost_interpretation_id)
    P = CancelParams.from_interpretation(it)
    us = build_units(req.snapshot, req.station, req.window_start_utc, req.window_end_utc, req.unit_type)
    all_ids = {u.unit_id for u in us.units}
    named = set(req.mandatory_unit_ids) | set(req.excluded_unit_ids) | set(req.eligible_unit_ids or [])
    unknown = sorted(named - all_ids)
    if unknown:
        return _err(ResponseStatus.INVALID_REQUEST, ErrorCode.UNKNOWN_ENTITY,
                    f"unit ids not eligible/known in this snapshot+window: {unknown[:10]}", box)
    mand, excl = set(req.mandatory_unit_ids), set(req.excluded_unit_ids)
    if mand & excl:
        return _err(ResponseStatus.INVALID_REQUEST, ErrorCode.CONTRADICTORY_RESTRICTIONS,
                    f"units both mandatory and excluded: {sorted(mand & excl)[:10]}", box)
    allowed = (set(req.eligible_unit_ids) if req.eligible_unit_ids is not None else all_ids) - excl
    if not mand <= allowed:
        return _err(ResponseStatus.INVALID_REQUEST, ErrorCode.CONTRADICTORY_RESTRICTIONS,
                    "mandatory units outside the eligible set", box)
    if not allowed and req.cut_target > 0:  # CONTRACT §6: no units -> ABSTAIN (EMPTY_CANDIDATES)
        r = _err(ResponseStatus.ABSTAIN, ErrorCode.EMPTY_CANDIDATES, "no eligible units in the window", box)
        r.abstention = Abstention(reason_code="EMPTY_CANDIDATES", message="no cancellable units at the station in the window",
                                  details={"n_units_built": len(all_ids), "notes": us.notes})
        return r
    groups, _ucost = build_groups(us, P, mand, allowed)
    rank = _tie_rank(groups, us, req.tie_break)
    sr = solve(groups, req.cut_target, req.n_alternatives, mode=req.alternatives_mode, rank=rank)
    if sr.status != "OK":
        st, code = _STATUS[sr.status]
        r = _err(st, code, sr.message, box)
        r.units = [u for u in us.units if u.unit_id in allowed]
        return r
    unit_by = {u.unit_id: u for u in us.units}
    unit_legs = {u.unit_id: u.leg_ids for u in us.units}
    route_info = us.routes

    def objective_of(unit_ids) -> tuple[float, dict]:
        legs = [lid for u in unit_ids for lid in unit_legs[u]]
        info = {lid: {"route": us.legs[lid].route, "lf": us.legs[lid].lf, "minutes_to_std": us.legs[lid].minutes_to_std}
                for lid in legs}
        d = recompute_cancel_objective(legs, info, route_info, P)
        return d["total"], d

    plans, checks_out = [], []
    failed = False
    prev_cost, tie_rank = None, None
    for rank, p in enumerate(sr.plans, 1):
        ids = list(p.units)
        rep = verify_allocation(req, ids, unit_legs, p.cost, P, us.lf_fill_value, allowed)
        checks_out.append({"rank": rank, "passed": rep.passed, "checks": [c.model_dump() for c in rep.checks]})
        if not rep.passed:
            failed = failed or rank == 1
            continue
        _, d = objective_of(ids)
        tie = None
        if prev_cost is not None and p.qcost == prev_cost:  # exact (quantised) objective equality
            tie = tie_rank
        else:
            tie_rank = rank
        prev_cost = p.qcost
        comps = [CostComponent(term_id=it.term_ids["cancel_dom"] + "/" + it.term_ids["cancel_int"] + "+" + it.term_ids["freq_red_pct"]
                               + "/" + it.term_ids["freq_max_pct"], label="route base cost with frequent-route reduction",
                               value=d["route_base"], semantic_status=SemanticStatus.CONFIGURED_INTERPRETATION,
                               detail={"legs_by_route": d["legs_by_route"]}),
                 CostComponent(term_id=it.term_ids["full_booked"], label="fully-booked cancellation x load factor",
                               value=d["load_factor"], semantic_status=SemanticStatus.CONFIGURED_INTERPRETATION),
                 CostComponent(term_id=it.term_ids["ccn_cost"], label="cancel close to now (disabled by default)",
                               value=d["cancel_close_to_now"], semantic_status=SemanticStatus.CONFIGURED_INTERPRETATION,
                               detail={"enabled": P.ccn_on})]
        plans.append(AllocationPlan(
            rank=rank, unit_ids=ids, leg_ids=[lid for u in ids for lid in unit_legs[u]],
            objective=Objective(value=p.cost, interpretation_id=it.interpretation_id, components=comps,
                                recomputed_value=rep.recomputed_objective,
                                explanation=_explain(p.cuts_by_group, d)),
            cuts_by_group=p.cuts_by_group, ranking_scope="exact_k_best_restricted_formulation", tie_with_rank=tie))
    if failed or not plans:
        return CutAllocationResponse(status=ResponseStatus.FAILED_VERIFICATION, units=list(unit_by.values()),
                                     validation={"verification": checks_out}, capabilities=capabilities(),
                                     error=CoreError(code=ErrorCode.INTERNAL, message="optimal plan failed independent verification"))
    best_counts = plans[0].cuts_by_group
    marg = []
    for g in groups:
        t = sr.best_table[g.name]
        m = best_counts.get(g.name, 0)
        nxt = (t[m + 1] - t[m]) if m + 1 < len(t) else None
        lst = (t[m] - t[m - 1]) if m >= 1 and t[m - 1] != float("inf") else None
        marg.append(MarginalCost(group=g.name, cut_count=m, next_marginal_cost=nxt, last_marginal_cost=lst))
    comp = _freq_comparator(groups, req.cut_target, mand, unit_by, us, objective_of)
    comp["optimum"] = plans[0].objective.value
    if comp.get("objective") is not None:
        comp["optimum_minus_heuristic"] = plans[0].objective.value - comp["objective"]
    constraints = _structural_constraints(req, plans[0], unit_by) + unknown_constraints(cancellation_only=True)
    box["notes"].extend(us.notes)
    validation = {"solver": "exact k-best DP over (group, count), integer micro-unit costs, additive strict order "
                            "(objective, tie-break bitmask); per-group best-first enumeration",
                  "alternatives_mode": sr.mode,
                  "alternatives": _MODE_TEXT[sr.mode],
                  "tie_break": req.tie_break,
                  "optimal_class_size": str(sr.optimal_class_size),
                  "optimum_is_unique": sr.optimal_class_size == 1,
                  "n_plans_tied_with_rank1_returned": sum(1 for p in plans if p.tie_with_rank == 1) + 1,
                  "alternatives_exact": sr.alternatives_exact,
                  "recompute_ok": all(p.objective.recomputed_value is not None and abs(p.objective.recomputed_value - p.objective.value)
                                      <= 1e-6 * max(1.0, abs(p.objective.value)) for p in plans) and len(plans) == len(sr.plans),
                  "greedy_cross_check": sr.greedy, "greedy_equals_optimum": (sr.greedy is not None and abs(sr.greedy - sr.optimum) <= 1e-6 * max(1, abs(sr.optimum))),
                  "all_groups_convex": all(sr.convex_groups.values()), "nonconvex_groups": [k for k, v in sr.convex_groups.items() if not v],
                  "n_plans_found": len(plans), "n_plans_requested": req.n_alternatives, "verification": checks_out,
                  "n_units": len(us.units), "n_allowed": len(allowed), "n_groups": len(groups),
                  "quantisation": {"scale_per_solver_unit": 10 ** 6, "max_abs_term": sr.max_abs_term,
                                   "plan_error_bound": sr.plan_error_bound,
                                   "optimality_gap_bound": sr.optimality_gap_bound,
                                   "near_tie_ranks": sr.near_tie_ranks,
                                   "meaning": "search is exact on integer micro-unit costs; the returned optimum is within "
                                              "optimality_gap_bound (solver units) of the float optimum of the same "
                                              "formulation; near_tie_ranks lists ranks whose order vs the previous rank is "
                                              "not certified at float precision"}}
    return CutAllocationResponse(
        status=ResponseStatus.OK, plans=plans, units=[u for u in us.units if u.unit_id in allowed], marginal_costs=marg,
        comparator=comp, constraints=constraints, capabilities=capabilities(), assumptions=ASSUMPTIONS + us.notes,
        optimality_scope=("Exact optimum and exact k-best of the stated restricted formulation (cut target fixed by the controller, "
                          "units and pairing as built, cost interpretation o1_cancel_family_v1), exact on integer micro-unit "
                          "costs and within validation.quantisation.optimality_gap_bound of the float optimum. Exactness is "
                          "relative to this formulation and its solver_units_unverified costs only: not optimal in real "
                          "currency, not a network-optimal recovery (no delay propagation, crews, connections or maintenance); "
                          "constraints marked UNKNOWN were not evaluated."),
        validation=validation)


_MODE_TEXT = {
    "plans": "exact k best DISTINCT PLANS (unit sets) of the formulation; equal-objective plans ordered by the stated "
             "deterministic tie-break; tie_with_rank marks plans whose objective equals an earlier rank",
    "values": "exact k best DISTINCT OBJECTIVE VALUES, one witness plan each (minimal under the tie-break)",
    "allocations": "exact k best DISTINCT CUT-COUNT VECTORS (cuts per outstation/route group), best plan for each",
}


def _tie_rank(groups, us, tie_break: str) -> dict[str, int]:
    """Unique rank per unit; among equal-objective plans the one avoiding the HIGHEST-ranked unit wins."""
    ids = [u for g in groups for u in g.unit_ids]
    if tie_break == "latest_departure_first":
        first = {u.unit_id: us.legs[u.leg_ids[0]].minutes_to_std for u in us.units}
        order = sorted(ids, key=lambda u: (-first[u], u))  # earliest departure gets the highest rank (most avoided)
    else:
        order = sorted(ids)
    return {u: i for i, u in enumerate(order)}


def _explain(cuts: dict[str, int], d: dict) -> str:
    parts = ", ".join(f"{g}: {m}" for g, m in sorted(cuts.items()))
    return (f"Cuts by group [{parts}]. Route-base term {d['route_base']:.0f}, load-factor term {d['load_factor']:.0f} "
            f"(solver units, unverified). Lower-frequency routes are cheaper to cut only when the frequent-route reduction "
            f"(alternatives) and load factor favour them.")


def _freq_comparator(groups, K, mand, unit_by, us, objective_of) -> dict:
    """Heuristic baseline: cut from the most frequent routes first (most alternatives), lowest load factor first."""
    def freq(g):
        u0 = unit_by[g.unit_ids[0]]
        return sum(us.routes[us.legs[lid].route].f for lid in u0.leg_ids)

    chosen = list(sorted(mand))
    order = []
    for g in sorted(groups, key=lambda g: (-freq(g), g.name)):
        order += sorted((u for u in g.unit_ids if u not in mand), key=lambda u: (unit_by[u].load_factor_sum or 0.0, u))
    chosen += order[: max(0, K - len(chosen))]
    if len(chosen) != K:
        return {"name": "FREQ_most_frequent_route_first", "objective": None, "note": "not enough units"}
    val, _ = objective_of(chosen)
    return {"name": "FREQ_most_frequent_route_first", "objective": val, "unit_ids": sorted(chosen)}


def _structural_constraints(req, plan: AllocationPlan, unit_by) -> list[ConstraintEvaluation]:
    S, B = ConstraintStatus, ConstraintBasis
    out = [ConstraintEvaluation(constraint_id="cut_target_met", status=S.SATISFIED, basis=B.STRUCTURAL,
                                detail=f"{len(plan.unit_ids)} units"),
           ConstraintEvaluation(constraint_id="only_cancellable_legs", status=S.SATISFIED, basis=B.STRUCTURAL,
                                detail="all legs SCHEDULED with STD after as_of (independently verified)"),
           ConstraintEvaluation(constraint_id="controller_restrictions", status=S.SATISFIED, basis=B.CONFIGURED_POLICY,
                                detail="mandatory included, excluded respected")]
    if req.unit_type == AllocationUnitType.LEG:
        out.append(ConstraintEvaluation(constraint_id="aircraft_rotation_continuity", status=S.UNKNOWN, basis=B.STRUCTURAL,
                                        detail="single-leg cancellation leaves the aircraft out of position; rotation repair "
                                               "(swap/ferry) is not modelled", leg_ids=plan.leg_ids))
    else:
        not_same = [u for u in plan.unit_ids if "same_tail=true" not in (unit_by[u].pairing or "")]
        out.append(ConstraintEvaluation(
            constraint_id="aircraft_rotation_continuity", status=S.SATISFIED if not not_same else S.UNKNOWN, basis=B.STRUCTURAL,
            detail=("every cancelled cycle is flown by one tail (out and back)" if not not_same else
                    f"{len(not_same)} cancelled cycles pair legs whose tails differ or are unknown; rotation repair needed"),
            leg_ids=[lid for u in not_same for lid in unit_by[u].leg_ids]))
    return out
