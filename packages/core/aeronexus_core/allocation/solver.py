"""Exact cut-target allocator for separable group costs (pure algorithm, no I/O).

Problem. Units are partitioned into groups g. Choosing a set S_g of units in group g costs
    C_g(S_g) = count_cost_g[|S_g|] + sum_{u in S_g} unit_cost_u
Choose sets with sum_g |S_g| = K (mandatory units always in), minimising sum_g C_g(S_g).

Exact arithmetic. Costs are quantised ONCE to integer micro-units (round(c * 1e6)); every comparison, tie and sum in
the search is exact integer arithmetic, so "tie" means equal quantised objective (resolution 1e-6 solver units).
Reported costs are the exact float sums of the chosen terms.

Alternative modes (n_alternatives = k):
  "plans"       (default) exact k best DISTINCT PLANS (unit sets) under the strict total order
                (objective, tie-break key).  The tie-break key of a plan S is  sum_{u in S} 2**rank(u)  for a unique
                rank per unit (Python big ints), i.e. among equal-objective plans prefer the one whose highest-ranked
                (least preferred) differing unit is absent.  The key is additive over disjoint groups and unique per
                plan, so (objective, key) is an additive strict total order: trimming every DP state to its k smallest
                entries is EXACT and memory stays O(k * K * groups) regardless of tie-class size (INC-2026-11-26).
                Within a group, units are sorted by (cost, rank); every best-first increment strictly increases
                (cost, key), so the heap emits subsets in exact order.
  "values"      exact k best DISTINCT OBJECTIVE VALUES (one witness plan each, chosen by the same tie-break).
  "allocations" exact k best DISTINCT CUT-COUNT VECTORS (cuts per group), each with its best plan.
optimal_class_size: exact number of distinct plans attaining the optimum (counting DP, big ints), so a controller
knows when rank 2/3 are mere tie-variants of rank 1.
No convexity assumption is needed; convexity is checked and reported; a marginal greedy cross-checks the optimum.
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from math import comb

import numpy as np

TOL = 1e-6
SCALE = 10 ** 6
MODES = ("plans", "values", "allocations")


MAX_ABS_TERM = 2.0 ** 52 / SCALE  # beyond this, float64 cannot resolve 1/SCALE and quantisation stops being well defined
REL_EPS = 2.0 ** -52  # float64 relative error of the product x * SCALE (one rounding) plus the reported float sum


def q(x: float) -> int:
    return int(round(float(x) * SCALE))


def term_error_bound(cmax: float) -> float:
    """Upper bound, in solver units, on |q(c)/SCALE - c| for one cost term with |c| <= cmax: half a quantum plus the
    float64 rounding of c * SCALE (relative 2**-53, doubled for safety)."""
    return 0.5 / SCALE + cmax * REL_EPS


@dataclass
class Group:
    name: str
    unit_ids: list[str]
    unit_cost: np.ndarray  # (n,) additive per-unit cost
    count_cost: np.ndarray  # (n+1,) cost of cutting m units of the group, count_cost[0] == 0
    mandatory: frozenset[str] = frozenset()

    def __post_init__(self):
        self.unit_cost = np.asarray(self.unit_cost, float)
        self.count_cost = np.asarray(self.count_cost, float)


@dataclass
class Plan:
    cost: float
    units: tuple[str, ...]  # sorted unit ids
    cuts_by_group: dict[str, int]
    qcost: int = 0  # quantised objective (exact integer; equality = tie)
    key: int = 0  # tie-break key (sum of 2**rank)


@dataclass
class SolveResult:
    status: str  # OK | INFEASIBLE_TARGET | CONTRADICTORY_RESTRICTIONS | INVALID_INPUT
    message: str = ""
    plans: list[Plan] = field(default_factory=list)
    optimum: float | None = None
    greedy: float | None = None
    convex_groups: dict[str, bool] = field(default_factory=dict)
    best_table: dict[str, list[float]] = field(default_factory=dict)  # per group: min cost for m cuts (inf = infeasible)
    n_plans_requested: int = 0
    alternatives_exact: bool = True
    mode: str = "plans"
    optimal_class_size: int | None = None  # number of distinct plans attaining the optimum (exact)
    # Quantisation error analysis (solver units). Every plan objective is a sum of at most n_terms = K + n_groups cost
    # terms (one unit_cost per cut unit, one count_cost per group). plan_error_bound bounds |quantised - float| for any
    # plan; the quantised optimum is within optimality_gap_bound (= 2 * plan_error_bound) of the float optimum of the
    # same formulation. Consecutive returned values closer than optimality_gap_bound are reported as near ties: their
    # ORDER is not certified at float precision (their membership in the exact quantised k-best is).
    max_abs_term: float | None = None
    plan_error_bound: float | None = None
    optimality_gap_bound: float | None = None
    near_tie_ranks: list[int] = field(default_factory=list)


def _validate(groups: list[Group], K: int, rank: dict[str, int] | None) -> str | None:
    seen = set()
    for g in groups:
        if len(g.unit_ids) != len(g.unit_cost) or len(g.count_cost) != len(g.unit_ids) + 1:
            return f"group {g.name}: inconsistent sizes"
        if not np.all(np.isfinite(g.unit_cost)) or not np.all(np.isfinite(g.count_cost)):
            return f"group {g.name}: non-finite cost"
        if abs(g.count_cost[0]) > TOL:
            return f"group {g.name}: count_cost[0] must be 0"
        cm = max(float(np.max(np.abs(g.unit_cost), initial=0.0)), float(np.max(np.abs(g.count_cost), initial=0.0)))
        if cm > MAX_ABS_TERM:
            return f"group {g.name}: cost term magnitude {cm:.3g} exceeds the exactly quantisable range {MAX_ABS_TERM:.3g}"
        if not g.mandatory <= set(g.unit_ids):
            return f"group {g.name}: mandatory unit not in group"
        for u in g.unit_ids:
            if u in seen:
                return f"unit {u} appears twice"
            seen.add(u)
    if rank is not None:
        if not seen <= set(rank) or len(set(rank[u] for u in seen)) != len(seen) or any(rank[u] < 0 for u in seen):
            return "rank must give every unit a unique non-negative integer"
    if K < 0:
        return "negative cut target"
    return None


def default_rank(groups: list[Group]) -> dict[str, int]:
    """Deterministic, preference-free tie-break: rank by unit id (later ids are 'less preferred')."""
    return {u: i for i, u in enumerate(sorted(u for g in groups for u in g.unit_ids))}


def plan_key(units, rank: dict[str, int]) -> int:
    return sum(1 << rank[u] for u in units)


# ---------------------------------------------------------------- per-group enumeration
def k_smallest_subsets(costs: list[int], bits: list[int], r: int, k: int) -> list[tuple[int, int, tuple[int, ...]]]:
    """k smallest r-subsets under (sum cost, sum 2**bit), exact and strictly increasing. Returns (qcost, key, positions)."""
    n = len(costs)
    if r < 0 or r > n:
        return []
    if r == 0:
        return [(0, 0, ())]
    order = sorted(range(n), key=lambda i: (costs[i], bits[i]))
    c = [costs[i] for i in order]
    b = [1 << bits[i] for i in order]
    start = tuple(range(r))
    heap = [(sum(c[:r]), sum(b[:r]), start)]
    seen = {start}
    out = []
    while heap and len(out) < k:  # O(k * r) memory
        cost, key, idx = heapq.heappop(heap)
        out.append((cost, key, tuple(sorted(order[i] for i in idx))))
        for j in range(r):
            nxt = idx[j] + 1
            if nxt < n and (j == r - 1 or nxt < idx[j + 1]):
                t = idx[:j] + (nxt,) + idx[j + 1:]
                if t not in seen:
                    seen.add(t)
                    heapq.heappush(heap, (cost - c[idx[j]] + c[nxt], key - b[idx[j]] + b[nxt], t))
    return out


def k_smallest_values(costs: list[int], bits: list[int], r: int, k: int, max_pops: int = 20000):
    """k smallest DISTINCT sums of r-subsets; witness = the tie-break-minimal subset of that sum.

    Equal-cost units form classes; a count vector over classes determines the sum; the minimal-key witness takes the
    lowest-bit units of each class.  From the leftmost fill every count vector is reachable by moving a token to the
    next (strictly costlier) class, so best-first is exact.  Returns (list[(qcost, key, positions)], exact)."""
    n = len(costs)
    if r < 0 or r > n:
        return [], True
    if r == 0:
        return [(0, 0, ())], True
    order = sorted(range(n), key=lambda i: (costs[i], bits[i]))
    vals, starts, mult = [], [], []
    for pos, i in enumerate(order):
        if vals and costs[i] == vals[-1]:
            mult[-1] += 1
        else:
            vals.append(costs[i])
            starts.append(pos)
            mult.append(1)
    qn = len(vals)
    x0, left = [0] * qn, r
    for i in range(qn):
        x0[i] = min(mult[i], left)
        left -= x0[i]
    x0 = tuple(x0)

    def witness(x):
        pos = tuple(sorted(order[starts[i] + j] for i in range(qn) for j in range(x[i])))
        return pos, sum(1 << bits[p] for p in pos)

    best: dict[int, tuple] = {}
    heap = [(sum(a * v for a, v in zip(x0, vals, strict=True)), x0)]
    seen, pops, exact = {x0}, 0, True
    while heap:
        cost, x = heapq.heappop(heap)
        pops += 1
        if cost not in best:
            if len(best) == k:
                break
            best[cost] = []
        pos, key = witness(x)
        best[cost].append((key, pos))
        if pops >= max_pops:
            exact = False
            break
        for i in range(qn - 1):
            if x[i] > 0 and x[i + 1] < mult[i + 1]:
                y = list(x)
                y[i] -= 1
                y[i + 1] += 1
                y = tuple(y)
                if y not in seen:
                    seen.add(y)
                    heapq.heappush(heap, (cost - vals[i] + vals[i + 1], y))
    if exact and heap and len(best) == k:
        pass  # stopped because the (k+1)-th distinct value appeared: every vector of the k values was popped
    out = [(c, *min(ws)) for c, ws in sorted(best.items())][:k]
    return out, exact


def min_count(costs: list[int], r: int) -> tuple[int, int] | None:
    """(min sum, number of r-subsets attaining it) -- exact, closed form via the boundary tie class."""
    if r < 0 or r > len(costs):
        return None
    if r == 0:
        return 0, 1
    s = sorted(costs)
    boundary = s[r - 1]
    below = sum(1 for x in s if x < boundary)
    eq = sum(1 for x in s if x == boundary)
    return sum(s[:r]), comb(eq, r - below)


# ---------------------------------------------------------------- solver
def _group_options(g: Group, k: int, K: int, mode: str, rank: dict[str, int]):
    """count m -> list of (qcost, key, fcost, unit ids) with mandatory units forced in."""
    mand = [i for i, u in enumerate(g.unit_ids) if u in g.mandatory]
    opt = [i for i, u in enumerate(g.unit_ids) if u not in g.mandatory]
    qc = [q(c) for c in g.unit_cost]
    mq = sum(qc[i] for i in mand)
    mk = sum(1 << rank[g.unit_ids[i]] for i in mand)
    mf = float(g.unit_cost[mand].sum()) if mand else 0.0
    oc = [qc[i] for i in opt]
    ob = [rank[g.unit_ids[i]] for i in opt]
    res, counts, exact = {}, {}, True
    kk = 1 if mode == "allocations" else k
    for m in range(len(mand), min(len(g.unit_ids), K) + 1):
        if mode == "values":
            subs, ok = k_smallest_values(oc, ob, m - len(mand), kk)
            exact &= ok
        else:
            subs = k_smallest_subsets(oc, ob, m - len(mand), kk)
        lst = []
        for c, key, pos in subs:
            ids = [g.unit_ids[opt[p]] for p in pos]
            lst.append((q(g.count_cost[m]) + mq + c, mk + key,
                        float(g.count_cost[m]) + mf + float(sum(g.unit_cost[opt[p]] for p in pos)),
                        tuple(sorted([g.unit_ids[i] for i in mand] + ids))))
        if lst:
            res[m] = lst
            mc = min_count(oc, m - len(mand))
            counts[m] = (q(g.count_cost[m]) + mq + mc[0], mc[1])
    return res, counts, exact


def _trim(lst: list, k: int, mode: str) -> list:
    """lst items: (qcost, key, ...). Exact under the additive strict order (qcost, key)."""
    lst.sort(key=lambda x: (x[0], x[1]))
    if mode != "values":
        return lst[:k]
    out = []
    for x in lst:
        if not out or x[0] > out[-1][0]:
            out.append(x)
            if len(out) == k:
                break
    return out


def solve(groups: list[Group], K: int, k: int = 3, mode: str = "plans", rank: dict[str, int] | None = None,
          distinct: bool | None = None) -> SolveResult:
    """Exact k best alternatives (see module docstring for the three modes). `distinct` is a deprecated alias:
    distinct=True -> mode="values"."""
    if distinct is not None:
        mode = "values" if distinct else "plans"
    if mode not in MODES:
        return SolveResult("INVALID_INPUT", f"unknown mode {mode}")
    err = _validate(groups, K, rank)
    if err:
        return SolveResult("INVALID_INPUT", err)
    rank = rank if rank is not None else default_rank(groups)
    n_mand = sum(len(g.mandatory) for g in groups)
    n_all = sum(len(g.unit_ids) for g in groups)
    if n_mand > K:
        return SolveResult("CONTRADICTORY_RESTRICTIONS", f"{n_mand} mandatory units exceed cut target {K}")
    if K > n_all:
        return SolveResult("INFEASIBLE_TARGET", f"cut target {K} exceeds {n_all} eligible units")
    opts, counts, exact = [], [], True
    for g in groups:
        o, cnt, ok = _group_options(g, k, K, mode, rank)
        opts.append(o)
        counts.append(cnt)
        exact &= ok
    # k-best DP with parent pointers: entry = (qcost, key, fcost, prev_t, prev_idx, m, opt_idx)
    layers: list[dict[int, list[tuple]]] = []
    prev: dict[int, list[tuple]] = {0: [(0, 0, 0.0, -1, -1, 0, -1)]}
    cprev: dict[int, tuple[int, int]] = {0: (0, 1)}  # counting DP: total -> (min qcost, #plans)
    for o, cnt in zip(opts, counts, strict=True):
        nd: dict[int, list] = {}
        cnd: dict[int, tuple[int, int]] = {}
        for t, lst in prev.items():
            for m, glist in o.items():
                tt = t + m
                if tt > K:
                    continue
                b = nd.setdefault(tt, [])
                for pi, e in enumerate(lst):
                    for oi, (c2, k2, f2, _u) in enumerate(glist):
                        b.append((e[0] + c2, e[1] + k2, e[2] + f2, t, pi, m, oi))
        for t, (c0, n0) in cprev.items():
            for m, (c1, n1) in cnt.items():
                tt = t + m
                if tt > K:
                    continue
                c, n = c0 + c1, n0 * n1
                if tt not in cnd or c < cnd[tt][0]:
                    cnd[tt] = (c, n)
                elif c == cnd[tt][0]:
                    cnd[tt] = (c, cnd[tt][1] + n)
        nd = {tt: _trim(v, k, mode) for tt, v in nd.items()}
        layers.append(nd)
        prev, cprev = nd, cnd
    final = prev.get(K, []) if groups else ([(0, 0, 0.0, -1, -1, 0, -1)] if K == 0 else [])
    if not final:
        return SolveResult("INFEASIBLE_TARGET", "no feasible combination reaches the cut target")
    plans = []
    for idx in range(len(final)):
        units, cuts, t, i = [], {}, K, idx
        for gi in range(len(groups) - 1, -1, -1):
            _c, _k, _f, pt, pi, m, oi = layers[gi][t][i]
            if m:
                cuts[groups[gi].name] = m
                units.extend(opts[gi][m][oi][3])
            t, i = pt, pi
        e = final[idx]
        plans.append(Plan(float(e[2]), tuple(sorted(units)), dict(sorted(cuts.items())), qcost=e[0], key=e[1]))
    best = {g.name: [o[m][0][2] if m in o else math.inf for m in range(len(g.unit_ids) + 1)]
            for g, o in zip(groups, opts, strict=True)}
    res = SolveResult("OK", plans=plans, optimum=plans[0].cost, best_table=best, n_plans_requested=k, mode=mode)
    res.alternatives_exact = exact
    if groups and K in cprev:
        assert cprev[K][0] == plans[0].qcost, "counting DP disagrees with k-best DP"
        res.optimal_class_size = cprev[K][1]
    else:
        res.optimal_class_size = 1
    cmax = max((max(float(np.max(np.abs(g.unit_cost), initial=0.0)), float(np.max(np.abs(g.count_cost), initial=0.0)))
                for g in groups), default=0.0)
    res.max_abs_term = cmax
    res.plan_error_bound = (K + len(groups)) * term_error_bound(cmax)
    res.optimality_gap_bound = 2.0 * res.plan_error_bound
    res.near_tie_ranks = [i + 1 for i in range(1, len(plans))
                          if plans[i].qcost != plans[i - 1].qcost
                          and abs(plans[i].cost - plans[i - 1].cost) <= res.optimality_gap_bound]
    res.convex_groups = {n: _is_convex(t) for n, t in best.items()}
    res.greedy = _greedy(best, K)
    return res


def _is_convex(t: list[float]) -> bool:
    v = [x for x in t if math.isfinite(x)]
    d = np.diff(v)
    return bool(np.all(np.diff(d) >= -TOL)) if len(d) > 1 else True


def _greedy(best: dict[str, list[float]], K: int) -> float | None:
    """Marginal greedy on the per-group best tables (starting from each group's first feasible count)."""
    m, total, h = {}, 0.0, []
    for n, t in best.items():
        first = next((i for i, x in enumerate(t) if math.isfinite(x)), None)
        if first is None:
            continue
        m[n] = first
        total += t[first]
        if first + 1 < len(t) and math.isfinite(t[first + 1]):
            heapq.heappush(h, (t[first + 1] - t[first], n))
    used = sum(m.values())
    if used > K:
        return None
    for _ in range(K - used):
        if not h:
            return None
        d, n = heapq.heappop(h)
        m[n] += 1
        total += d
        t = best[n]
        if m[n] + 1 < len(t) and math.isfinite(t[m[n] + 1]):
            heapq.heappush(h, (t[m[n] + 1] - t[m[n]], n))
    return total


def brute_force_all(groups: list[Group], K: int, rank: dict[str, int] | None = None):
    """Reference: every feasible K-subset as (qcost, key, fcost, units, cuts) sorted by (qcost, key). Tests only."""
    from itertools import combinations

    rank = rank if rank is not None else default_rank(groups)
    allu = [(g, i) for g in groups for i in range(len(g.unit_ids))]
    mand = {u for g in groups for u in g.mandatory}
    out = []
    for cmb in combinations(range(len(allu)), K):
        ids = {allu[j][0].unit_ids[allu[j][1]] for j in cmb}
        if not mand <= ids:
            continue
        qc, fc, cuts = 0, 0.0, {}
        for g in groups:
            sel = [i for i, u in enumerate(g.unit_ids) if u in ids]
            qc += q(g.count_cost[len(sel)]) + sum(q(g.unit_cost[i]) for i in sel)
            fc += float(g.count_cost[len(sel)]) + float(g.unit_cost[sel].sum())
            if sel:
                cuts[g.name] = len(sel)
        out.append((qc, plan_key(ids, rank), fc, tuple(sorted(ids)), dict(sorted(cuts.items()))))
    out.sort(key=lambda x: (x[0], x[1]))
    return out


def brute_force(groups: list[Group], K: int, k: int = 3, rank: dict[str, int] | None = None):
    """Exact k best plans (mode "plans") by exhaustive enumeration: [(fcost, units)]."""
    return [(x[2], x[3]) for x in brute_force_all(groups, K, rank)[:k]]
