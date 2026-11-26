"""Kernel, forecast and simulation tests on hand-written fixtures (expected values derived in core_fixtures)."""
from __future__ import annotations

import pytest

from aeronexus_core.contracts.types import (
    Action,
    ActionType,
    ErrorCode,
    ForecastRequest,
    Horizon,
    ResponseStatus,
)
from aeronexus_core.forecast.service import forecast
from aeronexus_core.network.simulate import CoreInputError, simulate

from .core_fixtures import EXPECTED_DEP, ctx_of, rotation
from .fixtures import hub_day


def _out(res):
    return {o.leg_id: o for o in res.outcomes}


def test_kernel_matches_hand_derived_propagation():
    res = simulate(ctx_of(rotation()), [], mode="HYBRID_D3C")
    assert "MODEL_UNAVAILABLE: D3c residual missing -> physical rule only" in res.warnings
    o = _out(res)
    for k, v in EXPECTED_DEP.items():
        assert o[k].dep_delay == pytest.approx(v), k
    assert o["A"].dep_delay == pytest.approx(60.0)  # observed overrides any prediction
    assert res.snapshot_id == "rot"


def test_no_double_counting_decomposition_identity():
    o = _out(simulate(ctx_of(rotation()), []))
    for k in ("B", "C", "D", "E", "F"):
        dec = o[k].decomposition
        assert dec.total == pytest.approx(dec.inherited + dec.baseline_offset + dec.residual_correction)
        assert dec.total == pytest.approx(o[k].dep_delay)
    assert o["B"].decomposition.inherited == pytest.approx(30.0)
    assert o["B"].decomposition.incoming_arrival_delay == pytest.approx(60.0)


def test_hold_is_a_floor_not_an_addition():
    ctx = ctx_of(rotation())
    hi = _out(simulate(ctx, [Action(action_type=ActionType.HOLD, leg_ids=["B"], hold_minutes=100)]))
    lo = _out(simulate(ctx, [Action(action_type=ActionType.HOLD, leg_ids=["B"], hold_minutes=10)]))
    assert hi["B"].dep_delay == pytest.approx(100.0)
    assert any(w.startswith("HOLD_FLOOR_BINDING") for w in hi["B"].warnings)
    assert hi["C"].dep_delay == pytest.approx(105.0)  # 100 + 10 inherited - 5, propagated
    assert lo["B"].dep_delay == pytest.approx(25.0)  # non-binding hold changes nothing
    assert lo["C"].dep_delay == pytest.approx(30.0)


def test_cycle_cancellation_relinks_chain_and_absorbs_delay():
    o = _out(simulate(ctx_of(rotation()), [Action(action_type=ActionType.CANCEL_CYCLE, leg_ids=["B", "C"])]))
    assert not o["B"].operated and o["B"].cancelled_by == "ACTION"
    assert o["D"].dep_delay == pytest.approx(-5.0)  # turn 250 after A: no inherited delay
    assert o["E"].dep_delay == pytest.approx(0.0)
    assert o["F"].dep_delay == pytest.approx(5.0)
    assert not any("CONTINUITY_BREAK" in w for x in o.values() for w in x.warnings)


def test_single_leg_cancellation_flags_continuity_break_and_falls_back_to_h0():
    res = simulate(ctx_of(rotation()), [Action(action_type=ActionType.CANCEL_LEG, leg_ids=["B"])])
    o = _out(res)
    assert any(w.startswith("CONTINUITY_BREAK") for w in o["C"].warnings)
    assert o["C"].dep_delay == pytest.approx(0.0)  # H0 base (no history -> 0); nothing invented
    assert res.kpis["continuity_breaks"] == 1


def test_policy_max_delay_warns_never_cancels():
    res = simulate(ctx_of(rotation()), [], policy_max_delay=32.0)
    o = _out(res)
    assert {k for k, x in o.items() if any("POLICY_MAX_DELAY_EXCEEDED" in w for w in x.warnings)} == {"D", "E", "F", "A"}
    assert all(x.operated for k, x in o.items())
    assert res.kpis["cancelled_by_action"] == 0


def test_incremental_equals_full_resimulation():
    s = hub_day()
    ctx = ctx_of(s)
    acts = [Action(action_type=ActionType.CANCEL_CYCLE, leg_ids=["B1o", "B1b"]),
            Action(action_type=ActionType.HOLD, leg_ids=["C1o"], hold_minutes=45)]
    a, b = _out(simulate(ctx, acts, incremental=True)), _out(simulate(ctx, acts, incremental=False))
    assert a.keys() == b.keys()
    for k in a:
        assert a[k].operated == b[k].operated
        if a[k].dep_delay is not None:
            assert a[k].dep_delay == pytest.approx(b[k].dep_delay, abs=1e-9)


def test_simulate_rejects_invalid_actions():
    ctx = ctx_of(rotation())
    with pytest.raises(CoreInputError) as e:
        simulate(ctx, [Action(action_type=ActionType.CANCEL_LEG, leg_ids=["NOPE"])])
    assert e.value.code == ErrorCode.UNKNOWN_ENTITY
    with pytest.raises(CoreInputError):
        simulate(ctx, [Action(action_type=ActionType.CANCEL_LEG, leg_ids=["A"])])  # arrived legs cannot be cancelled
    with pytest.raises(CoreInputError):
        simulate(ctx, [Action(action_type=ActionType.CANCEL_CYCLE, leg_ids=["B"])])
    with pytest.raises(CoreInputError):
        simulate(ctx, [], mode="NOT_A_MODE")


def test_scenarios_reported_and_deterministic_without_noise_tables():
    res = simulate(ctx_of(rotation()), [], n_scenarios=4, seed=3)
    q = res.scenario_stats.total_delay_minutes
    assert res.scenario_stats.n_scenarios == 4
    assert q["p10"] == pytest.approx(q["p90"])  # no calibration table -> no residual noise in this fixture


def test_forecast_horizons_decomposition_and_fallbacks():
    s = rotation()
    r = forecast(ForecastRequest(request_id="f", snapshot=s), ctx_of(s))
    assert r.status == ResponseStatus.OK
    f = {x.leg_id: x for x in r.forecasts}
    assert "A" not in f  # arrived legs are not forecast by default
    assert f["B"].horizon == Horizon.H1 and f["B"].recursion_depth == 0
    assert f["C"].horizon == Horizon.H1R and f["C"].recursion_depth == 1
    assert f["S1"].horizon == Horizon.H0
    # FA-03: day-ahead H0 discloses that same-day disruption state is not an input and what "confidence" means
    assert any(x.startswith("DAY_AHEAD_ONLY") for x in f["S1"].limitations)
    assert any(x.startswith("CONFIDENCE_IS_EVIDENCE_LABEL") for x in f["S1"].limitations)
    assert not any(x.startswith("DAY_AHEAD_ONLY") for x in f["B"].limitations)
    for k, v in EXPECTED_DEP.items():
        assert f[k].expected_dep_delay == pytest.approx(v), k
    d = f["B"].decomposition
    assert d.total == pytest.approx(d.inherited + d.baseline_offset + d.residual_correction)
    assert f["B"].fallback.used and f["B"].fallback.to_model == "phys_rule"
    assert f["B"].dep_interval is None  # no calibration table: no interval is invented
    assert all(x.confidence.value == "LOW" for x in r.forecasts)  # no history -> LOW
    assert all(x.as_of_utc == s.as_of_utc for x in r.forecasts)


def test_forecast_recursion_cap_and_unknown_leg():
    s = rotation()
    ctx = ctx_of(s)
    r = forecast(ForecastRequest(request_id="f", snapshot=s, leg_ids=["E"], max_recursion_depth=1), ctx)
    assert r.forecasts[0].horizon == Horizon.H0 and r.forecasts[0].fallback.used
    bad = forecast(ForecastRequest(request_id="f", snapshot=s, leg_ids=["B", "ZZ"]), ctx)
    assert bad.status == ResponseStatus.INVALID_REQUEST and bad.error.code == ErrorCode.UNKNOWN_ENTITY


def test_forecast_cancelled_leg_abstains():
    s = hub_day()
    r = forecast(ForecastRequest(request_id="f", snapshot=s, leg_ids=["X0", "B0o"]), ctx_of(s))
    assert [a.reason_code for a in r.abstained] == ["LEG_CANCELLED"]
    assert [x.leg_id for x in r.forecasts] == ["B0o"]


def test_tail_gate_invalidates_only_the_flagged_prediction_time_cell():
    import copy

    from aeronexus_core.engine import build_context
    from aeronexus_core.forecast.service import gate_cell

    from .core_fixtures import noisy_models

    M = noisy_models()
    M.cal_phys = copy.deepcopy(M.cal_phys)
    # V1 grid [-inf, 0, 10, 20, 40, 80, 120, 180, inf]: C is depth 1 with prediction 30 -> bin 3 -> key "103"
    M.cal_phys.meta["gate"] = {"inner_edges": [0, 10, 20, 40, 80, 120, 180], "period": "fixture period",
                               "flagged": {"103": {"exceed_q90": 0.21, "n": 999}}}
    assert gate_cell(M.cal_phys, 30.0, 1)["exceed_q90"] == 0.21
    assert gate_cell(M.cal_phys, 30.0, 0) is None and gate_cell(M.cal_phys, 45.0, 1) is None
    s = rotation()
    r = forecast(ForecastRequest(request_id="g", snapshot=s), build_context(s, M, history=None))
    f = {x.leg_id: x for x in r.forecasts}
    assert f["C"].dep_interval is not None and f["C"].dep_interval.valid is False
    assert any(x.startswith("TAIL_GATE") for x in f["C"].limitations)
    assert f["B"].dep_interval is not None and f["B"].dep_interval.valid is True
    assert not any(x.startswith("TAIL_GATE") for x in f["B"].limitations)


def test_severe_delay_probability_carries_measured_cell_validity_and_shift_disclosure():
    import copy

    from aeronexus_core.engine import build_context
    from aeronexus_core.forecast.service import FRESH_DATA_NOTE, SHIFT_NOTE, p_gt60

    from .core_fixtures import noisy_models

    M = noisy_models()
    s = rotation()
    # no reliability evidence on the table -> probability shown but NOT valid
    r = forecast(ForecastRequest(request_id="p", snapshot=s), build_context(s, M, history=None))
    f = {x.leg_id: x for x in r.forecasts}
    assert f["C"].p_dep_delay_gt60 is not None and f["C"].p_gt60_valid is False
    assert SHIFT_NOTE in f["C"].limitations and FRESH_DATA_NOTE in f["C"].limitations
    # serving key depth_bin*10 + pred_bin: C depth 1, pred 30 -> bin 3 -> 13 (invalid); B depth 0, pred 25 -> 3 (valid)
    M.cal_phys = copy.deepcopy(M.cal_phys)
    M.cal_phys.meta["reliability"] = {"p_gt60": {"experiment": "E-fixture", "evaluated_cells": [3, 13],
                                                 "invalid_cells": [13], "condition_note": "fixture"}}
    assert p_gt60(M.cal_phys, 30.0, 1)[1] is False and p_gt60(M.cal_phys, 25.0, 0)[1] is True
    assert p_gt60(M.cal_phys, 90.0, 0)[1] is False  # unevaluated cell -> invalid
    r = forecast(ForecastRequest(request_id="p", snapshot=s), build_context(s, M, history=None))
    f = {x.leg_id: x for x in r.forecasts}
    assert f["C"].p_gt60_valid is False and f["B"].p_gt60_valid is True
    assert f["B"].p_dep_delay_gt60 <= f["B"].p_dep_delay_gt15  # P(>60) can never exceed P(>15)


def test_inconclusive_severe_delay_cells_are_not_valid_when_a_valid_list_is_published():
    import copy

    from aeronexus_core.forecast.service import p_gt60

    from .core_fixtures import noisy_models

    tab = copy.deepcopy(noisy_models().cal_phys)
    # cell 3 evaluated and not miscalibrated, but not RELIABLE on every fold -> excluded from valid_cells -> not valid
    tab.meta["reliability"] = {"p_gt60": {"experiment": "E-fixture", "evaluated_cells": [3, 4], "invalid_cells": [],
                                          "valid_cells": [4], "condition_note": "fixture"}}
    p, ok, lims = p_gt60(tab, 25.0, 0)
    assert ok is False and "NOT VALIDATED" in lims[0]
    assert p_gt60(tab, 50.0, 0)[1] is True  # pred 50 -> bin 4 -> cell 4 (RELIABLE everywhere)


def test_h0_baseline_capped_low_where_cancellations_are_visible_at_cutoff():
    """D-1: an H0 baseline touching a station with snapshot-visible cancellations is labelled and capped LOW;
    an H0 leg elsewhere is not flagged. Predictions are unchanged by the cap."""
    from aeronexus_core.contracts.types import LegStatus

    from .fixtures import leg, snapshot

    base = rotation()
    legs = list(base.legs) + [leg("X", "CCC", "AAA", 30, status=LegStatus.CANCELLED),
                              leg("Z", "DDD", "EEE", 400)]
    s = snapshot(legs, as_of_min=0, sid="d1")
    f = {x.leg_id: x for x in forecast(ForecastRequest(request_id="d1", snapshot=s), ctx_of(s)).forecasts}
    assert f["S1"].horizon == Horizon.H0 and f["Z"].horizon == Horizon.H0
    assert any(x.startswith("DISRUPTION_CONTEXT_UNAVAILABLE") for x in f["S1"].limitations)
    assert not any(x.startswith("DISRUPTION_CONTEXT_UNAVAILABLE") for x in f["Z"].limitations)
    assert all(any(x.startswith("HISTORICAL_BASELINE") for x in f[k].limitations) for k in ("S1", "Z"))
    assert f["S1"].confidence.value == "LOW"
    assert f["S1"].expected_dep_delay == pytest.approx(EXPECTED_DEP["S1"])
