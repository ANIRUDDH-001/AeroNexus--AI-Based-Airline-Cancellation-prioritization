"""Allocator solver: exact k-best PLANS / VALUES / ALLOCATIONS vs exhaustive enumeration, adversarial ties,
mandatory units, non-convex count costs, bounded memory, optimal-class counting, determinism."""
from __future__ import annotations

import time
import tracemalloc
from math import comb

import numpy as np
import pytest

from aeronexus_core.allocation.solver import Group, brute_force_all, solve


def rand_instance(rng, max_groups=4, max_size=5, cost_hi=3, mand_p=0.12):
    G, u = [], 0
    for gi in range(int(rng.integers(1, max_groups + 1))):
        n = int(rng.integers(1, max_size + 1))
        ids = [f"u{u + i:02d}" for i in range(n)]
        u += n
        G.append(Group(f"g{gi}", ids, rng.integers(0, cost_hi, n).astype(float),  # small range => heavy ties
                       np.concatenate([[0], np.cumsum(rng.integers(-6, 20, n))]).astype(float),  # often non-convex
                       frozenset(i for i in ids if rng.random() < mand_p)))
    return G, u


def ref_values(allp, k):
    out = []
    for x in allp:
        if not out or x[0] > out[-1][0]:
            out.append(x)
    return out[:k]


def ref_allocations(allp, k):
    out, seen = [], set()
    for x in allp:
        v = tuple(sorted(x[4].items()))
        if v not in seen:
            seen.add(v)
            out.append(x)
    return out[:k]


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_plans_mode_exact_identity_vs_exhaustive(seed):
    rng = np.random.default_rng(seed)
    for _ in range(250):
        G, n = rand_instance(rng)
        K, k = int(rng.integers(0, n + 1)), int(rng.integers(1, 6))
        r, allp = solve(G, K, k), brute_force_all(G, K)
        if r.status != "OK":
            assert not allp or r.status == "CONTRADICTORY_RESTRICTIONS"
            continue
        assert [(p.qcost, p.key, p.units) for p in r.plans] == [(x[0], x[1], x[3]) for x in allp[:k]]
        for p, x in zip(r.plans, allp, strict=False):
            assert p.cost == pytest.approx(x[2]) and p.cuts_by_group == x[4]
        assert r.optimal_class_size == sum(1 for x in allp if x[0] == allp[0][0])


@pytest.mark.parametrize("seed", [4, 5])
def test_values_mode_vs_exhaustive(seed):
    rng = np.random.default_rng(seed)
    for _ in range(250):
        G, n = rand_instance(rng)
        K, k = int(rng.integers(0, n + 1)), int(rng.integers(1, 6))
        r, allp = solve(G, K, k, mode="values"), brute_force_all(G, K)
        if r.status != "OK":
            continue
        ref = ref_values(allp, k)
        # value AND witness identity: the witness is the tie-break-minimal plan of that value
        assert [(p.qcost, p.units) for p in r.plans] == [(x[0], x[3]) for x in ref]
        assert r.alternatives_exact


@pytest.mark.parametrize("seed", [6, 7])
def test_allocations_mode_vs_exhaustive(seed):
    rng = np.random.default_rng(seed)
    for _ in range(250):
        G, n = rand_instance(rng)
        K, k = int(rng.integers(0, n + 1)), int(rng.integers(1, 6))
        r, allp = solve(G, K, k, mode="allocations"), brute_force_all(G, K)
        if r.status != "OK":
            continue
        ref = ref_allocations(allp, k)
        assert [(p.qcost, p.units, p.cuts_by_group) for p in r.plans] == [(x[0], x[3], x[4]) for x in ref]


def test_custom_rank_is_respected_and_validated():
    rng = np.random.default_rng(9)
    for _ in range(100):
        G, n = rand_instance(rng)
        ids = [u for g in G for u in g.unit_ids]
        perm = rng.permutation(len(ids))
        rank = {u: int(perm[i]) for i, u in enumerate(ids)}
        K = int(rng.integers(0, n + 1))
        r, allp = solve(G, K, 4, rank=rank), brute_force_all(G, K, rank)
        if r.status == "OK":
            assert [p.units for p in r.plans] == [x[3] for x in allp[:4]]
    G = [Group("a", ["a1", "a2"], np.array([1.0, 1.0]), np.array([0.0, 1.0, 2.0]))]
    assert solve(G, 1, 3, rank={"a1": 0, "a2": 0}).status == "INVALID_INPUT"


def test_deterministic_under_group_order_permutation():
    rng = np.random.default_rng(12)
    for _ in range(100):
        G, n = rand_instance(rng)
        K = int(rng.integers(0, n + 1))
        a = solve(G, K, 5)
        b = solve(list(reversed(G)), K, 5)
        assert a.status == b.status
        if a.status == "OK":
            assert [p.units for p in a.plans] == [p.units for p in b.plans]


def test_float_near_ties_are_exact_after_quantisation():
    # 0.1+0.2 != 0.3 in floats; after micro-unit quantisation {a1,b1} and {a2} would tie -- here K=2 so compare sets
    g = [Group("a", ["a1", "a2"], np.array([0.1, 0.3]), np.array([0.0, 0.0, 0.0])),
         Group("b", ["b1"], np.array([0.2]), np.array([0.0, 0.0]))]
    r = solve(g, 2, 3)
    allp = brute_force_all(g, 2)
    assert [p.units for p in r.plans] == [x[3] for x in allp[:3]]
    assert r.plans[0].qcost == 300000 and r.optimal_class_size == 1


def test_large_tie_class_bounded_memory_and_counted():
    """Adversarial: 8 groups x 25 identical units, K=100 -> astronomically many optimal plans. Must be exact, bounded,
    fast; class size counted exactly in closed form."""
    n, G = 25, []
    for j in range(8):
        G.append(Group(f"g{j}", [f"g{j}u{i:02d}" for i in range(n)], np.ones(n),
                       np.concatenate([[0], np.arange(1, n + 1) * 5.0])))
    tracemalloc.start()
    t = time.perf_counter()
    r = solve(G, 100, 3)
    dt = time.perf_counter() - t
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert r.status == "OK" and len(r.plans) == 3 and dt < 10.0 and peak < 200 * 2**20
    # count_cost linear and unit costs equal => every split of 100 cuts over the groups costs the same:
    # class size = number of 100-subsets of 200 units
    assert r.optimal_class_size == comb(200, 100)
    assert len({p.units for p in r.plans}) == 3 and all(p.qcost == r.plans[0].qcost for p in r.plans)
    assert r.plans[0].key < r.plans[1].key < r.plans[2].key  # strict tie-break order


def test_large_ties_with_mandatory_and_nonconvex():
    rng = np.random.default_rng(21)
    for _ in range(60):
        G, u = [], 0
        for gi in range(int(rng.integers(2, 4))):
            n = int(rng.integers(3, 6))
            ids = [f"u{u + i:02d}" for i in range(n)]
            u += n
            cc = np.concatenate([[0], rng.choice([0, 10, -3, 25], n)]).astype(float)  # non-convex, non-monotone
            G.append(Group(f"g{gi}", ids, np.zeros(n), cc, frozenset(ids[:1]) if rng.random() < 0.5 else frozenset()))
        K = int(rng.integers(0, u + 1))
        for mode in ("plans", "values", "allocations"):
            r, allp = solve(G, K, 4, mode=mode), brute_force_all(G, K)
            if r.status != "OK":
                continue
            ref = {"plans": allp[:4], "values": ref_values(allp, 4), "allocations": ref_allocations(allp, 4)}[mode]
            assert [p.units for p in r.plans] == [x[3] for x in ref], mode


def test_infeasible_contradictory_invalid():
    g = [Group("a", ["a1", "a2"], np.array([1.0, 1.0]), np.array([0.0, 1.0, 2.0]), frozenset({"a1", "a2"}))]
    assert solve(g, 1, 3).status == "CONTRADICTORY_RESTRICTIONS"
    assert solve(g, 3, 3).status == "INFEASIBLE_TARGET"
    assert solve(g, 2, 3, mode="bogus").status == "INVALID_INPUT"
    assert solve([Group("a", ["x"], np.array([np.nan]), np.array([0.0, 1.0]))], 1).status == "INVALID_INPUT"


def test_deprecated_distinct_alias_and_small_ties():
    g = [Group("a", ["a1", "a2"], np.array([1.0, 1.0]), np.array([0.0, 5.0, 10.0])),
         Group("b", ["b1"], np.array([1.0]), np.array([0.0, 5.0]))]
    assert solve(g, 1, 3, distinct=True).mode == "values"
    r = solve(g, 1, 3)
    assert [p.units for p in r.plans] == [("a1",), ("a2",), ("b1",)] and r.optimal_class_size == 3


def _float_bruteforce(groups, K):
    """Float-precision reference (math.fsum of the plan's terms) over every feasible K-subset."""
    import math
    from itertools import combinations

    allu = [(g, i) for g in groups for i in range(len(g.unit_ids))]
    mand = {u for g in groups for u in g.mandatory}
    vals = []
    for cmb in combinations(range(len(allu)), K):
        ids = {allu[j][0].unit_ids[allu[j][1]] for j in cmb}
        if not mand <= ids:
            continue
        terms = []
        for g in groups:
            sel = [i for i, u in enumerate(g.unit_ids) if u in ids]
            terms.append(float(g.count_cost[len(sel)]))
            terms.extend(float(g.unit_cost[i]) for i in sel)
        vals.append(math.fsum(terms))
    return vals


@pytest.mark.parametrize("seed", range(40))
def test_quantised_optimum_is_within_the_reported_bound_of_the_float_optimum(seed):
    # sub-quantum costs (spacing 1e-7 .. 1e-6, magnitudes up to 1e6) force quantisation to merge/reorder plans
    rng = np.random.default_rng(1000 + seed)
    G, n = rand_instance(rng)
    for g in G:
        base = float(rng.choice([1.0, 1e3, 1e6]))
        g.unit_cost = base + rng.integers(0, 12, len(g.unit_ids)) * 1e-7
        g.count_cost = np.concatenate([[0.0], np.cumsum(base + rng.integers(0, 12, len(g.unit_ids)) * 3e-7)])
    K = int(rng.integers(0, n + 1))
    r = solve(G, K, k=3)
    vals = _float_bruteforce(G, K)
    if r.status != "OK":
        assert not vals or r.status in ("CONTRADICTORY_RESTRICTIONS",)
        return
    true_opt = min(vals)
    assert r.optimality_gap_bound > 0
    assert r.plans[0].cost - true_opt <= r.optimality_gap_bound  # certified gap
    assert abs(r.plans[0].qcost / 1e6 - r.plans[0].cost) <= r.plan_error_bound


def test_cost_terms_too_large_to_quantise_exactly_are_rejected():
    big = 2.0 ** 52 / 1e6 * 2
    r = solve([Group("g", ["a", "b"], np.array([big, 1.0]), np.array([0.0, 0.0, 0.0]))], 1)
    assert r.status == "INVALID_INPUT" and "quantisable" in r.message


def test_near_ties_below_the_bound_are_flagged():
    # two plans differing by 4e-7 solver units (< 1 quantum): quantised as a tie or reversed order -> flagged
    G = [Group("g", ["a", "b", "c"], np.array([1.0, 1.0 + 4e-7, 5.0]), np.zeros(4))]
    r = solve(G, 1, k=3, mode="values")
    assert r.status == "OK"
    for i in r.near_tie_ranks:
        assert abs(r.plans[i - 1].cost - r.plans[i - 2].cost) <= r.optimality_gap_bound
