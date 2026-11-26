"""ST-02 regression: the allocation verifier re-derives unit structure from raw legs instead of trusting the mapping.

Hand-written fixtures only (tests.core.fixtures); never evidence.
"""
from __future__ import annotations

from datetime import date

import pytest

from aeronexus_core.allocation.units import build_units
from aeronexus_core.contracts.types import AllocationUnitType
from aeronexus_core.verification.allocation import independent_units, verify_allocation
from tests.core.fixtures import hub_day, leg, snapshot
from tests.core.test_allocation import params, req


def check(rep, cid):
    return [c for c in rep.checks if c.check_id == cid][0]


def run(r, ids, ul):
    return verify_allocation(r, ids, ul, 0.0, params(), None, set(ul))


@pytest.mark.parametrize("unit_type", [AllocationUnitType.CYCLE, AllocationUnitType.LEG])
def test_every_built_unit_is_independently_reproducible(unit_type):
    r = req(1, unit_type=unit_type)
    us = build_units(r.snapshot, "AAA", r.window_start_utc, r.window_end_utc, unit_type)
    derived = independent_units(r)
    assert us.units and {frozenset(u.leg_ids): u.unit_id for u in us.units} == derived


def test_same_direction_pair_rejected():  # the evidence/handcrafted.py ST-02 reproduction
    r = req(1)
    rep = run(r, ["fake"], {"fake": ["B0o", "B1o"]})
    assert not rep.passed and not check(rep, "cycle_structure_rederived").passed


def test_real_legs_under_wrong_unit_id_rejected():
    r = req(1)
    rep = run(r, ["C:B1o+B1b"], {"C:B1o+B1b": ["B0o", "B0b"]})
    assert not check(rep, "cycle_structure_rederived").passed


def test_three_leg_and_one_leg_cycle_rejected():
    r = req(1)
    for legs in (["B0o", "B0b", "B1b"], ["B0o"]):
        rep = run(r, ["u"], {"u": legs})
        assert not check(rep, "cycle_structure_rederived").passed


def test_pairing_gap_below_20_minutes_rejected():
    s = snapshot([leg("O", "AAA", "BBB", 60), leg("Q", "BBB", "AAA", 130), leg("R", "BBB", "AAA", 200)])
    r = req(1, snapshot=s)
    assert independent_units(r) == {frozenset(["O", "R"]): "C:O+R"}  # 130 < STA 120 + 20
    assert not check(run(r, ["C:O+Q"], {"C:O+Q": ["O", "Q"]}), "cycle_structure_rederived").passed
    assert check(run(r, ["C:O+R"], {"C:O+R": ["O", "R"]}), "cycle_structure_rederived").passed


def test_return_on_other_ops_day_rejected():
    s = snapshot([leg("O", "AAA", "BBB", 60), leg("N", "BBB", "AAA", 200, ops=date(2030, 1, 16))])
    r = req(1, snapshot=s)
    assert independent_units(r) == {}
    assert not check(run(r, ["C:O+N"], {"C:O+N": ["O", "N"]}), "cycle_structure_rederived").passed


def test_leg_units_must_be_single_station_legs():
    s = snapshot(hub_day().legs + [leg("Z", "BBB", "CCC", 100)], as_of_min=15)
    r = req(1, snapshot=s, unit_type=AllocationUnitType.LEG)
    assert not check(run(r, ["L:Z"], {"L:Z": ["Z"]}), "leg_structure_rederived").passed
    assert not check(run(r, ["L:B0o"], {"L:B0o": ["B0o", "B0b"]}), "leg_structure_rederived").passed
    assert check(run(r, ["L:B0o"], {"L:B0o": ["B0o"]}), "leg_structure_rederived").passed


def test_shared_leg_across_units_rejected():
    r = req(2)
    rep = run(r, ["C:B0o+B0b", "C:B1o+B0b"], {"C:B0o+B0b": ["B0o", "B0b"], "C:B1o+B0b": ["B1o", "B0b"]})
    assert not check(rep, "cycle_structure_rederived").passed and not check(rep, "no_duplicate_legs").passed


def test_request_eligibility_rechecked_and_aircraft_basis_reported():
    r = req(1, eligible_unit_ids=["C:B1o+B1b"])
    rep = run(r, ["C:B0o+B0b"], {"C:B0o+B0b": ["B0o", "B0b"]})
    assert not check(rep, "request_eligibility_respected").passed
    r2 = req(1)
    basis = check(run(r2, ["C:C1o+C1b"], {"C:C1o+C1b": ["C1o", "C1b"]}), "cycle_aircraft_basis")
    assert basis.passed and "0/1" in basis.detail and "unknown" in basis.detail  # tails U1 vs U9: not same aircraft
