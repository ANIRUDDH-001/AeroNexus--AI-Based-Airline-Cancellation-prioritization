"""Tail-chain propagation kernel (simulator core) — batched, incremental, no delay double counting.

Delay semantics (CONTRACT §4). For a leg i whose incoming leg j (same tail, previous operated leg) is known:
    phys_i  = a * max(0, arr_delay_j - (STD_i - STA_j - m)) + c          (inherited = phys_i - c)
    dep_i   = phys_i + residual_i(features incl. arr_delay_j, dep_delay_j, turn, leg_seq) [+ scenario noise]
    dep_i   = max(dep_i, hold_i)                                         (controller HOLD is a floor)
    arr_i   = dep_i + block_baseline_i                                   (trailing route mean block deviation)
The kernel output IS the total departure delay; inherited delay is a component of it and is never added again.
Observed actual times (<= as_of) override predictions. Chain heads (no linked incoming leg) use the H0 model.

Batching: all chains (x scenarios x candidate overlays) are evaluated layer by layer (k-th leg of every chain at
once), so one LightGBM call per layer serves the whole batch. Tails are independent in crew-agnostic mode with
capacities UNKNOWN, so an action only requires re-simulating the tails it touches (incremental evaluation).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from aeronexus_core.forecast.calibration import ResidualTable
from aeronexus_core.forecast.features import FEATURE_SETS
from aeronexus_core.forecast.registry import LoadedModel
from aeronexus_core.network.state import LINK_GAP_MIN, NetworkState

DYNAMIC = ("inc_arr_delay", "inc_dep_delay", "sched_turn", "leg_seq")


@dataclass
class PhysParams:
    m: float
    a: float
    c: float

    def inherited(self, inc_arr: np.ndarray, turn: np.ndarray) -> np.ndarray:
        return self.a * np.maximum(0.0, inc_arr - (turn - self.m))


@dataclass
class Overlay:
    """Decision overlay: leg indices cancelled by actions, and HOLD floors (minutes) per leg index."""

    cancel: frozenset[int] = frozenset()
    hold: dict[int, float] = field(default_factory=dict)


def _codes(values: np.ndarray, cats: list | None) -> np.ndarray:
    if not cats:
        return np.full(len(values), np.nan)
    lut = {c: float(i) for i, c in enumerate(cats)}
    return np.array([lut.get(v, np.nan) for v in values], dtype=float)


@dataclass
class Prepared:
    """Per-snapshot immutable arrays (built once, reused by every simulation of that snapshot)."""

    st: NetworkState
    phys: PhysParams | None
    resid: LoadedModel | None
    X: np.ndarray | None  # static D3c design matrix (n, n_feat) with categorical codes
    dyn_cols: dict[str, int]
    base_h0: np.ndarray  # H0 departure-delay prediction per leg
    base_h0_source: np.ndarray  # model id / fallback label per leg
    blk: np.ndarray
    obs_dep: np.ndarray
    obs_arr: np.ndarray
    std: np.ndarray
    sta: np.ndarray
    dep_st: np.ndarray
    arr_st: np.ndarray
    ops_day: np.ndarray
    noise: ResidualTable | None = None  # depth-0 residual table for scenario noise (D3c)
    noise_h0: ResidualTable | None = None
    threads: int = 4
    n_model_rows: int = 0  # instrumentation

    @classmethod
    def build(cls, st: NetworkState, phys: PhysParams | None, resid: LoadedModel | None, h0: LoadedModel | None,
              noise: ResidualTable | None = None, noise_h0: ResidualTable | None = None, threads: int = 4,
              global_median: float = 0.0) -> Prepared:
        L = st.L
        X, dyn = None, {}
        if resid is not None:
            num, cat = FEATURE_SETS["d3c_hybrid"]
            cols = []
            for c in num:
                if c in DYNAMIC:
                    dyn[c] = len(cols)
                    cols.append(np.full(len(L), np.nan))
                else:
                    cols.append(L[c].to_numpy(float))
            for c in cat:
                src = "ac_type" if c == "ac_type_assigned" else c
                cols.append(_codes(L[src].to_numpy(object), resid.categories.get(c)))
            X = np.column_stack(cols)
        base = np.full(len(L), np.nan)
        src = np.full(len(L), "global_median", dtype=object)
        if h0 is not None:
            from aeronexus_core.forecast.features import model_frame

            base = h0.predict(model_frame(L, "d1_lgb_l1", h0.categories), threads)
            src[:] = f"{h0.model_id}@{h0.version}"
        else:
            for c, lab in (("h_fl_mean", "hist_flight"), ("h_sh_mean", "hist_station_hour")):
                v = L[c].to_numpy(float)
                m = np.isnan(base) & ~np.isnan(v)
                base[m] = v[m]
                src[m] = lab
            src[np.isnan(base)] = "global_median"
            base[np.isnan(base)] = global_median
        return cls(st, phys, resid, X, dyn, base, src, np.nan_to_num(L.h_blk_mean.to_numpy(float), nan=0.0),
                   L.obs_dep_delay.to_numpy(float), L.obs_arr_delay.to_numpy(float), L.std_m.to_numpy(float),
                   L.sta_m.to_numpy(float), L.dep.to_numpy(object), L.arr.to_numpy(object),
                   L.ops_date.astype(str).to_numpy(object), noise, noise_h0, threads)


@dataclass
class ChainResult:
    legs: np.ndarray  # leg indices (effective chain, cancellations removed)
    dep: np.ndarray  # (S, len) departure delay
    arr: np.ndarray  # (S, len) arrival delay
    inherited: np.ndarray  # (S, len) inherited component (0 for heads / observed)
    residual: np.ndarray  # (S, len) model residual (deterministic part)
    depth: np.ndarray  # (len,) predicted legs since last observed anchor (0 = H1 with observed incoming)
    kind: np.ndarray  # (len,) 'obs' | 'h0' | 'h1' | 'unlinked'


def effective_chain(prep: Prepared, tail: str, ov: Overlay) -> np.ndarray:
    ch = prep.st.chains.get(tail, np.empty(0, int))
    if not ov.cancel:
        return ch
    return np.array([i for i in ch if i not in ov.cancel], dtype=int)


def run_chains(prep: Prepared, chains: list[np.ndarray], holds: list[dict[int, float]], U: np.ndarray | None,
               mode: str = "hybrid", noise: bool = True) -> list[ChainResult]:
    """Simulate many chains at once. U: (S, n) uniforms (common random numbers) or None (deterministic, S=1)."""
    S = 1 if U is None else U.shape[0]
    use_noise = noise and U is not None
    res = []
    for ch in chains:
        k = len(ch)
        res.append(ChainResult(ch, np.full((S, k), np.nan), np.full((S, k), np.nan), np.zeros((S, k)),
                               np.zeros((S, k)), np.zeros(k, int), np.empty(k, dtype=object)))
    seq_cache = []
    for ch in chains:  # dynamic leg_seq: position among the tail's operated legs of the same ops day
        days = prep.ops_day[ch] if len(ch) else np.empty(0)
        seq = np.zeros(len(ch))
        cnt: dict = {}
        for p, d in enumerate(days):
            seq[p] = cnt.get(d, 0)
            cnt[d] = seq[p] + 1
        seq_cache.append(seq)
    maxlen = max((len(c) for c in chains), default=0)
    hybrid = mode == "hybrid" and prep.resid is not None and prep.X is not None and prep.phys is not None
    for p in range(maxlen):
        act = [ci for ci, ch in enumerate(chains) if len(ch) > p]
        model_rows = []  # (ci, inc_arr(S), inc_dep(S), turn, leg_seq)
        for ci in act:
            r, i = res[ci], chains[ci][p]
            if not np.isnan(prep.obs_dep[i]):
                r.dep[:, p] = prep.obs_dep[i]
                r.arr[:, p] = prep.obs_arr[i] if not np.isnan(prep.obs_arr[i]) else prep.obs_dep[i] + prep.blk[i]
                r.kind[p] = "obs"
                r.depth[p] = 0
                continue
            j = chains[ci][p - 1] if p > 0 else -1
            linked = j >= 0 and prep.arr_st[j] == prep.dep_st[i] and prep.std[i] - prep.std[j] < LINK_GAP_MIN
            if not linked or prep.phys is None:
                d = np.full(S, prep.base_h0[i])
                if use_noise and prep.noise_h0 is not None:
                    d = d + prep.noise_h0.quantile_at(U[:, i], d, np.zeros(S, int))
                r.dep[:, p] = d
                r.kind[p] = "h0" if j < 0 else "unlinked"
                r.depth[p] = 0
            else:
                prev_obs_arr = r.kind[p - 1] == "obs" and not np.isnan(prep.obs_arr[j])
                r.depth[p] = 0 if prev_obs_arr else r.depth[p - 1] + 1
                r.kind[p] = "h1"
                model_rows.append((ci, r.arr[:, p - 1], r.dep[:, p - 1], prep.std[i] - prep.sta[j], seq_cache[ci][p]))
        if model_rows:
            idx = np.array([chains[ci][p] for ci, *_ in model_rows])
            inc_a = np.stack([m[1] for m in model_rows])  # (A, S)
            inc_d = np.stack([m[2] for m in model_rows])
            turn = np.array([m[3] for m in model_rows])[:, None].repeat(S, 1)
            inh = prep.phys.inherited(inc_a, turn)
            phys = inh + prep.phys.c
            if hybrid:
                Xr = np.repeat(prep.X[idx], S, axis=0)
                Xr[:, prep.dyn_cols["inc_arr_delay"]] = inc_a.ravel()
                Xr[:, prep.dyn_cols["inc_dep_delay"]] = inc_d.ravel()
                Xr[:, prep.dyn_cols["sched_turn"]] = turn.ravel()
                Xr[:, prep.dyn_cols["leg_seq"]] = np.repeat([m[4] for m in model_rows], S)
                resid = prep.resid.booster.predict(Xr, num_threads=prep.threads).reshape(len(idx), S)
                prep.n_model_rows += Xr.shape[0]
            else:
                resid = np.zeros_like(phys)
            dep = phys + resid
            if use_noise and prep.noise is not None:
                u = U[:, idx].T  # (A, S)
                dep = dep + prep.noise.quantile_at(u.ravel(), dep.ravel(), np.zeros(dep.size, int)).reshape(dep.shape)
            for a, (ci, *_rest) in enumerate(model_rows):
                r = res[ci]
                r.dep[:, p] = dep[a]
                r.inherited[:, p] = inh[a]
                r.residual[:, p] = resid[a]
        for ci in act:  # holds (floors) and arrivals for predicted legs
            r, i = res[ci], chains[ci][p]
            if r.kind[p] == "obs":
                continue
            h = holds[ci].get(i) if holds[ci] else None
            if h is not None:
                r.dep[:, p] = np.maximum(r.dep[:, p], h)
            r.arr[:, p] = r.dep[:, p] + prep.blk[i]
    return res


def simulate_overlay(prep: Prepared, ov: Overlay, tails: list[str] | None = None, U: np.ndarray | None = None,
                     mode: str = "hybrid") -> dict[str, ChainResult]:
    tails = list(prep.st.chains) if tails is None else tails
    chains = [effective_chain(prep, t, ov) for t in tails]
    holds = [{i: ov.hold[i] for i in ch if i in ov.hold} for ch in chains]
    return dict(zip(tails, run_chains(prep, chains, holds, U, mode), strict=True))
