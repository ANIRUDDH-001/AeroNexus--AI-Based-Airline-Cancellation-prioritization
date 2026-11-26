"""Forecast service (CONTRACT §3, §4, §8): per-leg decision-time forecasts from a SnapshotContext.

Horizon per leg (from the deterministic propagation of the snapshot as given):
    H2   own ATD observed (DEPARTED/ARRIVED): dep = observed; arr = observed ATA or dep + trailing route block deviation
    H1   tail-chain leg whose incoming leg's ATA is observed (recursion depth 0): D3c hybrid
    H1R  tail-chain leg whose incoming arrival is itself predicted (depth k >= 1): D3c hybrid on the predicted arrival
    H0   no usable incoming leg (no tail, chain head, unlinked, or depth > max_recursion_depth): D1 day-ahead model
The departure-delay forecast IS the total delay (no inherited delay is ever added on top of it). Intervals are split-
conformal (Mondrian depth x prediction bin) and MARGINAL per leg. validated_coverage = the smaller of the depth- and
prediction-bin-conditional coverages measured on F4 (disjoint from the F1-F3 calibration period) at level 0.8; an
interval whose measured coverage is < level - 0.10 is returned with valid=False (do not use for decisions).
Known limitation (disclosed on every interval): realised delays >= 60 min are under-covered (F4: D3c 0.55, D1 0.27).
Confidence is a CONFIGURED rule (not a probability): HIGH observed / H1 with known tail; MEDIUM H1R depth 1-2 or H0;
LOW deeper recursion, fallbacks, no history; INFERRED tails cap at MEDIUM (LOW if tail confidence < 0.9);
H0 legs touching a station with cancellations visible at the cutoff are capped at LOW (D-1, conservative).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from aeronexus_core.contracts.types import (
    Abstention,
    Confidence,
    CoreError,
    DelayDecomposition,
    ErrorCode,
    FallbackInfo,
    FeatureAvailability,
    ForecastRequest,
    ForecastResponse,
    Horizon,
    Interval,
    LegForecast,
    LegStatus,
    ResponseStatus,
    TailProvenance,
)
from aeronexus_core.engine import SnapshotContext, leg_positions, nan_to_none
from aeronexus_core.forecast.calibration import ResidualTable, depth_bin, group_keys, pred_bin
from aeronexus_core.forecast.features import H0_NUM, model_frame

CAL_METHOD = "split_conformal_mondrian(depth,pred_bin)"
SEVERE_NOTE = "interval under-covers severe delays: F4 coverage for realised delay >= 60 min is {v}"
SHIFT_NOTE = ("SEASONAL_SHIFT: calibration is season-dependent (E-CORE-03/09: calibrated Apr-Sep and applied Oct-Dec, 80% "
              "intervals covered 0.767 and severe-delay probability was under-predicted); intervals and probabilities are "
              "NOT authoritative for tail (severe-delay) decisions")
FRESH_DATA_NOTE = "validated retrospectively only: fresh-data (prospective) validation is required before operational use"
P60_THRESHOLD = 60.0


def p_gt60(tab: ResidualTable | None, pred: float, depth: int) -> tuple[float | None, bool | None, list[str]]:
    """P(dep delay > 60) and whether its serving cell passed E-CORE-09 (pre-registered E-057). No evidence => invalid."""
    if tab is None or pred is None or np.isnan(pred):
        return None, None, []
    p = float(tab.prob_exceed(np.array([pred]), np.array([depth]), P60_THRESHOLD)[0])
    rel = tab.meta.get("reliability", {}).get("p_gt60")
    cell = int(group_keys(np.array([depth]), np.array([pred]))[0])
    if not rel:
        return p, False, ["P(delay>60) reliability NOT evaluated for this calibration table: not valid for decisions"]
    valid = rel.get("valid_cells")
    if valid is not None and cell not in valid and cell in rel.get("evaluated_cells", [])             and cell not in rel.get("invalid_cells", []):
        return p, False, [f"P(delay>60) NOT VALIDATED in calibration cell {cell} ({rel.get('experiment')}: not RELIABLE on "
                          "every evaluation fold, inconclusive evidence): not valid for decisions"]
    if cell not in rel.get("evaluated_cells", []) or cell in rel.get("invalid_cells", []):
        f3 = rel.get("F3_overall", {})
        return p, False, [f"P(delay>60) MISCALIBRATED or unevaluated in calibration cell {cell} ({rel.get('experiment')}; "
                          f"overall F3 predicted {f3.get('mean_pred')} vs observed {f3.get('observed')}): not valid for "
                          "decisions"]
    return p, True, [f"P(delay>60) cell {cell} passed {rel.get('experiment')} on aggregate, but {rel.get('condition_note')}"]
_ORDER = [Confidence.LOW, Confidence.MEDIUM, Confidence.HIGH]


def _cap(c: Confidence, cap: Confidence) -> Confidence:
    return min(c, cap, key=_ORDER.index)


def gate_cell(tab: ResidualTable | None, pred: float, depth: int) -> dict | None:
    """Flagged prediction-time cell of this forecast, if the table carries a gate (E-CORE-03), else None.

    tab.meta["gate"] = {"inner_edges": [0, 10, ...], "period": str, "flagged": {"<depth*100+bin>": {"exceed_q90": .}}};
    bins are over [-inf, *inner_edges, inf]; cells are keyed by recursion depth (capped at 4) and the predicted-delay bin
    (prediction-time information only)."""
    gate = (tab.meta or {}).get("gate") if tab is not None else None
    if not gate or not gate.get("flagged"):
        return None
    edges = np.asarray([-np.inf, *gate["inner_edges"], np.inf], float)
    b = int(np.clip(np.searchsorted(edges, float(pred), side="right") - 1, 0, len(edges) - 2))
    d = min(int(depth), 4)
    hit = gate["flagged"].get(str(d * 100 + b))
    if hit is None:
        return None
    lo, hi = edges[b], edges[b + 1]
    return {"label": f"(depth {d}{'+' if d == 4 else ''}, predicted {lo:g}..{hi:g} min)",
            "exceed_q90": float(hit["exceed_q90"]), "period": gate.get("period", "the gate period")}


def _interval(tab: ResidualTable | None, pred: float, depth: int, level: float) -> tuple[Interval | None, list[str]]:
    if tab is None or pred is None or np.isnan(pred):
        return None, ["no calibrated interval (calibration table unavailable)"]
    lo, hi, src = tab.interval(np.array([pred]), np.array([depth]), level)
    v = tab.meta.get("validation_F4", {})
    lim = []
    vc = None
    if v and abs(float(v.get("level", 0)) - level) < 1e-9:
        cands = [v.get(f"coverage_depth{int(depth_bin(np.array([depth]))[0])}"),
                 v.get(f"coverage_predbin{int(pred_bin(np.array([pred]))[0])}")]
        cands = [float(c) for c in cands if c is not None]
        vc = min(cands) if cands else v.get("coverage")
    else:
        lim.append(f"interval level {level} not validated (validation exists at level {v.get('level')})")
    if v.get("coverage_y_ge60") is not None:
        lim.append(SEVERE_NOTE.format(v=round(float(v["coverage_y_ge60"]), 3)))
    lim += [SHIFT_NOTE, FRESH_DATA_NOTE]
    if int(src[0]) != 0:
        lim.append("interval from a pooled calibration group (fewer than 400 calibration residuals in its own group)")
    valid = vc is None or vc >= level - 0.10
    if not valid:
        lim.append(f"measured coverage {vc:.3f} far below nominal {level}: interval NOT valid for decisions")
    cell = gate_cell(tab, pred, depth)
    if cell is not None:
        valid = False
        lim.append(f"TAIL_GATE: calibration cell {cell['label']} exceeded its 90% upper quantile {cell['exceed_q90']:.2f} "
                   f"of the time on {cell['period']} (nominal 0.10): interval NOT valid for decisions")
    return Interval(level=level, lower=float(lo[0]), upper=float(hi[0]), method=CAL_METHOD,
                    calibration_version=f"{tab.model_id}:{tab.version}", validated_coverage=vc,
                    validated_period=tab.meta.get("validation_period"), marginal_only=True, valid=valid), lim


def forecast(req: ForecastRequest, ctx: SnapshotContext) -> ForecastResponse:
    s, st, prep, M = req.snapshot, ctx.st, ctx.prep, ctx.models
    L = st.L
    legs_by_id = {g.leg_id: g for g in s.legs}
    if req.leg_ids is not None:
        unknown = [x for x in req.leg_ids if x not in legs_by_id]
        if unknown:
            return ForecastResponse(status=ResponseStatus.INVALID_REQUEST,
                                    error=CoreError(code=ErrorCode.UNKNOWN_ENTITY, message="unknown leg ids",
                                                    details={"leg_ids": unknown[:50], "n": len(unknown)}))
        ids = list(dict.fromkeys(req.leg_ids))
    else:
        ids = [g.leg_id for g in s.legs if g.status not in (LegStatus.CANCELLED, LegStatus.ARRIVED)]
    pos = leg_positions(ctx.det)
    tab_chain = M.chain_table
    no_hist = ctx.hist is None
    tconf = np.ones(len(L))
    for g in s.legs:
        if g.tail_provenance == TailProvenance.INFERRED:
            tconf[st.leg_index[g.leg_id]] = g.tail_confidence if g.tail_confidence is not None else 0.0
    chain_min_conf: dict[int, float] = {}
    for _t, r in ctx.det.items():
        run = 1.0
        for i in r.legs:
            run = min(run, float(tconf[i]))
            chain_min_conf[int(i)] = run
    # D-1 (conservative, pending prospective validation): stations with cancellations already visible in the
    # decision-time snapshot. H0 has no same-day inputs, so its label is capped to LOW there. Derived only from the
    # snapshot itself (cutoff-masked), never from later outcomes; predictions and model selection are unchanged.
    disrupted = {x for g in s.legs if g.status == LegStatus.CANCELLED for x in (g.origin, g.destination)}
    h1_rows = []  # depth-0 H1 legs -> one batched classifier call
    for lid in ids:
        i = st.leg_index[lid]
        if i in pos:
            t, p = pos[i]
            r = ctx.det[t]
            if r.kind[p] == "h1" and r.depth[p] == 0 and np.isnan(prep.obs_dep[i]):
                h1_rows.append((i, float(r.arr[0, p - 1]), float(r.dep[0, p - 1]), float(prep.std[i] - prep.sta[r.legs[p - 1]]), p))
    p15_cls: dict[int, float] = {}
    if h1_rows and M.c15 is not None:
        F = L.iloc[[x[0] for x in h1_rows]].copy()
        F["inc_arr_delay"] = [x[1] for x in h1_rows]
        F["inc_dep_delay"] = [x[2] for x in h1_rows]
        F["sched_turn"] = [x[3] for x in h1_rows]
        seq = []
        for i, _a, _b, _c, p in h1_rows:
            t, _ = pos[i]
            days = prep.ops_day[ctx.det[t].legs[:p + 1]]
            seq.append(float((days == days[-1]).sum() - 1))
        F["leg_seq"] = seq
        raw = M.c15.predict(model_frame(F, "c15_h1", M.c15.categories), prep.threads)
        iso = M.c15.meta.get("isotonic")
        cal = np.interp(raw, iso["x"], iso["y"]) if iso else raw
        p15_cls = {x[0]: float(c) for x, c in zip(h1_rows, cal, strict=True)}
    out, abst = [], []
    for lid in ids:
        g = legs_by_id[lid]
        i = st.leg_index[lid]
        if g.status == LegStatus.CANCELLED:
            abst.append(Abstention(reason_code="LEG_CANCELLED", message=f"{lid} is cancelled at the snapshot",
                                   details={"leg_id": lid}))
            continue
        lim = list(ctx.notes)
        fa: dict[str, FeatureAvailability] = {c: (FeatureAvailability.MISSING if no_hist else FeatureAvailability.HISTORICAL)
                                              for c in H0_NUM if c.startswith("h_")}
        fa.update({c: FeatureAvailability.SCHEDULED for c in ("hour_ist", "dow", "month", "sched_block_min",
                                                               "dep_sched_day", "dep_sched_hour", "arr_sched_hour")})
        fb = FallbackInfo()
        blk = float(prep.blk[i])
        kind, depth, p, t = "none", 0, None, None
        if i in pos:
            t, p = pos[i]
            kind, depth = ctx.det[t].kind[p], int(ctx.det[t].depth[p])
        obs_dep = prep.obs_dep[i]
        if not np.isnan(obs_dep):  # -------------------------------------------------------------- H2
            if np.isnan(prep.obs_arr[i]):
                arr = float(obs_dep + blk)
                lim.append("arrival = observed departure delay + trailing route block deviation; no calibrated arrival interval")
            else:
                arr = nan_to_none(prep.obs_arr[i])
            fa["atd"] = FeatureAvailability.OBSERVED
            out.append(LegForecast(leg_id=lid, as_of_utc=s.as_of_utc, horizon=Horizon.H2, recursion_depth=0,
                                   model_id="observed", model_version="observed", expected_dep_delay=float(obs_dep),
                                   expected_arr_delay=arr, p_dep_delay_gt15=1.0 if obs_dep > 15 else 0.0,
                                   p_method="observed", feature_availability=fa, fallback=fb,
                                   confidence=Confidence.HIGH, limitations=lim))
            continue
        use_chain = kind == "h1"
        if use_chain and depth > req.max_recursion_depth:
            fb = FallbackInfo(used=True, from_model=M.chain_model_id, to_model="d1_lgb_l1",
                              reason=f"recursion depth {depth} > max_recursion_depth {req.max_recursion_depth}")
            use_chain = False
        if use_chain:  # ---------------------------------------------------------------------- H1 / H1R
            r = ctx.det[t]
            j = int(r.legs[p - 1])
            dep = float(r.dep[0, p])
            inc_arr = float(r.arr[0, p - 1])
            inh = float(r.inherited[0, p])
            res = float(r.residual[0, p])
            turn = float(prep.std[i] - prep.sta[j])
            hz = Horizon.H1 if depth == 0 else Horizon.H1R
            if not M.hybrid:
                fb = FallbackInfo(used=True, from_model="d3c_hybrid", to_model="phys_rule",
                                  reason="MODEL_UNAVAILABLE: " + M.unavailable.get("d3c_hybrid", "d3c_hybrid"))
            a = M.phys.a
            dec = DelayDecomposition(total=dep, inherited=inh,
                                     buffer_absorbed=max(0.0, max(inc_arr, 0.0) - (inh / a if a else 0.0)),
                                     baseline_offset=M.phys.c, residual_correction=res, primary=dep - inh,
                                     incoming_arrival_delay=inc_arr,
                                     incoming_provenance=FeatureAvailability.OBSERVED if depth == 0 else FeatureAvailability.PREDICTED,
                                     scheduled_turn_min=turn)
            iv, il = _interval(tab_chain, dep, depth, req.interval_level)
            lim += il
            p60, p60v, pl = p_gt60(tab_chain, dep, depth)
            lim += pl
            rot_av = FeatureAvailability.INFERRED if chain_min_conf.get(i, 1.0) < 1.0 else FeatureAvailability.SCHEDULED
            obs_or_pred = FeatureAvailability.OBSERVED if depth == 0 else FeatureAvailability.PREDICTED
            fa.update({"inc_arr_delay": obs_or_pred, "inc_dep_delay": obs_or_pred, "sched_turn": rot_av, "leg_seq": rot_av})
            if depth == 0 and i in p15_cls:
                p15, pm = p15_cls[i], "c15_h1_classifier+isotonic"
                fa.update({"stn_delay_2h_t1": FeatureAvailability.OBSERVED, "net_delay_2h_t1": FeatureAvailability.OBSERVED,
                           "prev_origin": rot_av})
            elif tab_chain is not None:
                p15 = float(tab_chain.prob_exceed(np.array([dep]), np.array([depth]))[0])
                pm = "calibrated_residual_probability(depth)"
                if depth == 0 and not fb.used:
                    fb = FallbackInfo(used=True, from_model="c15_h1", to_model="calibrated_residual_probability",
                                      reason="MODEL_UNAVAILABLE: c15_h1")
            else:
                p15, pm = None, None
            conf = Confidence.HIGH if depth == 0 else (Confidence.MEDIUM if depth <= 2 else Confidence.LOW)
            if fb.used or (iv is not None and not iv.valid):
                conf = _cap(conf, Confidence.MEDIUM)
            cmin = chain_min_conf.get(i, 1.0)
            if cmin < 1.0:
                conf = _cap(conf, Confidence.MEDIUM if cmin >= 0.9 else Confidence.LOW)
                lim.append(f"tail chain contains INFERRED assignments (min tail confidence {cmin:.2f}); "
                           "rotation features depend on reconstruction")
            if no_hist:
                conf = _cap(conf, Confidence.LOW)
            out.append(LegForecast(leg_id=lid, as_of_utc=s.as_of_utc, horizon=hz, recursion_depth=depth,
                                   model_id=M.chain_model_id,
                                   model_version=M.model_versions().get(M.chain_model_id, "unknown"),
                                   expected_dep_delay=dep, expected_arr_delay=dep + blk, p_dep_delay_gt15=p15, p_method=pm,
                                   p_dep_delay_gt60=p60, p_gt60_valid=p60v, dep_interval=iv, decomposition=dec, feature_availability=fa, fallback=fb,
                                   confidence=conf, valid=iv is None or iv.valid, limitations=lim))
            continue
        # ------------------------------------------------------------------------------------------ H0
        dep = float(prep.base_h0[i])
        src = str(prep.base_h0_source[i])
        # FA-03: H0 is a day-ahead forecast. It does not react to the disruption it may be used in; the confidence
        # label below is an evidence-availability rule (model loaded, history present), NOT a calibrated probability.
        # D-1: where cancellations are visible at the leg's origin/destination at the cutoff, the label is capped LOW.
        lim.append("DAY_AHEAD_ONLY: schedule and 28-day history only; same-day state (cancellations, observed delays, "
                   "inbound aircraft) is not an input, so this forecast does not change as the disruption develops")
        lim.append("CONFIDENCE_IS_EVIDENCE_LABEL: the confidence level reflects model and history availability, not "
                   "accuracy under the current disruption")
        if M.d1 is None:
            fb = FallbackInfo(used=True, from_model="d1_lgb_l1", to_model=src, reason="MODEL_UNAVAILABLE: d1_lgb_l1")
        if kind == "unlinked":
            lim.append("incoming leg of this tail does not connect (station or time discontinuity): H0 used")
        elif g.tail_id is None:
            lim.append("no tail assignment: tail-chain features unavailable (H0)")
        iv, il = _interval(M.cal_d1 if M.d1 is not None else None, dep, 0, req.interval_level)
        lim += il
        p60, p60v, pl = p_gt60(M.cal_d1 if M.d1 is not None else None, dep, 0)
        lim += pl
        hf = L.h_fl_p15.to_numpy(float)[i]
        hs = L.h_sh_p15.to_numpy(float)[i]
        if not np.isnan(hf):
            p15, pm = float(hf), "historical_flight_rate_28d"
        elif not np.isnan(hs):
            p15, pm = float(hs), "historical_station_hour_rate_28d"
        elif M.cal_d1 is not None and M.d1 is not None:
            p15, pm = float(M.cal_d1.prob_exceed(np.array([dep]), np.array([0]))[0]), "d1_calibrated_residual_probability"
        else:
            p15, pm = None, None
        conf = Confidence.MEDIUM if (M.d1 is not None and not no_hist) else Confidence.LOW
        if fb.used or (iv is not None and not iv.valid):
            conf = _cap(conf, Confidence.LOW)
        lim.append("HISTORICAL_BASELINE: schedule and prior-history baseline, not a disruption-aware forecast")
        if g.origin in disrupted or g.destination in disrupted:
            conf = _cap(conf, Confidence.LOW)
            lim.append("DISRUPTION_CONTEXT_UNAVAILABLE: cancellations are visible at this leg's origin or destination "
                       "at the decision time, but this baseline cannot use them; confidence capped at LOW")
        out.append(LegForecast(leg_id=lid, as_of_utc=s.as_of_utc, horizon=Horizon.H0, recursion_depth=0,
                               model_id="d1_lgb_l1" if M.d1 is not None else src,
                               model_version=M.model_versions().get("d1_lgb_l1", "history_fallback"),
                               expected_dep_delay=dep, expected_arr_delay=dep + blk, p_dep_delay_gt15=p15, p_method=pm,
                               p_dep_delay_gt60=p60, p_gt60_valid=p60v, dep_interval=iv, feature_availability=fa, fallback=fb, confidence=conf,
                               valid=iv is None or iv.valid, limitations=lim))
    return ForecastResponse(status=ResponseStatus.OK, forecasts=out, abstained=abst)


def frame_of(resp: ForecastResponse) -> pd.DataFrame:
    """Flat frame of a ForecastResponse (benchmarks / tests)."""
    return pd.DataFrame([{"leg_id": f.leg_id, "horizon": f.horizon.value, "depth": f.recursion_depth, "dep": f.expected_dep_delay,
                          "arr": f.expected_arr_delay, "p15": f.p_dep_delay_gt15, "confidence": f.confidence.value,
                          "lo": f.dep_interval.lower if f.dep_interval else np.nan,
                          "hi": f.dep_interval.upper if f.dep_interval else np.nan} for f in resp.forecasts])
