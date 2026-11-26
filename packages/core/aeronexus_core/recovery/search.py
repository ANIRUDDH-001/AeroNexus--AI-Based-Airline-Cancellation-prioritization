"""Experimental network recovery: anytime search over same-tail round-trip cancellations (CONTRACT §7).

Mode EXPERIMENTAL_SUPPORTED_CONSTRAINTS. Objective (interpretation experimental_delay_cancel_v1, solver_units_unverified):
    E_s[ sum over not-yet-departed operated legs of the ops day of delay_cost(dep_delay_s) ] + cancellation cost
expectation over S common-random-number scenarios (residual resampling). The do-nothing baseline is evaluated on the
SAME scenarios. Cancellation cost = route base with frequent-route reduction + fully-booked x load factor
(costs.cancel, identical to the allocator).

Candidates and rejections (reported in SearchStats):
* CANCEL_CYCLE: two consecutive legs of one tail chain forming A->B->A, both SCHEDULED after as_of, in scope, tail
  known (ACTUAL_KNOWN/PLANNED) or INFERRED at/above the reconstruction threshold; removing them keeps the aircraft
  continuous. Same-station legs are never candidates. Quota: the QUOTA cycles with the largest baseline downstream
  delay cost of their tail.
* CANCEL_LEG: rejected BREAKS_AIRCRAFT_CONTINUITY (a single removed leg strands the aircraft at the wrong station).
* HOLD: rejected NO_MODELLED_BENEFIT (passenger connections and crew are UNKNOWN; a hold only adds delay in this
  model; any apparent gain would be a model artefact). Mandatory HOLDs are applied to every plan.
* SWAP_TAILS: rejected NOT_SEARCHED (structural only; crew / maintenance UNKNOWN).
Search: tails are independent in crew-agnostic mode, so each tail's delay cost depends only on its own cancellations
(exact per-tail evaluation of up to MAX_PER_TAIL non-overlapping cycles, all chains batched); the route-coupled
cancellation cost is recomputed exactly for every combined plan; combination by beam search (anytime, budget-bounded)
which is NOT a proof of optimality.
Selection on HOLD-OUT scenarios: the beam ranks on the S search draws; each finalist is re-evaluated (full re-simulation)
on S_HOLD fresh draws with a different seed, and is kept only if the search-added cycles beat the mandatory-only plan
(= do nothing when there is no mandatory action) by more than 2 paired standard errors there. Reported objective,
improvement and scenario statistics are the hold-out values (no winner's-curse bias from the search sample), and the
kept plans (up to max_plans, taken in beam order) are ranked by that hold-out objective. Because the calibrated
residual distribution under-predicts severe delays in some seasons/cells (E-CORE-09), a kept plan must ALSO beat the
mandatory-only plan by > 2 paired SE on the same hold-out draws under BOTH tail distortions: severe tail inflated
(tail_stress, every exceedance probability beyond the 75th percentile doubled; E-CORE-09 F3 under-prediction) and
severe tail deflated (tail_relief, every exceedance probability beyond the median halved; F4 over-prediction, the
direction in which cancellation savings are overstated); otherwise PLAN:NOT_ROBUST_TO_TAIL_STRESS.
Verification (independent of the search path): actions resolved from scratch, structural checks, and the objective
recomputed by a separate reference implementation (per-leg cost written independently of costs.delay, leg records read
from the snapshot, cancellation term via the allocator verifier) on both the search and hold-out draws (tolerance 1e-6
relative). Plans whose cycles rest on INFERRED tails carry an UNKNOWN/EMPIRICAL `inferred_rotation` constraint with the
legs, their confidences and the measured pair reliability (or "NOT measured").
"""
from __future__ import annotations

import itertools
import threading
import time

import numpy as np

from aeronexus_core.allocation.units import route_key, routes_from_snapshot
from aeronexus_core.capability.registry import capabilities, unknown_constraints
from aeronexus_core.contracts.types import (
    Abstention,
    Action,
    ActionType,
    ConstraintBasis,
    ConstraintEvaluation,
    ConstraintStatus,
    CoreError,
    CostComponent,
    ErrorCode,
    FeasibilityScope,
    LegStatus,
    Objective,
    RecoveryPlan,
    RecoveryRequest,
    RecoveryResponse,
    ResponseStatus,
    ScenarioStats,
    SearchStats,
    SemanticStatus,
    TailProvenance,
    VerificationCheck,
    VerificationReport,
)
from aeronexus_core.costs.cancel import CancelParams, recompute_cancel_objective
from aeronexus_core.costs.delay import DelayParams, delay_cost, leg_terms
from aeronexus_core.costs.registry import CostRegistry, interpretation
from aeronexus_core.engine import SnapshotContext
from aeronexus_core.network.propagate import run_chains
from aeronexus_core.network.simulate import (
    CoreInputError,
    Plan,
    _loose_dep,
    resolve,
    run_plan,
    scenario_uniforms,
)

QUOTA = 80
MAX_PER_TAIL = 3
S_HOLD = 32
EVAL_CHUNKS = 4  # per-tail evaluation batch split for deadline checks (ST-03); results are chunk-invariant
HOLD_SEED_OFFSET = 7919
TAIL_STRESS_FACTOR = 2.0  # E-CORE-09: severe-delay probability under-predicted by up to ~2x in cells/seasons (F3)


def tail_stress(U: np.ndarray, factor: float = TAIL_STRESS_FACTOR) -> np.ndarray:
    """Monotone distortion of the scenario uniforms that multiplies by `factor` every residual exceedance probability
    beyond the 1 - 0.5/factor quantile (upper half mapped into the upper 1/(2*factor)); lower half unchanged. Used to
    check that a plan does not owe its gain to the under-dispersed severe-delay tail of the calibration tables."""
    return np.where(U > 0.5, 1.0 - (1.0 - U) / factor, U)


def tail_relief(U: np.ndarray, factor: float = TAIL_STRESS_FACTOR) -> np.ndarray:
    """Counterpart of tail_stress: divides by `factor` every residual exceedance probability beyond the median (the
    displaced upper mass sits at the median); lower half unchanged. Over-predicted severe tails overstate the delay a
    cancellation avoids, so a plan must not owe its gain to them either."""
    return np.where(U > 0.5, np.maximum(0.5, 1.0 - factor * (1.0 - U)), U)


def _err(code: ErrorCode, msg: str, details=None) -> RecoveryResponse:
    return RecoveryResponse(status=ResponseStatus.INVALID_REQUEST,
                            error=CoreError(code=code, message=msg, details=details or {}), capabilities=capabilities())


class _Costing:
    """Objective pieces shared by search and verification (built from the snapshot only)."""

    def __init__(self, ctx: SnapshotContext, DP: DelayParams, CP: CancelParams):
        s, L = ctx.snapshot, ctx.st.L
        self.ctx, self.DP, self.CP = ctx, DP, CP
        svc_by_row = np.empty(ctx.st.n, dtype=object)
        for g in s.legs:
            svc_by_row[ctx.st.leg_index[g.leg_id]] = g.service_type
        self.pm, self.otp = leg_terms(DP, L.is_int.to_numpy(float) > 0.5, L.dep.to_numpy(object), svc_by_row)
        self.counts = (~L.is_context.to_numpy()) & np.isnan(ctx.prep.obs_dep)  # not-yet-departed ops-day legs
        self.routes = routes_from_snapshot(s)
        lf = {g.leg_id: (g.pax_booked / g.seats) if (g.pax_booked is not None and g.seats) else None for g in s.legs}
        known = [v for v in lf.values() if v is not None]
        self.lf_fill = float(np.median(known)) if known else 0.0
        self.leg_info = {g.leg_id: {"route": route_key(g), "lf": lf[g.leg_id] if lf[g.leg_id] is not None else self.lf_fill,
                                    "minutes_to_std": (g.std_utc - s.as_of_utc).total_seconds() / 60.0} for g in s.legs}
        self.lf_filled = {k for k, v in lf.items() if v is None}

    def chain_cost(self, legs: np.ndarray, dep: np.ndarray) -> np.ndarray:
        """(S,) delay cost of one chain result."""
        if len(legs) == 0:
            return np.zeros(dep.shape[0])
        m = self.counts[legs]
        return delay_cost(self.DP, dep[:, m], self.pm[legs][m], self.otp[legs][m]).sum(axis=1)

    def loose_cost(self, i: int, d: np.ndarray) -> np.ndarray:
        if not self.counts[i]:
            return np.zeros(len(d))
        return delay_cost(self.DP, np.asarray(d, float)[:, None], self.pm[[i]], self.otp[[i]]).sum(axis=1)

    def cancel(self, leg_ids: list[str]) -> dict:
        if not leg_ids:
            return {"total": 0.0, "route_base": 0.0, "load_factor": 0.0, "cancel_close_to_now": 0.0, "legs_by_route": {}}
        return recompute_cancel_objective(leg_ids, {k: self.leg_info[k] for k in leg_ids}, self.routes, self.CP)


def recommend_recovery(req: RecoveryRequest, ctx: SnapshotContext, registry: CostRegistry,
                       recon_threshold: float, pair_reliability: dict | None = None,
                       t_start: float | None = None) -> RecoveryResponse:
    """t_start: perf_counter origin of the budget (the façade passes its own start so that tail inference and context
    construction count against budget_ms)."""
    t_start = time.perf_counter() if t_start is None else t_start
    budget_s = req.budget_ms / 1000.0
    t_stage = [time.perf_counter()]
    stage_ms: dict[str, float] = {"setup_before_search": round((t_stage[0] - t_start) * 1000, 1)}

    def mark(name: str) -> None:  # ST-03 stage instrumentation (wall ms since the previous mark)
        now = time.perf_counter()
        stage_ms[name] = round(stage_ms.get(name, 0.0) + (now - t_stage[0]) * 1000, 1)
        t_stage[0] = now

    def past(frac: float, extra_s: float = 0.0) -> bool:
        return time.perf_counter() + extra_s - t_start > frac * budget_s
    s, st, prep = req.snapshot, ctx.st, ctx.prep
    try:
        it = interpretation(registry, req.cost_interpretation_id)
        DP = DelayParams.from_interpretation(it)
        CP = CancelParams.from_interpretation(it)
    except (KeyError, ValueError) as e:
        return _err(ErrorCode.INVALID_INPUT, f"cost interpretation unusable for recovery: {e}")
    cost = _Costing(ctx, DP, CP)
    legs = {g.leg_id: g for g in s.legs}
    excluded = set(req.excluded_leg_ids)
    unknown = sorted(x for x in excluded if x not in legs)
    if unknown:
        return _err(ErrorCode.UNKNOWN_ENTITY, "unknown excluded leg ids", details={"leg_ids": unknown[:20]})
    try:
        mand_plan = resolve(ctx, req.mandatory_actions)
    except CoreInputError as e:
        return _err(e.code, e.message, details=e.details)
    if any(st.leg_index[x] in mand_plan.cancel for x in excluded):
        return _err(ErrorCode.CONTRADICTORY_RESTRICTIONS, "a mandatory action cancels an excluded leg")
    stations = set(req.stations) if req.stations else None
    ws = req.window_start_utc or s.as_of_utc
    we = req.window_end_utc
    allowed = set(req.allowed_actions)
    gen = {"CANCEL_CYCLE": 0, "CANCEL_LEG": 0, "HOLD": 0, "SWAP_TAILS": 0}
    rej: dict[str, int] = {}

    def reject(reason, n=1):
        if n:
            rej[reason] = rej.get(reason, 0) + n

    def in_scope(g) -> bool:
        return (g.status == LegStatus.SCHEDULED and g.std_utc > s.as_of_utc and g.std_utc >= ws
                and (we is None or g.std_utc <= we) and (stations is None or g.origin in stations or g.destination in stations))

    scope_legs = [g for g in s.legs if in_scope(g) and g.leg_id not in excluded]
    if ActionType.HOLD in allowed:
        gen["HOLD"] = len(scope_legs)
        reject("HOLD:NO_MODELLED_BENEFIT", len(scope_legs))
    if ActionType.CANCEL_LEG in allowed:
        gen["CANCEL_LEG"] = len(scope_legs)
        reject("CANCEL_LEG:BREAKS_AIRCRAFT_CONTINUITY", len(scope_legs))
    if ActionType.SWAP_TAILS in allowed:
        reject("SWAP_TAILS:NOT_SEARCHED_STRUCTURAL_ONLY")
    S = req.n_scenarios
    U = scenario_uniforms(st.n, S, req.seed)
    mode = ctx.mode
    lid = st.L.leg_id.to_numpy(object)
    # ------------------------------------------------------------------ baseline (do nothing)
    empty = resolve(ctx, [])
    base_res = base_results(ctx, U, ("search", req.seed, S, mode))
    base_tail = {t: cost.chain_cost(r.legs, r.dep) for t, r in base_res.items()}
    in_chain = {int(i) for r in base_res.values() for i in r.legs}
    loose = _loose_dep(ctx, empty, in_chain, U)
    loose_cost = sum((cost.loose_cost(i, d) for i, d in loose.items()), np.zeros(S))
    base_total = sum(base_tail.values(), np.zeros(S)) + loose_cost
    mark("baseline_search_sample")

    def exhausted(stage: str, depth: int = 0, n_eval: int = 0) -> RecoveryResponse:
        """Deadline abstention (cooperative check) before any plan was evaluated; no background work has been started yet."""
        mark(stage)
        stats = SearchStats(depth_reached=depth, scenarios_per_evaluation=S, candidates_generated=gen,
                            candidates_rejected=dict(rej), evaluations_completed=n_eval, distinct_plans_evaluated=1,
                            wall_ms=round((time.perf_counter() - t_start) * 1000, 1), timed_out=True,
                            budget_ms=req.budget_ms, stage_ms=stage_ms)
        return RecoveryResponse(status=ResponseStatus.ABSTAIN, capabilities=capabilities(), search=stats,
                                abstention=Abstention(reason_code="BUDGET_EXHAUSTED",
                                                      message=f"time budget reached during {stage} before any plan could "
                                                              "be evaluated; retry with a larger budget_ms or a narrower scope",
                                                      missing_capabilities=["crew_legality", "pax_connections", "maintenance"],
                                                      details={"stage": stage, "holdout_scenarios": S_HOLD,
                                                               "search_scenarios": S}))

    if past(0.85):
        return exhausted("baseline_search_sample")
    # ------------------------------------------------------------------ candidate cycles per tail
    cyc_by_tail: dict[str, list[tuple[int, int]]] = {}
    if ActionType.CANCEL_CYCLE in allowed:
        for t, ch in st.chains.items():
            for p in range(len(ch) - 1):
                a, b = int(ch[p]), int(ch[p + 1])
                ga, gb = legs[lid[a]], legs[lid[b]]
                if not (ga.origin == gb.destination and ga.destination == gb.origin and ga.origin != ga.destination):
                    continue
                if not (in_scope(ga) and gb.status == LegStatus.SCHEDULED):
                    continue
                gen["CANCEL_CYCLE"] += 1
                if ga.leg_id in excluded or gb.leg_id in excluded:
                    reject("CANCEL_CYCLE:EXCLUDED_BY_CONTROLLER")
                    continue
                if a in mand_plan.cancel or b in mand_plan.cancel:
                    reject("CANCEL_CYCLE:ALREADY_MANDATORY")
                    continue
                if any(g.tail_provenance == TailProvenance.INFERRED and (g.tail_confidence or 0.0) < recon_threshold
                       for g in (ga, gb)):
                    reject("CANCEL_CYCLE:TAIL_INFERENCE_BELOW_THRESHOLD")
                    continue
                cyc_by_tail.setdefault(t, []).append((a, b))
    allc = [(t, c) for t, cs in cyc_by_tail.items() for c in cs]
    if len(allc) > QUOTA:
        allc.sort(key=lambda tc: (-float(base_tail[tc[0]].mean()) if tc[0] in base_tail else 0.0, tc[0], tc[1]))
        reject("CANCEL_CYCLE:QUOTA", len(allc) - QUOTA)
        keep = set(allc[:QUOTA])
        cyc_by_tail = {t: [c for c in cs if (t, c) in keep] for t, cs in cyc_by_tail.items()}
        cyc_by_tail = {t: cs for t, cs in cyc_by_tail.items() if cs}
    # ------------------------------------------------------------------ exact per-tail evaluation (batched)
    tails_eval = sorted(set(cyc_by_tail) | set(mand_plan.touched))
    opts: dict[str, dict[frozenset, np.ndarray]] = {}
    batch_chains, batch_holds, batch_keys = [], [], []
    for t in tails_eval:
        base_ch = np.asarray(mand_plan.chains.get(t, st.chains.get(t, [])), dtype=int)
        cs = cyc_by_tail.get(t, [])
        subsets: list[tuple] = [()]
        for k in range(1, min(MAX_PER_TAIL, len(cs)) + 1):
            for comb in itertools.combinations(cs, k):
                flat = [x for c in comb for x in c]
                if len(set(flat)) == len(flat):
                    subsets.append(comb)
        for comb in subsets:
            rm = {x for c in comb for x in c}
            ch = np.array([i for i in base_ch if int(i) not in rm], dtype=int)
            batch_chains.append(ch)
            batch_holds.append({int(i): mand_plan.hold[int(i)] for i in ch if int(i) in mand_plan.hold})
            batch_keys.append((t, frozenset(comb)))
    mark("candidates")
    # chunked so the cooperative deadline is checked between chunks (chains are simulated independently on the same common
    # random numbers, so chunking does not change any result); a chunk is started only if the slowest one so far fits
    n_eval, chunk_est = 0, 0.0
    step = max(1, -(-len(batch_chains) // EVAL_CHUNKS))
    for c0 in range(0, len(batch_chains), step):
        if past(0.85, chunk_est):
            return exhausted("per_tail_evaluation", n_eval=n_eval)
        t0 = time.perf_counter()
        sl = slice(c0, c0 + step)
        for (t, comb), r in zip(batch_keys[sl], run_chains(prep, batch_chains[sl], batch_holds[sl], U, mode), strict=True):
            opts.setdefault(t, {})[comb] = cost.chain_cost(r.legs, r.dep) - base_tail.get(t, np.zeros(S))
        n_eval += len(batch_keys[sl])
        chunk_est = max(chunk_est, time.perf_counter() - t0)
    mark("per_tail_evaluation")
    # mandatory actions on loose legs (no tail chain)
    loose_mand = np.zeros(S)
    if mand_plan.cancel or mand_plan.hold:
        loose_m = _loose_dep(ctx, mand_plan, in_chain, U)
        for i, d in loose.items():
            loose_mand += (cost.loose_cost(i, loose_m[i]) if i in loose_m else 0.0) - cost.loose_cost(i, d)
    mand_ids = [lid[i] for i in sorted(mand_plan.cancel)]
    if past(0.85):  # checked before the hold-out worker starts, so nothing is left running
        return exhausted("mandatory_loose_legs", n_eval=n_eval)

    def objective(choice: dict[str, frozenset]) -> tuple[np.ndarray, list[str], dict]:
        d = base_total + loose_mand
        cancelled = list(mand_ids)
        for t in tails_eval:
            comb = choice.get(t, frozenset())
            d = d + opts[t][comb]
            cancelled += [lid[x] for c in sorted(comb) for x in c]
        cc = cost.cancel(cancelled)
        return d + cc["total"], cancelled, cc

    def key_of(ch):
        return tuple(sorted((t, tuple(sorted(c))) for t, c in ch.items() if c))

    # hold-out do-nothing results (all tails; needed for absolute objective values) are cached per snapshot
    U_h = scenario_uniforms(st.n, S_HOLD, req.seed + HOLD_SEED_OFFSET)
    hold = _LazyBase(ctx, U_h, ("holdout", req.seed + HOLD_SEED_OFFSET, S_HOLD, mode))
    U_x = tail_stress(U_h)  # same draws, severe tail inflated (only touched tails are ever simulated under it)
    hold_x = _LazyBase(ctx, U_x, ("holdout-tailstress", req.seed + HOLD_SEED_OFFSET, S_HOLD, TAIL_STRESS_FACTOR, mode))
    U_r = tail_relief(U_h)  # same draws, severe tail deflated
    hold_r = _LazyBase(ctx, U_r, ("holdout-tailrelief", req.seed + HOLD_SEED_OFFSET, S_HOLD, TAIL_STRESS_FACTOR, mode))
    stresses = {"inflated": (U_x, hold_x), "deflated": (U_r, hold_r)}
    mand_ds: dict = {}
    # the full-network hold-out baseline runs in a background thread while the beam searches (LightGBM releases the
    # GIL; 4 model threads + this thread, within the agreed CPU bounds); it is cached on the context either way
    th, stop = None, threading.Event()
    if not hold.complete:
        th = threading.Thread(target=hold.full, args=(stop,), name="holdout-baseline", daemon=True)
        th.start()
    # ------------------------------------------------------------------ beam search (anytime)
    timed_out = False
    width = max(8, 3 * req.max_plans)
    order = sorted([t for t in tails_eval if len(opts.get(t, {})) > 1],
                   key=lambda t: (min(float(v.mean()) for v in opts[t].values()), t))
    # ranking uses means only (the objective is linear in the scenario draws): a state carries its expected delay part
    # and its cancelled legs; the route-coupled cancellation term is recomputed exactly for every state.
    optm = {tt: {c: float(v.mean()) for c, v in opts[tt].items()} for tt in tails_eval}
    dm0 = float((base_total + loose_mand).mean()) + sum(optm[tt][frozenset()] for tt in tails_eval)
    start = {tt: frozenset() for tt in tails_eval}
    beam = [(dm0 + cost.cancel(mand_ids)["total"], key_of(start), start, dm0, tuple(mand_ids))]
    depth = 0
    seen_states = 1
    deadline = t_start + 0.85 * budget_s
    for t in order:
        if time.perf_counter() > deadline:
            timed_out = True
            break
        nxt = {}
        for _v, _k, ch, dm, canc in beam:
            for comb in opts[t]:
                c2 = dict(ch)
                c2[t] = comb
                k = key_of(c2)
                if k not in nxt:
                    dm2 = dm - optm[t][ch[t]] + optm[t][comb]
                    canc2 = canc + tuple(lid[x] for c in sorted(comb) for x in c)
                    nxt[k] = (dm2 + cost.cancel(list(canc2))["total"], k, c2, dm2, canc2)
                    seen_states += 1
        beam = sorted(nxt.values(), key=lambda x: (x[0], x[1]))[:width]
        depth += 1
    beam = [(v, k, ch) for v, k, ch, _dm, _c in beam]
    mark("beam_search")
    # ------------------------------------------------------------------ hold-out evaluation, verification, selection
    # The beam ranks on the search scenarios U; every finalist is then judged on FRESH hold-out scenarios (different
    # seed, S_HOLD draws) so the reported improvement is not the winner's curse of the search sample.
    holdout_ready = True
    if th is not None:
        # stop at 0.90 of the budget: a stopped worker finishes its current chunk (1/32 of the network) before joining
        th.join(timeout=max(0.0, t_start + 0.90 * budget_s - time.perf_counter()))
        if th.is_alive():  # stop between chunks and wait, so nothing keeps computing after this call returns
            stop.set()
            th.join()
        holdout_ready = hold.complete
    mark("holdout_baseline_wait")
    if not holdout_ready or (req.mandatory_actions and past(0.98, 0.05 * budget_s)):
        timed_out = True  # cannot evaluate finalists on the hold-out draws in time: no unverified output
        beam = []
    mand_dh = (evaluate_delta(ctx, mand_plan, U_h, cost, hold)[0] if req.mandatory_actions and beam
               else np.zeros(S_HOLD))
    base_h = None
    plans: list[RecoveryPlan] = []
    n_failed = noise_rej = nosearch_rej = stress_rej = 0
    abandoned = False  # a finalist was left unjudged because the deadline stopped the loop

    base_obj = None
    fin_est, t_fin = 0.05 * budget_s, None
    seen_sets = set()
    diag: list[dict] = []
    for _v, _k, ch in beam:
        if len(plans) >= req.max_plans:
            break
        if t_fin is not None:  # duration of the previous finalist, whichever way it ended
            fin_est = max(fin_est, time.perf_counter() - t_fin)
        # a finalist (hold-out delta + full-network baseline once + reference verification) is only started if the
        # slowest one so far (or 5% of the budget before the first) still fits before 0.98 of the budget
        if time.perf_counter() + fin_est - t_start > 0.98 * budget_s:
            timed_out = abandoned = True
            break
        t_fin = time.perf_counter()
        tot, cancelled, _cc = objective(ch)
        added = [(t, a, b) for t in sorted(ch) for a, b in sorted(ch[t])]
        if not added and not req.mandatory_actions:
            continue
        sig = frozenset(cancelled)
        if sig in seen_sets:
            continue
        seen_sets.add(sig)
        actions = list(req.mandatory_actions)
        for t, a, b in added:
            actions.append(Action(action_type=ActionType.CANCEL_CYCLE, leg_ids=[lid[a], lid[b]], tail_ids=[t],
                                  rationale=f"same-tail round trip of {t}; frees the aircraft to absorb downstream delay"))
        try:
            plan_r = resolve(ctx, actions)
        except CoreInputError:
            n_failed += 1
            continue
        search_imp = float((base_total - tot).mean())
        if added and not req.mandatory_actions and search_imp <= 0:
            nosearch_rej += 1
            continue
        # ST-03: within a finalist, every expensive stage (hold-out, two stress runs, reference verification) is started
        # only if a stage of the same expected length still fits before 0.98 of the budget; otherwise the finalist is
        # abandoned unverified (never reported) and the search stops
        stage_est = max(fin_est / 4.0, 0.0125 * budget_s)
        if past(0.98, stage_est):
            timed_out = abandoned = True
            break
        dh, dtdel_h = evaluate_delta(ctx, plan_r, U_h, cost, hold)
        d_added = mand_dh - dh  # contribution of the search-added cycles, paired on hold-out draws
        se = float(d_added.std(ddof=1) / np.sqrt(S_HOLD))
        if added and not (d_added.mean() > 0 and d_added.mean() > 2 * se):
            noise_rej += 1
            diag.append({"legs_cancelled": len(cancelled), "search_improvement": round(search_imp, 3),
                         "holdout_improvement_vs_mandatory": round(float(d_added.mean()), 3), "holdout_se": round(se, 3)})
            continue
        # robustness to unreliable tail uncertainty (E-CORE-09): the search-added cycles must ALSO beat the
        # mandatory-only plan by > 2 paired SE when the severe-delay tail of every residual draw is inflated
        x_imp = x_se = None
        stress_res: dict = {}
        if added:
            failed = None
            for sname, (U_s, hold_s) in stresses.items():
                if past(0.98, stage_est):
                    failed = "BUDGET"
                    break
                if sname not in mand_ds:
                    mand_ds[sname] = (evaluate_delta(ctx, mand_plan, U_s, cost, hold_s)[0] if req.mandatory_actions
                                      else np.zeros(S_HOLD))
                ds_added = mand_ds[sname] - evaluate_delta(ctx, plan_r, U_s, cost, hold_s)[0]
                s_imp, s_se = float(ds_added.mean()), float(ds_added.std(ddof=1) / np.sqrt(S_HOLD))
                stress_res[sname] = (s_imp, s_se)
                if not (s_imp > 0 and s_imp > 2 * s_se):
                    failed = sname
                    break
            if failed == "BUDGET":
                timed_out = abandoned = True
                break
            if failed:
                stress_rej += 1
                diag.append({"legs_cancelled": len(cancelled), "search_improvement": round(search_imp, 3),
                             "holdout_improvement_vs_mandatory": round(float(d_added.mean()), 3), "holdout_se": round(se, 3),
                             "tail_stress_failed": failed,
                             **{f"tail_{k}_improvement": round(v[0], 3) for k, v in stress_res.items()},
                             **{f"tail_{k}_se": round(v[1], 3) for k, v in stress_res.items()}})
                continue
            x_imp, x_se = min(stress_res.values())
        if base_h is None:  # full-network hold-out baseline, once, only now that a plan survived the noise test
            base_res_h = hold.full()
            base_h, base_tdel_h = evaluate(ctx, empty, U_h, cost, base_res_h)
            base_obj = float(base_h.mean())
        tot_h, tdel_h = base_h + dh, base_tdel_h + dtdel_h
        if past(0.98, stage_est):
            timed_out = abandoned = True
            break
        rep, rec_obj, n_over = verify(ctx, req, actions, U, U_h, float(tot.mean()), float(tot_h.mean()), excluded, in_scope,
                                      DP, CP, mode, base_res, base_res_h)
        if not rep.passed:
            n_failed += 1
            continue
        cc = cost.cancel(cancelled)
        comps = [CostComponent(term_id="delay_terms",
                               label=f"expected delay cost of not-yet-departed legs ({S_HOLD} hold-out scenarios)",
                               value=float(tot_h.mean() - cc["total"]), semantic_status=SemanticStatus.CONFIGURED_INTERPRETATION,
                               detail={"delay_measure": "departure delay", "trigger": DP.trigger}),
                 CostComponent(term_id="cancel_route_base", label="route base cost with frequent-route reduction",
                               value=float(cc["route_base"]), semantic_status=SemanticStatus.CONFIGURED_INTERPRETATION,
                               detail={"legs_by_route": {str(k): v for k, v in cc.get("legs_by_route", {}).items()}}),
                 CostComponent(term_id="cancel_load_factor", label="fully-booked cancellation x load factor",
                               value=float(cc["load_factor"]), semantic_status=SemanticStatus.CONFIGURED_INTERPRETATION,
                               detail={"imputed_load_factor_legs": sorted(set(cancelled) & cost.lf_filled)})]
        if cc.get("cancel_close_to_now"):
            comps.append(CostComponent(term_id="cancel_close_to_now", label="close-to-departure cancellation term",
                                       value=float(cc["cancel_close_to_now"]),
                                       semantic_status=SemanticStatus.CONFIGURED_INTERPRETATION))
        inferred = sorted({x for a in actions[len(req.mandatory_actions):] for x in a.leg_ids
                           if legs[x].tail_provenance == TailProvenance.INFERRED})
        cons = [ConstraintEvaluation(constraint_id="aircraft_continuity", status=ConstraintStatus.SATISFIED,
                                     basis=ConstraintBasis.STRUCTURAL,
                                     detail="same-tail round trips only; verified on full re-simulation"
                                            + ("; CONDITIONAL on inferred tails (see inferred_rotation)" if inferred else ""))]
        if inferred:
            pr = pair_reliability or {}
            confs = ", ".join(f"{x}:{legs[x].tail_confidence:.2f}" for x in inferred if legs[x].tail_confidence is not None)
            meas = (f"{pr['correct_share']:.3f} of {pr['n_pairs']} candidate pairs truly consecutive on one aircraft "
                    f"({pr.get('experiment', '')})" if pr.get("correct_share") is not None else "NOT measured")
            cons.append(ConstraintEvaluation(
                constraint_id="inferred_rotation", status=ConstraintStatus.UNKNOWN, basis=ConstraintBasis.EMPIRICAL,
                leg_ids=inferred,
                detail=f"round trip rests on decision-time tail inference r2_sweep_v1 (confidence {confs}); "
                       f"measured pair reliability: {meas}"))
        if DP.max_delay_min is not None:
            cons.append(ConstraintEvaluation(
                constraint_id="max_delay_policy", status=ConstraintStatus.VIOLATED if n_over else ConstraintStatus.SATISFIED,
                basis=ConstraintBasis.CONFIGURED_POLICY,
                detail=f"{n_over} legs above the configured max delay (deterministic run); policy semantics unverified; "
                       "reported, never enforced by cancelling"))
        cons += unknown_constraints(cancellation_only=all(a.action_type in (ActionType.CANCEL_CYCLE, ActionType.CANCEL_LEG)
                                                          for a in actions))
        imp = float(base_h.mean() - tot_h.mean())
        se_b = float((base_h - tot_h).std(ddof=1) / np.sqrt(S_HOLD))
        expl = (f"hold-out improvement {imp:.1f} solver units (paired SE {se_b:.1f}, {S_HOLD} fresh scenarios) vs do-nothing"
                + (f"; search-added cycles vs mandatory-only {float(d_added.mean()):.1f} (SE {se:.1f})"
                   if req.mandatory_actions and added else "")
                + ("; mandatory actions only (controller-imposed, not a recommendation)" if not added else "")
                + (f"; with the severe tail inflated/deflated {TAIL_STRESS_FACTOR:g}x the search-added cycles still gain "
                   f"at least {x_imp:.1f} (SE {x_se:.1f})" if x_imp is not None else "")
                + ("; rests on INFERRED tails" if inferred else "")
                + "; the delay-vs-cancel trade-off rests on UNVERIFIED cost semantics; experimental decision support")
        q = {"mean": float(tdel_h.mean()), "p10": float(np.quantile(tdel_h, 0.1)), "p50": float(np.quantile(tdel_h, 0.5)),
             "p90": float(np.quantile(tdel_h, 0.9))}
        plans.append(RecoveryPlan(
            rank=len(plans) + 1, actions=actions,
            objective=Objective(value=float(tot_h.mean()), interpretation_id=it.interpretation_id, components=comps,
                                recomputed_value=rec_obj,
                                explanation=f"{len(cancelled)} legs cancelled; expected objective over {S_HOLD} hold-out scenarios"),
            baseline_objective=Objective(value=base_obj, interpretation_id=it.interpretation_id,
                                         explanation="do nothing, same hold-out scenarios"),
            improvement=imp,
            scenario_stats=ScenarioStats(n_scenarios=S_HOLD, total_delay_minutes=q,
                                         method=f"residual inverse-CDF resampling, CRN hold-out seed {req.seed + HOLD_SEED_OFFSET} "
                                                f"(search used {S} draws, seed {req.seed})"),
            constraints=cons, verification=rep, authoritative=False, explanation=expl))
    # the kept finalists are ORDERED by the value they report (hold-out expected objective), so rank 1 never shows a
    # smaller improvement than rank 2/3; ties keep the search order (deterministic)
    mark("finalists")
    plans = [p.model_copy(update={"rank": i + 1})
             for i, p in enumerate(sorted(plans, key=lambda p: (p.objective.value, p.rank)))]
    rejected = dict(rej)
    if noise_rej:
        rejected["PLAN:NOT_BEYOND_NOISE_HOLDOUT"] = noise_rej
    if nosearch_rej:
        rejected["PLAN:NO_IMPROVEMENT_ON_SEARCH_SAMPLE"] = nosearch_rej
    if stress_rej:
        rejected["PLAN:NOT_ROBUST_TO_TAIL_STRESS"] = stress_rej
    if n_failed:
        rejected["PLAN:FAILED_VERIFICATION"] = n_failed
    stats = SearchStats(depth_reached=depth, scenarios_per_evaluation=S, candidates_generated=gen,
                        candidates_rejected=rejected, evaluations_completed=n_eval, distinct_plans_evaluated=seen_states,
                        wall_ms=round((time.perf_counter() - t_start) * 1000, 1), timed_out=timed_out,
                        budget_ms=req.budget_ms, stage_ms=stage_ms)
    if not plans:
        judged = noise_rej or nosearch_rej or stress_rej
        reason = ("ALL_FAILED_VERIFICATION" if n_failed and not judged else
                  "NO_CANDIDATES" if not cyc_by_tail and not req.mandatory_actions else
                  "BUDGET_EXHAUSTED" if timed_out and (abandoned or not judged) else "NO_IMPROVEMENT")
        msg = {"ALL_FAILED_VERIFICATION": "every candidate plan failed independent verification",
               "BUDGET_EXHAUSTED": (f"time budget used before every finalist could be judged ({noise_rej + nosearch_rej + stress_rej} "
                                    f"judged and rejected, at least one left unjudged; depth {depth} of {len(order)} tails); "
                                    "retry with a larger budget_ms or a narrower scope" if judged else
                                    f"time budget used before the search could evaluate a plan (depth {depth} of "
                                    f"{len(order)} tails); retry with a larger budget_ms or a narrower scope"),
               "NO_CANDIDATES": "no eligible same-tail round trip in scope",
               "NO_IMPROVEMENT": "no plan beats do-nothing beyond hold-out scenario noise and under severe-tail stress"}[reason]
        return RecoveryResponse(status=ResponseStatus.ABSTAIN, capabilities=capabilities(), search=stats,
                                abstention=Abstention(reason_code=reason, message=msg,
                                                      missing_capabilities=["crew_legality", "pax_connections", "maintenance"],
                                                      details={"baseline_objective_search": float(base_total.mean()),
                                                               "holdout_scenarios": S_HOLD,
                                                               "search_scenarios": S, "finalists_not_beyond_noise": diag[:5],
                                                               "finalist_abandoned_for_budget": abandoned}))
    return RecoveryResponse(status=ResponseStatus.OK, plans=plans, capabilities=capabilities(), search=stats)


def base_results(ctx: SnapshotContext, U: np.ndarray, key: tuple) -> dict:
    """Do-nothing chain results of EVERY tail under scenarios U (full simulation), cached on the context (read-only
    afterwards). Tails are independent in crew-agnostic mode, so a plan only changes the tails it touches."""
    res = ctx.cache.get(key)
    if res is None:
        t0 = time.perf_counter()
        res = run_plan(ctx, resolve(ctx, []), U, key[-1], incremental=False)
        ctx.cache[key] = res
        ctx.cache[(*key, "seconds")] = time.perf_counter() - t0
    return res


class _LazyBase:
    """Do-nothing chain results under U, simulated per tail on demand and cached on the context."""

    def __init__(self, ctx: SnapshotContext, U: np.ndarray, key: tuple):
        self.ctx, self.U, self.key, self.mode = ctx, U, key, key[-1]
        self.res: dict = ctx.cache.setdefault((*key, "partial"), {})

    @property
    def complete(self) -> bool:
        return len(self.res) == len(self.ctx.st.chains)

    def get(self, tails) -> dict:
        miss = sorted(t for t in tails if t not in self.res)
        if miss:
            chains = [np.asarray(self.ctx.st.chains[t]) for t in miss]
            for t, r in zip(miss, run_chains(self.ctx.prep, chains, [{} for _ in miss], self.U, self.mode), strict=True):
                self.res[t] = r
        return {t: self.res[t] for t in tails}

    def full(self, stop: threading.Event | None = None, chunks: int = 32) -> dict:
        """All tails; with `stop`, computed in chunks and abandoned between chunks once stop is set (no work is left
        running after the caller returns)."""
        tails = sorted(self.ctx.st.chains)
        step = max(1, -(-len(tails) // chunks))
        for k in range(0, len(tails), step):
            if stop is not None and stop.is_set():
                break
            self.get(tails[k:k + step])
        return {t: self.res[t] for t in tails if t in self.res}


def evaluate_delta(ctx: SnapshotContext, plan: Plan, U: np.ndarray, cost: _Costing, base: _LazyBase) -> tuple[np.ndarray, np.ndarray]:
    """(S,) change of the objective and of total ops-day departure delay vs do-nothing: only the plan's touched tails are
    simulated (untouched tails are identical under the same draws); loose legs and the cancellation term in full."""
    tails = sorted(plan.touched)
    S = U.shape[0]
    dobj, dtdel = np.zeros(S), np.zeros(S)
    ops = ~ctx.st.L.is_context.to_numpy()
    if tails:
        b = base.get(tails)
        new = _on_plan(ctx, plan, U, base.mode, {})
        for t in tails:
            for r, sgn in ((new[t], 1.0), (b[t], -1.0)):
                dobj += sgn * cost.chain_cost(r.legs, r.dep)
                if len(r.legs):
                    dtdel += sgn * np.maximum(r.dep[:, ops[r.legs]], 0).sum(axis=1)
    all_chain = {int(i) for ch in ctx.st.chains.values() for i in ch}
    empty = resolve(ctx, [])
    for pl, sgn in ((plan, 1.0), (empty, -1.0)):
        for i, d in _loose_dep(ctx, pl, all_chain, U).items():
            dobj += sgn * cost.loose_cost(i, d)
            if ops[i]:
                dtdel += sgn * np.maximum(np.asarray(d, float), 0)
    dobj += cost.cancel([ctx.st.L.leg_id.iat[i] for i in sorted(plan.cancel)])["total"]
    return dobj, dtdel


def _on_plan(ctx: SnapshotContext, plan: Plan, U: np.ndarray, mode: str, base_res: dict) -> dict:
    """Chain results under the plan: touched tails re-simulated now, untouched tails from the do-nothing results."""
    res = dict(base_res)
    tails = sorted(plan.touched)
    if tails:
        chains = [plan.chains[t] for t in tails]
        holds = [{int(i): plan.hold[int(i)] for i in ch if int(i) in plan.hold} for ch in chains]
        for t, r in zip(tails, run_chains(ctx.prep, chains, holds, U, mode), strict=True):
            res[t] = r
    return res


def evaluate(ctx: SnapshotContext, plan: Plan, U: np.ndarray, cost: _Costing, base_res: dict) -> tuple[np.ndarray, np.ndarray]:
    """(S,) objective and (S,) total ops-day departure delay of a resolved plan (vectorised path)."""
    res = _on_plan(ctx, plan, U, ctx.mode, base_res)
    in_chain = {int(i) for r in res.values() for i in r.legs}
    loose = _loose_dep(ctx, plan, in_chain, U)
    S = U.shape[0]
    tot, tdel = np.zeros(S), np.zeros(S)
    ops = ~ctx.st.L.is_context.to_numpy()
    for r in res.values():
        tot += cost.chain_cost(r.legs, r.dep)
        if len(r.legs):
            tdel += np.maximum(r.dep[:, ops[r.legs]], 0).sum(axis=1)
    for i, d in loose.items():
        tot += cost.loose_cost(i, d)
        if ops[i]:
            tdel += np.maximum(np.asarray(d, float), 0)
    tot += cost.cancel([ctx.st.L.leg_id.iat[i] for i in sorted(plan.cancel)])["total"]
    return tot, tdel


def _ref_cost(P: DelayParams, d: np.ndarray, is_int: bool, origin: str, svc) -> np.ndarray:
    """Reference delay cost of ONE leg over S draws, written independently of costs.delay (verification only)."""
    d = np.asarray(d, float)
    rate = P.pm_int if is_int else P.pm_dom
    if P.trigger == "gt_otp_threshold":
        fires = d > P.otp_thr
    elif P.trigger == "gt0":
        fires = d > 0
    else:
        fires = np.zeros(d.shape, bool)
    otp_leg = origin in P.otp_stations and svc is not None and str(svc) in P.otp_svc
    return np.where(fires, P.base, 0.0) + rate * np.clip(d, 0.0, None) + np.where((d > P.otp_thr) & otp_leg, P.otp_break, 0.0)


def _ref_objective(ctx: SnapshotContext, plan: Plan, U: np.ndarray, DP: DelayParams, CP: CancelParams, mode: str,
                   base_res: dict) -> float:
    """Reference objective: the plan's touched tails re-simulated here (own run_chains call), untouched tails from the
    full do-nothing simulation; per-leg loop using only the snapshot's own leg records (not the search's cost arrays);
    cancellation term via the allocator's verifier with leg info rebuilt here."""
    s = ctx.snapshot
    by_row = {ctx.st.leg_index[g.leg_id]: g for g in s.legs}
    res = _on_plan(ctx, plan, U, mode, base_res)
    in_chain = {int(i) for r in res.values() for i in r.legs}
    loose = _loose_dep(ctx, plan, in_chain, U)
    S = U.shape[0]
    tot = np.zeros(S)

    def counts(g) -> bool:
        return g.ops_date == s.ops_date and g.status == LegStatus.SCHEDULED

    for r in res.values():
        for p, i in enumerate(r.legs):
            g = by_row[int(i)]
            if counts(g):
                tot += _ref_cost(DP, r.dep[:, p], g.is_international, g.origin, g.service_type)
    for i, d in loose.items():
        g = by_row[int(i)]
        if counts(g):
            tot += _ref_cost(DP, np.broadcast_to(np.asarray(d, float), (S,)), g.is_international, g.origin, g.service_type)
    canc = [by_row[i].leg_id for i in sorted(plan.cancel)]
    if canc:
        known = [g.pax_booked / g.seats for g in s.legs if g.pax_booked is not None and g.seats]
        fill = float(np.median(known)) if known else 0.0
        info = {}
        for x in canc:
            g = by_row[ctx.st.leg_index[x]]
            info[x] = {"route": route_key(g),
                       "lf": g.pax_booked / g.seats if (g.pax_booked is not None and g.seats) else fill,
                       "minutes_to_std": (g.std_utc - s.as_of_utc).total_seconds() / 60.0}
        tot += recompute_cancel_objective(canc, info, routes_from_snapshot(s), CP)["total"]
    return float(tot.mean())


def verify(ctx: SnapshotContext, req: RecoveryRequest, actions: list[Action], U: np.ndarray, U_h: np.ndarray,
           claimed_search: float, claimed_holdout: float, excluded: set[str], in_scope, DP: DelayParams, CP: CancelParams,
           mode: str, base_res: dict, base_res_h: dict) -> tuple[VerificationReport, float | None, int]:
    """Independent check: actions resolved from scratch, structural checks, and the objective recomputed by the
    reference path (_ref_objective) on BOTH the search scenarios (catches search bookkeeping errors) and the hold-out
    scenarios (catches evaluation errors)."""
    checks: list[VerificationCheck] = []
    legs = {g.leg_id: g for g in req.snapshot.legs}

    def ck(cid, ok, detail=""):
        checks.append(VerificationCheck(check_id=cid, passed=bool(ok), detail=detail))

    nm = len(req.mandatory_actions)
    ids = [x for a in actions for x in a.leg_ids if a.action_type in (ActionType.CANCEL_CYCLE, ActionType.CANCEL_LEG)]
    ck("no_duplicate_legs", len(ids) == len(set(ids)))
    ck("legs_scheduled_after_as_of", all(legs[x].status == LegStatus.SCHEDULED and legs[x].std_utc > req.snapshot.as_of_utc
                                         for x in ids))
    ck("no_excluded_leg", not (set(ids) & excluded))
    ck("search_actions_in_scope", all(in_scope(legs[x]) for a in actions[nm:] for x in a.leg_ids[:1]))
    ck("search_actions_are_round_trips", all(
        len(a.leg_ids) == 2 and legs[a.leg_ids[0]].origin == legs[a.leg_ids[1]].destination
        and legs[a.leg_ids[0]].destination == legs[a.leg_ids[1]].origin for a in actions[nm:]))
    ck("mandatory_included", actions[:nm] == list(req.mandatory_actions))
    unk = [c.constraint_id for c in unknown_constraints() if c.status == ConstraintStatus.UNKNOWN]
    try:
        plan = resolve(ctx, actions)
    except CoreInputError as e:
        ck("actions_resolve", False, e.message)
        return VerificationReport(passed=False, checks=checks, feasibility_scope=FeasibilityScope.SUPPORTED_CONSTRAINTS_ONLY,
                                  unknown_constraints=unk), None, 0
    prep = ctx.prep
    breaks = [(j, i) for j, i in plan.new_adjacency if prep.arr_st[j] != prep.dep_st[i]]
    ck("aircraft_continuity", not breaks, f"{len(breaks)} new discontinuities")
    tail_of = {int(i): tt for tt, ch in ctx.st.chains.items() for i in ch}
    acted = {tail_of[ctx.st.leg_index[x]] for a in actions for x in a.leg_ids if ctx.st.leg_index[x] in tail_of}
    ck("touched_tails_cover_actions", acted <= set(plan.touched),
       "tails not re-simulated: " + ",".join(sorted(acted - set(plan.touched))))
    rs = _ref_objective(ctx, plan, U, DP, CP, mode, base_res)
    ck("objective_recomputed_search", abs(rs - claimed_search) <= 1e-6 * max(1.0, abs(claimed_search)),
       f"search {claimed_search:.6f} vs reference {rs:.6f}")
    rh = _ref_objective(ctx, plan, U_h, DP, CP, mode, base_res_h)
    ck("objective_recomputed_holdout", abs(rh - claimed_holdout) <= 1e-6 * max(1.0, abs(claimed_holdout)),
       f"hold-out {claimed_holdout:.6f} vs reference {rh:.6f}")
    n_over = 0
    if DP.max_delay_min is not None:
        future = (~ctx.st.L.is_context.to_numpy()) & np.isnan(prep.obs_dep)
        for r in run_plan(ctx, plan, None, mode, incremental=False).values():
            if len(r.legs):
                n_over += int((r.dep[0, future[r.legs]] > DP.max_delay_min).sum())
    rep = VerificationReport(passed=all(c.passed for c in checks), checks=checks,
                             feasibility_scope=FeasibilityScope.SUPPORTED_CONSTRAINTS_ONLY, unknown_constraints=unk,
                             recomputed_objective=rh)
    return rep, rh, n_over
