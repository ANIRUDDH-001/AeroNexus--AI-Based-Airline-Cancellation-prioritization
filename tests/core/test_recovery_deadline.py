"""ST-03: recovery cooperative-deadline enforcement (overrun bounded by one chunk/stage) and stage instrumentation, measured with slow-path stubs.

Exposure model being tested: the search checks the deadline between stages and between per-tail chunks; a single
already-started simulation call is not interruptible, so the worst-case overrun is bounded by ONE stage duration.
"""
from __future__ import annotations

import time

import numpy as np

from aeronexus_core.contracts.types import RecoveryRequest, ResponseStatus
from aeronexus_core.network.propagate import run_chains
from aeronexus_core.recovery import search as srch
from aeronexus_core.recovery.search import recommend_recovery, scenario_uniforms
from tests.core.core_fixtures import ctx_of, registry, rotation
from tests.core.test_core_adversarial import _holdout_threads


def _rec(s, budget_ms, noisy=True):
    t0 = time.perf_counter()
    r = recommend_recovery(RecoveryRequest(request_id="r", snapshot=s, budget_ms=budget_ms), ctx_of(s, noisy=noisy),
                           registry(), 0.9)
    wall = time.perf_counter() - t0
    if r.status == ResponseStatus.ABSTAIN and r.abstention.details.get("finalist_abandoned_for_budget"):
        # a finalist left unjudged must never be reported as "no plan beats do-nothing"
        assert r.abstention.reason_code == "BUDGET_EXHAUSTED" and r.search.timed_out
    return r, wall


def test_chunked_evaluation_is_result_identical():
    s = rotation("chunk")
    ctx = ctx_of(s, noisy=True)
    chains = [np.asarray(c) for c in ctx.st.chains.values()] * 3
    U = scenario_uniforms(ctx.st.n, 16, 3)
    whole = run_chains(ctx.prep, chains, [{} for _ in chains], U, ctx.mode)
    parts = [r for i in range(len(chains)) for r in run_chains(ctx.prep, chains[i:i + 1], [{}], U, ctx.mode)]
    for a, b in zip(whole, parts, strict=True):
        assert np.array_equal(a.dep, b.dep, equal_nan=True) and np.array_equal(a.arr, b.arr, equal_nan=True)


def test_stage_timings_reported_on_normal_run():
    r, _ = _rec(rotation("stages"), 5000)
    st = r.search.stage_ms
    for k in ("setup_before_search", "baseline_search_sample", "candidates", "per_tail_evaluation", "beam_search",
              "holdout_baseline_wait", "finalists"):
        assert k in st and st[k] >= 0.0
    assert sum(st.values()) <= r.search.wall_ms + 1.0


def test_slow_per_tail_evaluation_stops_between_chunks(monkeypatch):
    orig = srch.run_chains

    def slow(*a, **k):
        time.sleep(0.15)
        return orig(*a, **k)

    monkeypatch.setattr(srch, "run_chains", slow)
    r, wall = _rec(rotation("slowchunks"), 300)
    assert r.status == ResponseStatus.ABSTAIN and r.abstention.reason_code == "BUDGET_EXHAUSTED"
    assert r.search.timed_out and not r.plans
    assert r.abstention.details["stage"] in ("per_tail_evaluation", "baseline_search_sample", "mandatory_loose_legs")
    assert wall < 0.30 + 0.15 + 0.15  # overrun <= one chunk
    assert not _holdout_threads()


def test_slow_reference_verification_overrun_bounded_by_one_stage(monkeypatch):
    orig = srch.verify
    calls = []

    def slow_verify(*a, **k):
        calls.append(time.perf_counter())
        time.sleep(0.6)
        return orig(*a, **k)

    monkeypatch.setattr(srch, "verify", slow_verify)
    budget = 900
    r, wall = _rec(rotation("slowverify"), budget)
    assert r.search.timed_out
    assert len(calls) <= 2  # no new verification is started once the next one cannot fit
    assert wall < budget / 1000 + 0.6 + 0.25  # overrun bounded by one uninterruptible stage (+ scheduling slack)
    assert all(p.verification.passed for p in r.plans)  # only verified plans are ever returned
    assert not _holdout_threads()


def test_slow_stress_stage_never_returns_unstressed_plan(monkeypatch):
    orig = srch.evaluate_delta
    n = [0]

    def slow_eval(*a, **k):
        n[0] += 1
        if n[0] > 1:  # first call is the hold-out delta; stress calls follow
            time.sleep(0.5)
        return orig(*a, **k)

    monkeypatch.setattr(srch, "evaluate_delta", slow_eval)
    r, wall = _rec(rotation("slowstress"), 800)
    assert wall < 0.8 + 0.5 + 0.25
    for p in r.plans:  # anything returned passed the noise test AND both stresses AND verification
        assert p.verification.passed and "inflated/deflated" in p.explanation
    assert not _holdout_threads()


def test_abandoned_finalist_is_budget_exhausted_not_no_improvement(monkeypatch):
    """First finalist is judged (noise-rejected); the deadline then stops the loop before the next one is judged."""
    orig = srch.evaluate_delta
    calls = [0]

    def judged_then_slow(ctx, plan_r, U, cost, hold):
        calls[0] += 1
        dh, dt = orig(ctx, plan_r, U, cost, hold)
        if calls[0] == 2:  # 1st call = mandatory hold-out delta; 2nd = first finalist: make it lose -> noise rejection
            return dh + 1e9, dt
        if calls[0] > 2:
            time.sleep(0.4)
        return dh, dt

    monkeypatch.setattr(srch, "evaluate_delta", judged_then_slow)
    r, _ = _rec(rotation("abandon"), 700)
    judged = sum(v for k, v in r.search.candidates_rejected.items()
                 if k in ("PLAN:NOT_BEYOND_NOISE_HOLDOUT", "PLAN:NOT_ROBUST_TO_TAIL_STRESS",
                          "PLAN:NO_IMPROVEMENT_ON_SEARCH_SAMPLE"))
    assert r.status == ResponseStatus.ABSTAIN and judged >= 1  # the scenario really judged one finalist first
    assert r.search.timed_out and r.abstention.details["finalist_abandoned_for_budget"] is True
    assert r.abstention.reason_code == "BUDGET_EXHAUSTED"  # previously mislabelled NO_IMPROVEMENT
    assert "judged and rejected" in r.abstention.message
    assert not _holdout_threads()
