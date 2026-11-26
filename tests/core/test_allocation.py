"""Mode 3 cut-target allocation: exactness vs exhaustive enumeration, restrictions, infeasibility, verification."""
from __future__ import annotations

from datetime import timedelta
from itertools import combinations

import pytest

from aeronexus_core.allocation.service import allocate_cuts
from aeronexus_core.allocation.solver import plan_key
from aeronexus_core.allocation.units import build_units
from aeronexus_core.contracts.types import (
    AllocationUnitType,
    ConstraintStatus,
    CutAllocationRequest,
    ResponseStatus,
)
from aeronexus_core.costs.cancel import CancelParams, RouteInfo, recompute_cancel_objective, route_cost
from aeronexus_core.costs.registry import CostRegistry, interpretation
from aeronexus_core.verification.allocation import verify_allocation
from tests.core.fixtures import T0, TEST_COST_ROWS, hub_day

REG = CostRegistry.from_rows(TEST_COST_ROWS)


def req(K, **kw):
    s = kw.pop("snapshot", None) or hub_day()
    return CutAllocationRequest(request_id="t", snapshot=s, station="AAA", window_start_utc=T0,
                                window_end_utc=T0 + timedelta(hours=12), cut_target=K, **kw)


def params():
    return CancelParams.from_interpretation(interpretation(REG, "o1_cancel_family_v1"))


def exhaustive(r, k=3):
    """Independent reference: every K-subset of the allowed units, objective by flat leg recompute."""
    s, P = r.snapshot, params()
    us = build_units(s, r.station, r.window_start_utc, r.window_end_utc, r.unit_type)
    allowed = [u for u in us.units if u.unit_id not in set(r.excluded_unit_ids)]
    out = []
    for comb in combinations(allowed, r.cut_target):
        ids = {u.unit_id for u in comb}
        if not set(r.mandatory_unit_ids) <= ids:
            continue
        legs = [lid for u in comb for lid in u.leg_ids]
        info = {lid: {"route": us.legs[lid].route, "lf": us.legs[lid].lf, "minutes_to_std": us.legs[lid].minutes_to_std} for lid in legs}
        out.append((round(recompute_cancel_objective(legs, info, us.routes, P)["total"], 6), tuple(sorted(ids))))
    rank = {u: i for i, u in enumerate(sorted(u.unit_id for u in allowed))}
    return sorted(out, key=lambda x: (x[0], plan_key(x[1], rank)))


def same_plans(got, ref, k=3, res=1e-4):
    """k best PLANS: objective values equal the exhaustive k best; every plan distinct, feasible, cost exact; plan
    IDENTITY equals the reference wherever the reference objective is separated from its neighbours by more than the
    quantisation resolution (near-ties within n*1e-6 may be ordered by per-term micro-unit rounding -- documented;
    exact identity incl. tie-break is tested at solver level on exact integer costs)."""
    allc = {u: c for c, u in ref}
    assert [round(c, 4) for c, _ in got] == [round(c, 4) for c, _ in ref[:k]]
    assert len({u for _, u in got}) == len(got)
    for i, (c, u) in enumerate(got):
        assert u in allc and abs(allc[u] - c) <= 1e-6 * max(1, abs(c))
        near = [x for x in ref if abs(x[0] - ref[i][0]) <= res]
        if len(near) == 1:
            assert u == ref[i][1]


def test_units_exclude_departed_and_cancelled():
    us = build_units(hub_day(), "AAA", T0, T0 + timedelta(hours=12), AllocationUnitType.CYCLE)
    legs = {lid for u in us.units for lid in u.leg_ids}
    assert "X0" not in legs and "Y0" not in legs
    assert len(us.units) == 7  # 4 BBB + 2 CCC + 1 DDD cycles
    assert all(len(u.leg_ids) == 2 for u in us.units)


def test_sunk_cancellation_increment_by_hand():
    P = params()
    # AAA-BBB: 5 scheduled (1 already cancelled); cutting one more costs rc(2)-rc(1)
    assert route_cost(1, 5, 100, P) == pytest.approx(25.0)
    assert route_cost(2, 5, 100, P) == pytest.approx(80.0)
    d = recompute_cancel_objective(["B0o", "B0b"],
                                   {"B0o": {"route": ("AAA", "BBB", "x"), "lf": 100 / 180, "minutes_to_std": 999},
                                    "B0b": {"route": ("BBB", "AAA", "x"), "lf": 120 / 180, "minutes_to_std": 999}},
                                   {("AAA", "BBB", "x"): RouteInfo(5, 1, False), ("BBB", "AAA", "x"): RouteInfo(4, 0, False)}, P)
    assert d["route_base"] == pytest.approx(55.0 + 40.0)
    assert d["load_factor"] == pytest.approx(50 * (100 + 120) / 180)


@pytest.mark.parametrize("K", [0, 1, 2, 3, 4, 5, 7])
def test_allocation_matches_exhaustive(K):
    r = req(K)
    resp = allocate_cuts(r, REG)
    assert resp.status == ResponseStatus.OK
    same_plans([(p.objective.value, tuple(sorted(p.unit_ids))) for p in resp.plans], exhaustive(r))
    for p in resp.plans:
        assert p.objective.recomputed_value == pytest.approx(p.objective.value)
        assert p.objective.units == "solver_units_unverified"
        assert p.ranking_scope == "exact_k_best_restricted_formulation"
    assert resp.validation["greedy_equals_optimum"]
    assert resp.validation["recompute_ok"] is True


def test_mandatory_and_excluded_respected():
    us = build_units(hub_day(), "AAA", T0, T0 + timedelta(hours=12), AllocationUnitType.CYCLE)
    ids = sorted(u.unit_id for u in us.units)
    m, x = ids[0], ids[1]
    r = req(3, mandatory_unit_ids=[m], excluded_unit_ids=[x])
    resp = allocate_cuts(r, REG)
    assert resp.status == ResponseStatus.OK
    for p in resp.plans:
        assert m in p.unit_ids and x not in p.unit_ids
    same_plans([(p.objective.value, tuple(sorted(p.unit_ids))) for p in resp.plans], exhaustive(r))


def test_infeasible_and_invalid_requests():
    us = build_units(hub_day(), "AAA", T0, T0 + timedelta(hours=12), AllocationUnitType.CYCLE)
    a = us.units[0].unit_id
    assert allocate_cuts(req(8), REG).status == ResponseStatus.INFEASIBLE  # only 7 cycles
    r = allocate_cuts(req(2, mandatory_unit_ids=[a], excluded_unit_ids=[a]), REG)
    assert r.status == ResponseStatus.INVALID_REQUEST and r.error.code.value == "CONTRADICTORY_RESTRICTIONS"
    assert allocate_cuts(req(2, mandatory_unit_ids=["nope"]), REG).status == ResponseStatus.INVALID_REQUEST
    ids = [u.unit_id for u in us.units[:3]]
    r = allocate_cuts(req(2, mandatory_unit_ids=ids), REG)
    assert r.status == ResponseStatus.INFEASIBLE
    bad = CutAllocationRequest(request_id="t", snapshot=hub_day(), station="AAA", window_start_utc=T0 + timedelta(hours=2),
                               window_end_utc=T0, cut_target=1)
    assert allocate_cuts(bad, REG).status == ResponseStatus.INVALID_REQUEST


def test_leg_mode_matches_exhaustive_and_flags_rotation():
    r = req(3, unit_type=AllocationUnitType.LEG)
    resp = allocate_cuts(r, REG)
    assert resp.status == ResponseStatus.OK
    same_plans([(p.objective.value, tuple(sorted(p.unit_ids))) for p in resp.plans], exhaustive(r))
    rot = [c for c in resp.constraints if c.constraint_id == "aircraft_rotation_continuity"][0]
    assert rot.status == ConstraintStatus.UNKNOWN


def test_unknown_constraints_never_satisfied():
    resp = allocate_cuts(req(2), REG)
    for cid in ("crew_legality", "pax_connections", "maintenance"):
        c = [x for x in resp.constraints if x.constraint_id == cid][0]
        assert c.status == ConstraintStatus.UNKNOWN
    for cid in ("airport_slots", "curfews", "min_turn_confirmed"):  # cancellation creates no movement
        assert [x for x in resp.constraints if x.constraint_id == cid][0].status == ConstraintStatus.NOT_APPLICABLE
    assert not any(c.status == ConstraintStatus.SATISFIED and c.basis.value == "NONE" for c in resp.constraints)


def test_verification_rejects_tampered_objective_and_ineligible_units():
    r = req(2)
    resp = allocate_cuts(r, REG)
    p = resp.plans[0]
    us = build_units(r.snapshot, "AAA", r.window_start_utc, r.window_end_utc, r.unit_type)
    ul = {u.unit_id: u.leg_ids for u in us.units}
    ok = verify_allocation(r, p.unit_ids, ul, p.objective.value, params(), us.lf_fill_value, set(ul))
    assert ok.passed
    bad = verify_allocation(r, p.unit_ids, ul, p.objective.value * 0.9, params(), us.lf_fill_value, set(ul))
    assert not bad.passed
    ul2 = dict(ul, FAKE=["Y0", "B0b"])  # departed leg
    bad2 = verify_allocation(r, [p.unit_ids[0], "FAKE"], ul2, 0.0, params(), us.lf_fill_value, set(ul2))
    assert not bad2.passed and not [c for c in bad2.checks if c.check_id == "legs_cancellable_at_as_of"][0].passed


def test_freq_comparator_never_beats_optimum():
    for K in range(1, 7):
        resp = allocate_cuts(req(K), REG)
        c = resp.comparator
        assert c["objective"] is None or c["objective"] >= resp.plans[0].objective.value - 1e-9


def test_no_units_abstains():
    r = CutAllocationRequest(request_id="t", snapshot=hub_day(), station="AAA", window_start_utc=T0 + timedelta(hours=20),
                             window_end_utc=T0 + timedelta(hours=22), cut_target=1)
    resp = allocate_cuts(r, REG)
    assert resp.status == ResponseStatus.ABSTAIN and resp.abstention.reason_code == "EMPTY_CANDIDATES"
    assert allocate_cuts(r.model_copy(update={"cut_target": 0}), REG).status == ResponseStatus.OK


def test_service_modes_and_determinism():
    """plans: distinct unit sets; values: distinct objective values; allocations: distinct cut vectors. Repeatable."""
    r = req(3)
    a = allocate_cuts(r, REG)
    assert a.validation["alternatives_mode"] == "plans"
    assert len({tuple(p.unit_ids) for p in a.plans}) == len(a.plans) == 3
    assert [p.unit_ids for p in allocate_cuts(r, REG).plans] == [p.unit_ids for p in a.plans]
    v = allocate_cuts(r.model_copy(update={"alternatives_mode": "values"}), REG)
    vals = [round(p.objective.value, 6) for p in v.plans]
    assert vals == sorted(set(vals)) and v.validation["alternatives_mode"] == "values"
    al = allocate_cuts(r.model_copy(update={"alternatives_mode": "allocations"}), REG)
    vecs = [tuple(sorted(p.cuts_by_group.items())) for p in al.plans]
    assert len(set(vecs)) == len(vecs)
    assert a.plans[0].objective.value == v.plans[0].objective.value == al.plans[0].objective.value
    ref = exhaustive(r)
    assert int(a.validation["optimal_class_size"]) == sum(1 for c, _ in ref if c == ref[0][0])


def test_latest_departure_tie_break_only_reorders_ties():
    r = req(2)
    a = allocate_cuts(r, REG)
    b = allocate_cuts(r.model_copy(update={"tie_break": "latest_departure_first"}), REG)
    assert [round(p.objective.value, 6) for p in a.plans] == [round(p.objective.value, 6) for p in b.plans]
    assert b.validation["recompute_ok"]


def test_missing_load_factor_is_flagged_and_verified():
    """Realistic missing data: bookings absent on some legs -> snapshot-median fill, flagged; plans still verify."""
    s = hub_day()
    legs = [g.model_copy(update={"pax_booked": None}) if g.leg_id.startswith("B") else g for g in s.legs]
    r = req(3, snapshot=s.model_copy(update={"legs": legs}))
    resp = allocate_cuts(r, REG)
    assert resp.status == ResponseStatus.OK and resp.validation["recompute_ok"]
    assert any("load" in n.lower() for n in resp.assumptions)
    same_plans([(p.objective.value, tuple(sorted(p.unit_ids))) for p in resp.plans], exhaustive(r))
