"""Adversarial / boundary tests for the core façade paths (hand-written fixtures only)."""
from __future__ import annotations

import threading

import pytest

from aeronexus_core.contracts.types import (
    Action,
    ActionType,
    ForecastRequest,
    LegStatus,
    RecoveryRequest,
    ResponseStatus,
)
from aeronexus_core.forecast.service import forecast
from aeronexus_core.network.simulate import CoreInputError, simulate
from aeronexus_core.recovery.search import recommend_recovery

from .core_fixtures import ctx_of, registry, rotation
from .fixtures import leg, snapshot


def _holdout_threads():
    return [t for t in threading.enumerate() if t.name == "holdout-baseline" and t.is_alive()]


def test_tiny_budget_abstains_budget_exhausted_and_leaves_no_worker_running():
    s = rotation("tiny")
    r = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, budget_ms=0.001), ctx_of(s), registry(), 0.9)
    assert r.status == ResponseStatus.ABSTAIN and r.abstention.reason_code == "BUDGET_EXHAUSTED"
    assert r.search.timed_out and not r.plans
    assert not _holdout_threads()  # the background hold-out baseline is always stopped and joined before return


def test_everything_departed_gives_no_candidates_and_no_forecasts_to_make():
    L = [leg("A", "AAA", "BBB", -200, status=LegStatus.ARRIVED, tail="T", atd=-200, ata=-140),
         leg("B", "BBB", "AAA", -100, status=LegStatus.DEPARTED, tail="T", atd=-95)]
    s = snapshot(L, sid="done")
    r = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s), ctx_of(s), registry(), 0.9)
    assert r.status == ResponseStatus.ABSTAIN and r.abstention.reason_code == "NO_CANDIDATES"
    f = forecast(ForecastRequest(request_id="f", snapshot=s, leg_ids=["B"]), ctx_of(s))
    assert f.forecasts[0].horizon.value == "H2"  # own departure observed: arrival-only forecast
    with pytest.raises(CoreInputError):
        simulate(ctx_of(s), [Action(action_type=ActionType.CANCEL_CYCLE, leg_ids=["A", "B"])])


def test_leg_departing_exactly_at_as_of_is_not_cancellable():
    L = [leg("A", "AAA", "BBB", 0, tail="T"), leg("B", "BBB", "AAA", 100, tail="T")]
    s = snapshot(L, sid="edge")
    r = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s), ctx_of(s), registry(), 0.9)
    assert all("A" not in a.leg_ids for p in r.plans for a in p.actions)  # std must be strictly after as_of


def test_window_end_bounds_candidates():
    s = rotation("win")
    from datetime import timedelta
    r = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, window_end_utc=s.as_of_utc + timedelta(minutes=50)),
                           ctx_of(s), registry(), 0.9)
    assert r.search.candidates_generated["CANCEL_CYCLE"] == 1  # only (B, C) starts inside the window
    assert all(p.actions[0].leg_ids == ["B", "C"] for p in r.plans)


def test_context_cache_is_not_mutated_by_recovery_runs():
    s = rotation("cache")
    ctx = ctx_of(s)
    a = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, seed=1), ctx, registry(), 0.9)
    b = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, seed=1), ctx, registry(), 0.9)  # warm cache
    assert [p.objective.value for p in a.plans] == [p.objective.value for p in b.plans]
    base = simulate(ctx, [])
    assert {o.leg_id: o.dep_delay for o in base.outcomes}["F"] == pytest.approx(45.0)


# ---------------------------------------------------------------------------------------------- with scenario noise


def test_noise_makes_scenarios_spread_and_simulation_reproducible():
    s = rotation("noisy")
    ctx = ctx_of(s, noisy=True)
    a, b = simulate(ctx, [], n_scenarios=16, seed=7), simulate(ctx, [], n_scenarios=16, seed=7)
    q = a.scenario_stats.total_delay_minutes
    assert q["p10"] < q["p90"]  # residual draws actually vary
    assert q == b.scenario_stats.total_delay_minutes  # same seed -> identical scenarios


def test_holdout_plans_under_noise_are_verified_and_reported_on_holdout_draws():
    s = rotation("noisy-rec")
    ctx = ctx_of(s, noisy=True)
    r = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, n_scenarios=8, seed=3), ctx, registry(), 0.9)
    assert r.status == ResponseStatus.OK
    allowed = {"HOLD:NO_MODELLED_BENEFIT", "PLAN:NOT_BEYOND_NOISE_HOLDOUT", "PLAN:NO_IMPROVEMENT_ON_SEARCH_SAMPLE",
               "PLAN:NOT_ROBUST_TO_TAIL_STRESS",
               "PLAN:FAILED_VERIFICATION"}
    assert set(r.search.candidates_rejected) <= allowed
    for p in r.plans:
        assert p.verification.passed and p.scenario_stats.n_scenarios == 32  # values measured on the hold-out draws
        assert p.verification.recomputed_objective == pytest.approx(p.objective.value, rel=1e-6)
        assert p.improvement > 0
    again = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, n_scenarios=8, seed=3), ctx_of(s, noisy=True),
                               registry(), 0.9)
    assert [p.objective.value for p in again.plans] == [p.objective.value for p in r.plans]


def test_marginal_cycle_is_rejected_as_noise_not_reported_as_a_gain():
    # only S1/S2 is a candidate (window); at cancel base 30 its search-sample gain is positive but, on the seed-0
    # hold-out draws, not beyond 2 paired SE -> rejected (probed scan: base 30-34 rejected at seed 0, kept at seeds 1-2)
    from datetime import timedelta
    s = rotation("marginal")
    r = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, n_scenarios=8, seed=0,
                                           window_start_utc=s.as_of_utc + timedelta(minutes=450)),
                           ctx_of(s, noisy=True), registry(domestic_cancel_base="30"), 0.9)
    assert r.search.candidates_generated["CANCEL_CYCLE"] == 1
    assert r.status == ResponseStatus.ABSTAIN and r.abstention.reason_code == "NO_IMPROVEMENT" and not r.plans
    assert r.search.candidates_rejected["PLAN:NOT_BEYOND_NOISE_HOLDOUT"] == 1


def test_plans_are_ranked_by_the_holdout_objective_they_report():
    s = rotation("rank")
    r = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, n_scenarios=8, seed=3), ctx_of(s, noisy=True),
                           registry(), 0.9)
    vals = [p.objective.value for p in r.plans]
    assert len(vals) == 3 and vals == sorted(vals) and [p.rank for p in r.plans] == [1, 2, 3]
    imps = [p.improvement for p in r.plans]
    assert imps == sorted(imps, reverse=True)


def test_holdout_worker_is_stopped_and_joined_when_budget_runs_out(monkeypatch):
    import time as _t

    from aeronexus_core.recovery import search as srch

    def slow_full(self, stop=None, chunks=8):
        while stop is not None and not stop.is_set():
            _t.sleep(0.005)
        return {}

    monkeypatch.setattr(srch._LazyBase, "full", slow_full)
    s = rotation("stop")
    t0 = _t.perf_counter()
    r = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, budget_ms=300), ctx_of(s, noisy=True), registry(), 0.9)
    wall = _t.perf_counter() - t0
    assert r.status == ResponseStatus.ABSTAIN and r.abstention.reason_code == "BUDGET_EXHAUSTED"
    assert r.search.timed_out and not r.plans
    assert wall < 1.0
    assert not _holdout_threads()


def test_tail_stress_doubles_upper_exceedance_and_keeps_lower_half():
    import numpy as np

    from aeronexus_core.recovery.search import tail_stress

    u = np.random.default_rng(0).random(400_000)
    x = tail_stress(u)
    assert np.all(x >= u) and np.array_equal(x[u <= 0.5], u[u <= 0.5])
    for v in (0.8, 0.9, 0.95, 0.99):
        assert abs(np.mean(x > v) - 2 * (1 - v)) < 0.004


def test_kept_plans_report_their_tail_stress_margin():
    s = rotation("stress")
    r = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, n_scenarios=8, seed=3), ctx_of(s, noisy=True),
                           registry(), 0.9)
    assert r.plans and all("severe tail inflated/deflated" in p.explanation for p in r.plans)


def test_tail_relief_halves_exceedance_beyond_the_median_and_keeps_lower_half():
    import numpy as np

    from aeronexus_core.recovery.search import tail_relief

    u = np.random.default_rng(1).random(400_000)
    x = tail_relief(u)
    assert np.all(x <= u) and np.array_equal(x[u <= 0.5], u[u <= 0.5]) and np.all(x[u > 0.5] >= 0.5)
    for v in (0.5, 0.6, 0.8, 0.9, 0.99):
        assert abs(np.mean(x > v) - 0.5 * (1 - v)) < 0.004


@pytest.mark.parametrize("distorted", ["holdout-tailstress", "holdout-tailrelief"])
def test_plan_that_only_pays_under_nominal_tails_is_rejected(monkeypatch, distorted):
    # make the stressed evaluation see no benefit: the cycle must then be rejected, never reported
    from aeronexus_core.recovery import search as srch

    real = srch.evaluate_delta

    def fake(ctx, plan, U, cost, base):
        d, t = real(ctx, plan, U, cost, base)
        if base.key[0] == distorted and plan.cancel:
            d = d + 1e9  # added cycles look catastrophic under this tail distortion
        return d, t

    monkeypatch.setattr(srch, "evaluate_delta", fake)
    s = rotation("stress-rej-" + distorted)
    r = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, n_scenarios=8, seed=3), ctx_of(s, noisy=True),
                           registry(), 0.9)
    assert r.status == ResponseStatus.ABSTAIN and r.abstention.reason_code == "NO_IMPROVEMENT" and not r.plans
    assert r.search.candidates_rejected.get("PLAN:NOT_ROBUST_TO_TAIL_STRESS", 0) >= 1
