"""Aircraft (tail) reconstruction for decision-time snapshots: R2 sweep ("r2_sweep_v1").

Problem. In a decision-time snapshot most future legs have no tail (planned rotations, J#1, are not available). The
core infers a tail for SCHEDULED legs without one so that tail-chain (H1/H1R) forecasts and network simulation can be
used, and marks every such tail INFERRED with a confidence and ranked candidates.

Method (port of research R2_global, E-038, adapted to decision time):
* Prior per (leg, tail): pr = 0.05 + 0.6*[tail == line-prior tail] + 0.35*[tail == weekly tail]
    - line prior: the most common same-day predecessor (flight, origin) of this (flight, origin) over the trailing
      28 days (strictly earlier days); its tail TODAY (known, or inferred earlier in the sweep) if it departs earlier;
    - weekly prior: the tail that flew the same (flight, origin) 7 days earlier.
* Feasibility (structural, scheduled times): the tail's previous leg arrives at the leg's origin and its scheduled
  arrival + TURN_TOL <= STD; if the tail has a later leg, the leg ends at that leg's origin with STA + TURN_TOL <= its
  STD; aircraft family (first 2 chars of aircraft_type) compatible when both are known. TURN_TOL (20 min) is a
  matching tolerance taken from research, NOT a minimum-turn rule.
* Cost = -log(pr) + 0.002*min(slack, 600) (slack = time to the tail's next leg; 600 if none).
* Sweep: legs are processed in STD order in batches of BATCH_MIN minutes; each batch is a min-cost assignment
  (Hungarian) of legs to tails with an abstain option (cost 50), each tail at most once per batch; assigned legs extend
  the tail's rotation for later batches.
* Confidence = posterior of the assigned tail (softmax over the per-tail costs of the feasible tails) multiplied by
  the confidence of the tail's preceding leg (1 for ACTUAL_KNOWN), i.e. uncertainty compounds along inferred chains.

Reliability is MEASURED (experiment E-CORE-06, truth = operated tail, retrospective evaluation) and published with
the threshold in <root>/models/serving/reconstruction/<method>.json; without that file the response says so.
"""
from __future__ import annotations

import bisect
import json
import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import linear_sum_assignment

from aeronexus_core.contracts.types import (
    LegStatus,
    NetworkSnapshot,
    ReconstructionResponse,
    ResponseStatus,
    TailAssignment,
    TailProvenance,
)
from aeronexus_core.network.state import e0_utc

METHOD = "r2_sweep_v1"
TURN_TOL = 20.0
ABSTAIN_COST = 50.0
SLACK_CAP = 600.0
BATCH_MIN = 60.0
DEFAULT_THRESHOLD = 0.9


def fam(t) -> str | None:
    return str(t)[:2] if isinstance(t, str) and t else None


@dataclass
class RotationPriors:
    ops_date: date
    weekly: dict[tuple[str, str], str] = field(default_factory=dict)  # (flt, dep) -> tail flown 7 days earlier
    line: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)  # (flt, dep) -> usual predecessor
    n_history_legs: int = 0

    @classmethod
    def from_history(cls, H: pd.DataFrame | None, ops_date: date, window_days: int = 28) -> RotationPriors:
        """H: operated legs of strictly earlier days with columns date, flt, dep, reg, std_utc."""
        if H is None or len(H) == 0:
            return cls(ops_date)
        H = H[pd.to_datetime(H.date) < pd.Timestamp(ops_date)].sort_values(["reg", "std_utc"], kind="stable")
        d = pd.to_datetime(H.date)
        wk = H[d == pd.Timestamp(ops_date - timedelta(days=7))]
        weekly = dict(zip(zip(wk.flt.astype(str), wk.dep, strict=True), wk.reg.astype(str), strict=True))
        prev = H.groupby("reg")[["flt", "dep", "date"]].shift()
        same = prev.date.eq(H.date) & (d >= pd.Timestamp(ops_date - timedelta(days=window_days)))
        P = pd.DataFrame({"flt": H.flt.astype(str), "dep": H.dep, "pflt": prev.flt.astype(str), "pdep": prev.dep})[same]
        c = P.groupby(["flt", "dep", "pflt", "pdep"]).size().rename("n").reset_index()
        c = c.sort_values(["n", "pflt", "pdep"], ascending=[False, True, True], kind="stable").drop_duplicates(["flt", "dep"])
        line = {(r.flt, r.dep): (r.pflt, r.pdep) for r in c.itertuples()}
        return cls(ops_date, weekly, line, int(len(H)))


def load_method_card(root: Path | None) -> dict | None:
    if root is None:
        return None
    p = Path(root) / "models" / "serving" / "reconstruction" / f"{METHOD}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


@dataclass
class _Leg:
    i: int
    std: float
    sta: float
    o: str
    d: str
    conf: float  # confidence that the tail flies this leg (1 = known)


def reconstruct(s: NetworkSnapshot, priors: RotationPriors | None, threshold: float | None = None,
                card: dict | None = None, use_type: bool = True, batch_min: float = BATCH_MIN) -> ReconstructionResponse:
    thr = float(threshold if threshold is not None else (card or {}).get("threshold", DEFAULT_THRESHOLD))
    E0 = e0_utc(s.ops_date)
    legs = s.legs

    def m(t):
        return (t - E0).total_seconds() / 60.0

    rot: dict[str, list[_Leg]] = {}
    tail_types: dict[str, list[str]] = {}
    targets = []
    for i, g in enumerate(legs):
        if g.status == LegStatus.CANCELLED:
            continue
        if g.tail_id is not None:
            c = 1.0 if g.tail_provenance in (TailProvenance.ACTUAL_KNOWN, TailProvenance.PLANNED_PUBLISHED) \
                else float(g.tail_confidence if g.tail_confidence is not None else 0.0)
            rot.setdefault(g.tail_id, []).append(_Leg(i, m(g.std_utc), m(g.sta_utc), g.origin, g.destination, c))
            if g.aircraft_type:
                tail_types.setdefault(g.tail_id, []).append(g.aircraft_type)
        elif g.status == LegStatus.SCHEDULED:
            targets.append(i)
    for v in rot.values():
        v.sort(key=lambda x: (x.std, x.i))
    tail_fam = {t: fam(pd.Series(v).mode().iloc[0]) for t, v in tail_types.items() if v}
    by_station: dict[str, set[str]] = {}
    for t, v in rot.items():
        for x in v:
            by_station.setdefault(x.d, set()).add(t)
    today_key: dict[tuple[str, str], list[tuple[float, int]]] = {}
    for i, g in enumerate(legs):
        if g.ops_date == s.ops_date and g.status != LegStatus.CANCELLED:
            today_key.setdefault((str(g.flight_number), g.origin), []).append((m(g.std_utc), i))
    tail_of: dict[int, str] = {x.i: t for t, v in rot.items() for x in v}
    pri = priors or RotationPriors(s.ops_date)
    order = sorted(targets, key=lambda i: (m(legs[i].std_utc), legs[i].leg_id))
    out: dict[int, TailAssignment] = {}
    n_batches = 0
    pos = 0
    while pos < len(order):
        b0 = m(legs[order[pos]].std_utc)
        batch = []
        while pos < len(order) and m(legs[order[pos]].std_utc) < b0 + batch_min:
            batch.append(order[pos])
            pos += 1
        n_batches += 1
        rows = []  # (batch_pos, tail, cost, parent_conf)
        post: dict[int, dict[str, float]] = {}
        for bi, i in enumerate(batch):
            g = legs[i]
            u_std, u_sta = m(g.std_utc), m(g.sta_utc)
            u_fam = fam(g.aircraft_type) if use_type else None
            key = (str(g.flight_number), g.origin)
            pw = pri.weekly.get(key)
            pl = None
            pp = pri.line.get(key)
            if pp is not None:
                for t_std, j in today_key.get(pp, []):
                    if t_std < u_std and j in tail_of:
                        pl = tail_of[j]
            costs: dict[str, tuple[float, float]] = {}
            for t in sorted(by_station.get(g.origin, ())):
                if u_fam is not None and tail_fam.get(t) is not None and tail_fam[t] != u_fam:
                    continue
                v = rot[t]
                k = bisect.bisect_left([x.std for x in v], u_std)
                p = v[k - 1] if k > 0 else None
                n = v[k] if k < len(v) else None
                if p is None or p.d != g.origin or p.sta + TURN_TOL > u_std:
                    continue
                if n is not None and (n.o != g.destination or u_sta + TURN_TOL > n.std):
                    continue
                pr = 0.05 + 0.6 * (t == pl) + 0.35 * (t == pw)
                slack = (n.std - u_sta) if n is not None else SLACK_CAP
                costs[t] = (-math.log(pr) + 0.002 * min(slack, SLACK_CAP), p.conf)
            if costs:
                tt = sorted(costs, key=lambda t: (costs[t][0], t))
                c = np.array([costs[t][0] for t in tt])
                w = np.exp(-(c - c[0]))
                w /= w.sum()
                post[bi] = dict(zip(tt, w.tolist(), strict=True))
                for t in tt:
                    rows.append((bi, t, costs[t][0], costs[t][1]))
        assigned: dict[int, tuple[str, float]] = {}
        if rows:
            tails = sorted({r[1] for r in rows})
            ti = {t: k for k, t in enumerate(tails)}
            M = np.full((len(batch), len(tails) + len(batch)), 1e6)
            M[np.arange(len(batch)), len(tails) + np.arange(len(batch))] = ABSTAIN_COST
            parent = {}
            for bi, t, c, pc in rows:
                M[bi, ti[t]] = c
                parent[(bi, t)] = pc
            rr, cc = linear_sum_assignment(M)
            for a, b in zip(rr, cc, strict=True):
                if b < len(tails) and M[a, b] < 1e6:
                    t = tails[b]
                    assigned[int(a)] = (t, post[int(a)][t] * parent[(int(a), t)])
        for bi, i in enumerate(batch):
            g = legs[i]
            cands = sorted(post.get(bi, {}).items(), key=lambda kv: (-kv[1], kv[0]))[:3]
            cands = [(t, round(float(p), 6)) for t, p in cands]
            if bi in assigned:
                t, conf = assigned[bi]
                conf = float(min(max(conf, 0.0), 1.0))
                v = rot.setdefault(t, [])
                bisect.insort(v, _Leg(i, m(g.std_utc), m(g.sta_utc), g.origin, g.destination, conf),
                              key=lambda x: (x.std, x.i))
                by_station.setdefault(g.destination, set()).add(t)
                tail_of[i] = t
                ok = conf >= thr
                out[i] = TailAssignment(leg_id=g.leg_id, provenance=TailProvenance.INFERRED if ok else TailProvenance.UNASSIGNED,
                                        tail_id=t if ok else None, confidence=round(conf, 6), candidates=cands,
                                        abstained=not ok, method=METHOD)
            else:
                out[i] = TailAssignment(leg_id=g.leg_id, provenance=TailProvenance.UNASSIGNED, tail_id=None, confidence=None,
                                        candidates=cands, abstained=True, method=METHOD)
    n_ok = sum(1 for a in out.values() if not a.abstained)
    notes = [f"method {METHOD}: R2 priors (line predecessor 28 d, same flight 7 d earlier) + structural fit "
             f"(station continuity, scheduled times, match tolerance {TURN_TOL:.0f} min - not a minimum-turn rule)"
             + (", aircraft family where known" if use_type else "") + "; confidence compounds along inferred chains",
             f"targets {len(order)} (SCHEDULED legs without tail); at or above threshold {n_ok}; batches {n_batches}",
             f"history legs used for priors: {pri.n_history_legs}" + ("" if pri.n_history_legs else " (NO HISTORY: flat priors)"),
             "an inferred tail estimates the OPERATED aircraft; it is not a published plan (J#1 unavailable)"]
    if card:
        notes.append(f"measured reliability ({card.get('experiment')}, retrospective, truth = operated tail): "
                     + json.dumps(card.get("reliability_at_threshold", {}), sort_keys=True))
    else:
        notes.append("reliability of this method is NOT measured for this deployment (no method card): treat as low confidence")
    return ReconstructionResponse(status=ResponseStatus.OK, assignments=[out[i] for i in order], confidence_threshold=thr,
                                  notes=notes)
