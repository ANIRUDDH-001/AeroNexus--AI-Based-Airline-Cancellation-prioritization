"""Network impact simulation of controller actions on a decision-time snapshot (CONTRACT §4, §7).

Actions: CANCEL_LEG / CANCEL_CYCLE (remove legs from their tail chain), HOLD (departure floor, never an addition),
SWAP_TAILS (structural only: tail A takes B's rotation from B's hand-over leg on and vice versa; crew / maintenance
UNKNOWN). Delays propagate along tail chains through the forecast kernel itself (no double counting). Removing legs
can leave an aircraft at a station other than its next leg's origin: such legs are flagged CONTINUITY_BREAK and fall
back to H0 (the simulator never invents a ferry or a swap). Delays above the configured policy maximum produce
POLICY_MAX_DELAY_EXCEEDED warnings, never an automatic cancellation.

Incremental evaluation: tails are independent in crew-agnostic mode, so only tails touched by an action are
re-simulated; untouched tails reuse the context's baseline (tested equal to full re-simulation).
Scenarios: common random numbers U[s, leg] (seeded) drive residual noise, so action sets are compared on identical
draws. Dependence: per-leg residuals independent; rotation coupling via propagation only.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from aeronexus_core.contracts.types import (
    Action,
    ActionType,
    DelayDecomposition,
    ErrorCode,
    FeatureAvailability,
    LegOutcome,
    LegStatus,
    ScenarioStats,
    SimulationResult,
)
from aeronexus_core.engine import SnapshotContext
from aeronexus_core.forecast.calibration import GRID
from aeronexus_core.network.propagate import ChainResult, run_chains

MODES = {"HYBRID_D3C": "hybrid", "DETERMINISTIC_PHYSICAL": "phys"}


class CoreInputError(ValueError):
    def __init__(self, code: ErrorCode, message: str, details: dict | None = None):
        super().__init__(f"{code.value}: {message}")
        self.code, self.message, self.details = code, message, details or {}


@dataclass
class Plan:
    """Resolved actions on row indices."""

    cancel: frozenset[int]
    hold: dict[int, float]
    chains: dict[str, np.ndarray]  # effective chains of TOUCHED tails (after swaps and cancellations)
    touched: frozenset[str]
    new_adjacency: set[tuple[int, int]]


def resolve(ctx: SnapshotContext, actions: list[Action]) -> Plan:
    st = ctx.st
    status = {g.leg_id: g.status for g in ctx.snapshot.legs}
    idx = st.leg_index
    tail_of = {int(i): t for t, ch in st.chains.items() for i in ch}
    cancel: set[int] = set()
    hold: dict[int, float] = {}
    swaps: list[tuple[str, str, int, int]] = []
    seen_legs: set[str] = set()
    for a in actions:
        for lid in a.leg_ids:
            if lid not in idx:
                raise CoreInputError(ErrorCode.UNKNOWN_ENTITY, f"unknown leg {lid}", {"leg_id": lid})
        if a.action_type in (ActionType.CANCEL_LEG, ActionType.CANCEL_CYCLE):
            if not a.leg_ids:
                raise CoreInputError(ErrorCode.INVALID_INPUT, "cancel action without legs")
            if a.action_type == ActionType.CANCEL_CYCLE and len(a.leg_ids) != 2:
                raise CoreInputError(ErrorCode.INVALID_INPUT, "CANCEL_CYCLE needs exactly 2 legs (out, back)", {"leg_ids": a.leg_ids})
            for lid in a.leg_ids:
                if status[lid] != LegStatus.SCHEDULED:
                    raise CoreInputError(ErrorCode.INVALID_INPUT, f"{lid} is {status[lid].value}: only SCHEDULED legs can be cancelled",
                                         {"leg_id": lid})
                if lid in seen_legs and idx[lid] in cancel:
                    raise CoreInputError(ErrorCode.INVALID_INPUT, f"duplicate cancellation of {lid}", {"leg_id": lid})
                seen_legs.add(lid)
                cancel.add(idx[lid])
        elif a.action_type == ActionType.HOLD:
            if a.hold_minutes is None or a.hold_minutes < 0 or not a.leg_ids:
                raise CoreInputError(ErrorCode.INVALID_INPUT, "HOLD needs leg_ids and hold_minutes >= 0")
            for lid in a.leg_ids:
                if status[lid] != LegStatus.SCHEDULED:
                    raise CoreInputError(ErrorCode.INVALID_INPUT, f"{lid} is {status[lid].value}: only SCHEDULED legs can be held")
                i = idx[lid]
                hold[i] = max(hold.get(i, 0.0), float(a.hold_minutes))
        elif a.action_type == ActionType.SWAP_TAILS:
            if len(a.tail_ids) != 2 or len(a.leg_ids) != 2:
                raise CoreInputError(ErrorCode.INVALID_INPUT, "SWAP_TAILS needs tail_ids [A, B] and leg_ids [first leg A hands over, "
                                                              "first leg B hands over]")
            ta, tb = a.tail_ids
            ia, ib = idx[a.leg_ids[0]], idx[a.leg_ids[1]]
            if tail_of.get(ia) != ta or tail_of.get(ib) != tb:
                raise CoreInputError(ErrorCode.INVALID_INPUT, "swap legs must belong to the named tails", {"leg_ids": a.leg_ids})
            if any(status[x] != LegStatus.SCHEDULED for x in a.leg_ids):
                raise CoreInputError(ErrorCode.INVALID_INPUT, "swap hand-over legs must be SCHEDULED")
            if ctx.prep.dep_st[ia] != ctx.prep.dep_st[ib] or (a.station and a.station != ctx.prep.dep_st[ia]):
                raise CoreInputError(ErrorCode.INVALID_INPUT, "swap hand-over legs must depart from the same station")
            swaps.append((ta, tb, ia, ib))
        else:
            raise CoreInputError(ErrorCode.UNSUPPORTED_ACTION, f"unsupported action {a.action_type}")
    chains = {t: np.asarray(st.chains[t]) for t in {x for s_ in swaps for x in s_[:2]}}
    for ta, tb, ia, ib in swaps:
        A, B = chains[ta], chains[tb]
        pa, pb = int(np.flatnonzero(A == ia)[0]), int(np.flatnonzero(B == ib)[0])
        chains[ta], chains[tb] = np.concatenate([A[:pa], B[pb:]]), np.concatenate([B[:pb], A[pa:]])
    touched = set(chains)
    for i in list(cancel) + list(hold):
        if i in tail_of:
            touched.add(tail_of[i])
    for t in touched:
        ch = chains.get(t, np.asarray(st.chains[t]))
        chains[t] = np.array([i for i in ch if i not in cancel], dtype=int)
    orig_adj = {(int(c[k - 1]), int(c[k])) for t in touched for c in [np.asarray(st.chains[t])] for k in range(1, len(c))}
    new_adj = {(int(c[k - 1]), int(c[k])) for c in chains.values() for k in range(1, len(c))} - orig_adj
    return Plan(frozenset(cancel), hold, chains, frozenset(touched), new_adj)


def run_plan(ctx: SnapshotContext, plan: Plan, U: np.ndarray | None, mode: str, incremental: bool) -> dict[str, ChainResult]:
    """Chain results for every tail under the plan. Incremental: untouched tails reuse the deterministic baseline."""
    st = ctx.st
    if incremental and U is None and mode == ctx.mode:
        tails = sorted(plan.touched)
        res = dict(ctx.det)
    else:
        tails = sorted(st.chains)
        res = {}
    chains = [plan.chains.get(t, np.asarray(st.chains[t])) for t in tails]
    holds = [{int(i): plan.hold[int(i)] for i in ch if int(i) in plan.hold} for ch in chains]
    for t, r in zip(tails, run_chains(ctx.prep, chains, holds, U, mode), strict=True):
        res[t] = r
    return res


def _loose_dep(ctx: SnapshotContext, plan: Plan, in_chain: set[int], U: np.ndarray | None) -> dict[int, np.ndarray]:
    """Legs without a tail chain: observed or H0 (+ noise), hold floor."""
    prep = ctx.prep
    out = {}
    S = 1 if U is None else U.shape[0]
    for i in range(ctx.st.n):
        if i in in_chain or i in plan.cancel or ctx.st.L.cancelled_snapshot.iat[i]:
            continue
        if not np.isnan(prep.obs_dep[i]):
            d = np.full(S, prep.obs_dep[i])
        else:
            d = np.full(S, prep.base_h0[i])
            if U is not None and prep.noise_h0 is not None:
                d = d + prep.noise_h0.quantile_at(U[:, i], d, np.zeros(S, int))
            if i in plan.hold:
                d = np.maximum(d, plan.hold[i])
        out[i] = d
    return out


def _totals(ctx, res, loose, plan) -> np.ndarray:
    ops = ~ctx.st.L.is_context.to_numpy()
    tot = None
    for r in res.values():
        if len(r.legs) == 0:
            continue
        m = ops[r.legs]
        v = np.maximum(r.dep[:, m], 0).sum(axis=1)
        tot = v if tot is None else tot + v
    for i, d in loose.items():
        if ops[i]:
            v = np.maximum(d, 0)
            tot = v if tot is None else tot + v
    return tot if tot is not None else np.zeros(1)


def simulate(ctx: SnapshotContext, actions: list[Action], mode: str = "HYBRID_D3C", n_scenarios: int = 0, seed: int = 0,
             policy_max_delay: float | None = None, incremental: bool = True) -> SimulationResult:
    if mode not in MODES:
        raise CoreInputError(ErrorCode.INVALID_INPUT, f"mode must be one of {sorted(MODES)}")
    kmode = MODES[mode]
    warnings = list(ctx.notes)
    if kmode == "hybrid" and not ctx.models.hybrid:
        kmode = "phys"
        warnings.append("MODEL_UNAVAILABLE: D3c residual missing -> physical rule only")
    plan = resolve(ctx, actions)
    res = run_plan(ctx, plan, None, kmode, incremental)
    in_chain = {int(i) for r in res.values() for i in r.legs}
    loose = _loose_dep(ctx, plan, in_chain, None)
    prep, L = ctx.prep, ctx.st.L
    phys = ctx.models.phys
    tail_now = {int(i): t for t, r in res.items() for i in r.legs}
    outcomes: list[LegOutcome] = []
    pos = {int(i): (t, p) for t, r in res.items() for p, i in enumerate(r.legs)}
    ops = ~L.is_context.to_numpy()
    k = {"legs_total": 0, "legs_operated": 0, "cancelled_by_action": 0, "cancelled_snapshot": 0, "total_dep_delay_min": 0.0,
         "total_arr_delay_min": 0.0, "legs_dep_delay_gt15": 0, "max_dep_delay_min": 0.0, "policy_warnings": 0,
         "continuity_breaks": 0, "future_legs": 0, "future_total_dep_delay_min": 0.0, "holds_binding": 0}
    for g in ctx.snapshot.legs:
        i = ctx.st.leg_index[g.leg_id]
        w: list[str] = []
        if i in plan.cancel or g.status == LegStatus.CANCELLED:
            by = "ACTION" if i in plan.cancel else "SNAPSHOT"
            outcomes.append(LegOutcome(leg_id=g.leg_id, tail_id=g.tail_id, operated=False, cancelled_by=by, dep_delay=None,
                                       arr_delay=None))
            if ops[i]:
                k["legs_total"] += 1
                k["cancelled_by_action" if by == "ACTION" else "cancelled_snapshot"] += 1
            continue
        dec = None
        if i in pos:
            t, p = pos[i]
            r = res[t]
            dep, arr = float(r.dep[0, p]), float(r.arr[0, p])
            if p > 0 and (int(r.legs[p - 1]), i) in plan.new_adjacency and prep.arr_st[r.legs[p - 1]] != prep.dep_st[i]:
                w.append(f"CONTINUITY_BREAK: tail {t} is at {prep.arr_st[r.legs[p - 1]]}, leg departs {prep.dep_st[i]} "
                         "(no ferry/swap is invented; leg forecast falls back to H0)")
                if ops[i]:
                    k["continuity_breaks"] += 1
            if r.kind[p] == "h1" and phys is not None:
                inh, res_ = float(r.inherited[0, p]), float(r.residual[0, p])
                total = inh + phys.c + res_
                j = int(r.legs[p - 1])
                inc = float(r.arr[0, p - 1])
                dec = DelayDecomposition(total=total, inherited=inh,
                                         buffer_absorbed=max(0.0, max(inc, 0.0) - (inh / phys.a if phys.a else 0.0)),
                                         baseline_offset=phys.c, residual_correction=res_, primary=total - inh,
                                         incoming_arrival_delay=inc,
                                         incoming_provenance=FeatureAvailability.OBSERVED if r.depth[p] == 0 else FeatureAvailability.PREDICTED,
                                         scheduled_turn_min=float(prep.std[i] - prep.sta[j]))
                if i in plan.hold and plan.hold[i] > total + 1e-9:
                    w.append(f"HOLD_FLOOR_BINDING: departure delay = hold {plan.hold[i]:g} min (model total {total:.1f})")
                    k["holds_binding"] += 1
        else:
            d = float(loose[i][0])
            dep = d
            arr = float(prep.obs_arr[i]) if not np.isnan(prep.obs_arr[i]) else d + float(prep.blk[i])
        if policy_max_delay is not None and dep > policy_max_delay:
            w.append(f"POLICY_MAX_DELAY_EXCEEDED: {dep:.0f} > {policy_max_delay:g} min (CONFIGURED_POLICY, semantics "
                     "unverified; never an automatic cancellation)")
            if ops[i]:
                k["policy_warnings"] += 1
        outcomes.append(LegOutcome(leg_id=g.leg_id, tail_id=tail_now.get(i, g.tail_id), operated=True, dep_delay=dep,
                                   arr_delay=arr, decomposition=dec, warnings=w))
        if ops[i]:
            k["legs_total"] += 1
            k["legs_operated"] += 1
            k["total_dep_delay_min"] += max(dep, 0.0)
            k["total_arr_delay_min"] += max(arr, 0.0)
            k["legs_dep_delay_gt15"] += int(dep > 15)
            k["max_dep_delay_min"] = max(k["max_dep_delay_min"], dep)
            if np.isnan(prep.obs_dep[i]):
                k["future_legs"] += 1
                k["future_total_dep_delay_min"] += max(dep, 0.0)
    k["otp15_share"] = 1.0 - k["legs_dep_delay_gt15"] / k["legs_operated"] if k["legs_operated"] else float("nan")
    k["mean_dep_delay_min"] = k["total_dep_delay_min"] / k["legs_operated"] if k["legs_operated"] else float("nan")
    stats = None
    if n_scenarios > 0:
        U = scenario_uniforms(ctx.st.n, n_scenarios, seed)
        rs = run_plan(ctx, plan, U, kmode, incremental=False)
        ins = {int(i) for r in rs.values() for i in r.legs}
        tot = _totals(ctx, rs, _loose_dep(ctx, plan, ins, U), plan)
        stats = ScenarioStats(n_scenarios=n_scenarios, method=f"residual inverse-CDF resampling, common random numbers (seed {seed})",
                              total_delay_minutes={"mean": float(tot.mean()), "p10": float(np.quantile(tot, 0.1)),
                                                   "p50": float(np.quantile(tot, 0.5)), "p90": float(np.quantile(tot, 0.9))})
    if plan.touched and any(a.action_type == ActionType.SWAP_TAILS for a in actions):
        warnings.append("SWAP_TAILS evaluated structurally only: crew legality and maintenance are UNKNOWN")
    return SimulationResult(snapshot_id=ctx.snapshot.snapshot_id, actions=actions, outcomes=outcomes,
                            kpis={a: float(b) for a, b in k.items()}, scenario_stats=stats, warnings=warnings)


def scenario_uniforms(n_legs: int, n_scenarios: int, seed: int) -> np.ndarray:
    return np.random.default_rng(seed).uniform(GRID[0], GRID[-1], size=(n_scenarios, n_legs))
