"""Recovery search tests on the hand-derived rotation fixture (see core_fixtures for every expected number)."""
from __future__ import annotations

import pytest

from aeronexus_core.contracts.types import (
    Action,
    ActionType,
    ErrorCode,
    RecoveryRequest,
    ResponseStatus,
    TailProvenance,
)
from aeronexus_core.recovery import search
from aeronexus_core.recovery.search import recommend_recovery

from .core_fixtures import EXPECTED_BASELINE_OBJECTIVE, EXPECTED_DELAY_AFTER_BC, ctx_of, registry, rotation


def _run(s=None, reg=None, threshold=0.9, **kw):
    s = s or rotation()
    return recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, **kw), ctx_of(s), reg or registry(), threshold)


def _comp(plan, term):
    return sum(c.value for c in plan.objective.components if c.term_id == term)


def test_top_plan_matches_hand_derived_objective():
    r = _run()
    assert r.status == ResponseStatus.OK and r.abstention is None
    p = r.plans[0]
    assert [(a.action_type, a.leg_ids) for a in p.actions] == [(ActionType.CANCEL_CYCLE, ["B", "C"])]
    assert p.baseline_objective.value == pytest.approx(EXPECTED_BASELINE_OBJECTIVE)
    assert _comp(p, "delay_terms") == pytest.approx(EXPECTED_DELAY_AFTER_BC)
    assert p.objective.value == pytest.approx(sum(c.value for c in p.objective.components))
    assert p.improvement == pytest.approx(p.baseline_objective.value - p.objective.value)
    assert p.improvement > 0


def test_top_three_ranked_distinct_and_verified():
    r = _run()
    assert len(r.plans) == 3  # the original top-3 requirement (max_plans default 3)
    assert [p.rank for p in r.plans] == [1, 2, 3]
    vals = [p.objective.value for p in r.plans]
    assert vals == sorted(vals)
    assert len({tuple(tuple(a.leg_ids) for a in p.actions) for p in r.plans}) == 3
    # runner-up (C,D): B arrives AAA +25 -> E turn 150 -> E -5, F 0; delay cost B 60 + S2 10 = 70 (hand-derived)
    assert r.plans[1].actions[0].leg_ids == ["C", "D"]
    assert _comp(r.plans[1], "delay_terms") == pytest.approx(70.0)
    for p in r.plans:
        assert p.verification.passed and all(c.passed for c in p.verification.checks)
        assert p.verification.recomputed_objective == pytest.approx(p.objective.value, rel=1e-6)
        assert p.authoritative is False  # cost interpretation is experimental, never authoritative
        ids = {c.constraint_id: c for c in p.constraints}
        assert ids["aircraft_continuity"].status.value == "SATISFIED"
        assert ids["crew_legality"].status.value == "UNKNOWN"  # crew-agnostic: never counted as satisfied
        assert ids["max_delay_policy"].basis.value == "CONFIGURED_POLICY"
        assert "inferred_rotation" not in ids


def test_search_stats_and_determinism():
    a, b = _run(seed=5), _run(seed=5)
    assert a.search.timed_out is False and a.search.budget_ms == 5000
    assert a.search.candidates_generated["CANCEL_CYCLE"] == 5  # BC, CD, DE, EF, S1S2
    assert [[x.leg_ids for x in p.actions] for p in a.plans] == [[x.leg_ids for x in p.actions] for p in b.plans]
    assert [p.objective.value for p in a.plans] == [p.objective.value for p in b.plans]


def test_mutation_in_search_costing_is_caught_by_reference_verification(monkeypatch):
    orig = search._Costing.chain_cost
    monkeypatch.setattr(search._Costing, "chain_cost", lambda self, legs, dep: orig(self, legs, dep) * 1.01)
    r = _run()
    assert r.status == ResponseStatus.ABSTAIN and not r.plans
    assert r.abstention.reason_code == "ALL_FAILED_VERIFICATION"
    assert r.search.candidates_rejected["PLAN:FAILED_VERIFICATION"] >= 1


def test_no_improvement_abstains_with_structured_reason():
    r = _run(reg=registry(domestic_cancel_base="100000"))
    assert r.status == ResponseStatus.ABSTAIN and not r.plans
    assert r.abstention is not None and r.abstention.reason_code == "NO_IMPROVEMENT"
    assert r.abstention.details["baseline_objective_search"] == pytest.approx(EXPECTED_BASELINE_OBJECTIVE)


def test_station_scope_without_candidates():
    r = _run(stations=["CCC"])
    assert r.status == ResponseStatus.ABSTAIN and not r.plans and r.abstention.reason_code == "NO_CANDIDATES"


def test_excluded_legs_respected_and_validated():
    r = _run(excluded_leg_ids=["B"])
    assert r.plans and all("B" not in a.leg_ids for p in r.plans for a in p.actions)
    assert r.search.candidates_rejected.get("CANCEL_CYCLE:EXCLUDED_BY_CONTROLLER") == 1
    bad = _run(excluded_leg_ids=["NOPE"])
    assert bad.status == ResponseStatus.INVALID_REQUEST and bad.error.code == ErrorCode.UNKNOWN_ENTITY
    clash = _run(excluded_leg_ids=["B"], mandatory_actions=[Action(action_type=ActionType.CANCEL_CYCLE, leg_ids=["B", "C"])])
    assert clash.error.code == ErrorCode.CONTRADICTORY_RESTRICTIONS


def test_mandatory_actions_always_included():
    mand = Action(action_type=ActionType.CANCEL_CYCLE, leg_ids=["S1", "S2"])
    r = _run(mandatory_actions=[mand])
    assert r.plans
    for p in r.plans:
        assert any(a.leg_ids == ["S1", "S2"] for a in p.actions)
        assert {c.check_id: c.passed for c in p.verification.checks}["mandatory_included"]


def _inferred(conf: float):
    s = rotation()
    legs = [g.model_copy(update={"tail_provenance": TailProvenance.INFERRED, "tail_confidence": conf})
            if g.tail_id == "T" and g.leg_id != "A" else g for g in s.legs]
    return s.model_copy(update={"legs": legs})


def test_inferred_tails_below_threshold_are_never_acted_on():
    r = _run(s=_inferred(0.5), threshold=0.9)
    assert all(a.leg_ids == ["S1", "S2"] for p in r.plans for a in p.actions)
    assert r.search.candidates_rejected["CANCEL_CYCLE:TAIL_INFERENCE_BELOW_THRESHOLD"] == 4


def test_inferred_tails_above_threshold_disclosed_as_unknown_constraint():
    r = _run(s=_inferred(0.95), threshold=0.9, )
    p = r.plans[0]
    ids = {c.constraint_id: c for c in p.constraints}
    assert ids["inferred_rotation"].status.value == "UNKNOWN"
    assert ids["inferred_rotation"].basis.value == "EMPIRICAL"
    assert set(ids["inferred_rotation"].leg_ids) >= {"B", "C"}
    assert "CONDITIONAL" in ids["aircraft_continuity"].detail


def test_invalid_cost_interpretation_is_an_error_not_a_plan():
    r = _run(cost_interpretation_id="does_not_exist")
    assert r.status != ResponseStatus.OK and not r.plans and r.error is not None
