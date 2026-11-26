"""Grouped (Mondrian) split-conformal calibration of delay forecasts.

Groups are defined ONLY by information known at prediction time (recursion depth, predicted-delay bin) — never by
the realised delay. For each group we store an empirical residual distribution (y - prediction) on a fixed
quantile grid; intervals and exceedance probabilities are read from it. Finite-sample conformal quantile levels
are used (ceil((n+1)p)/n). Coverage guarantees are MARGINAL within a group and assume exchangeability between the
calibration period and serving; they are re-measured on a disjoint period and published with the table.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field

import numpy as np

GRID = np.round(np.concatenate([[0.001, 0.0025], np.arange(0.005, 0.9951, 0.005), [0.9975, 0.999]]), 6)
DEPTH_BINS = [0, 1, 2, 3, 4]  # 4 = depth >= 4
PRED_EDGES = [-np.inf, 0.0, 10.0, 20.0, 40.0, 80.0, np.inf]
MIN_GROUP_N = 400


def depth_bin(depth: np.ndarray) -> np.ndarray:
    return np.minimum(np.asarray(depth, int), DEPTH_BINS[-1])


def pred_bin(pred: np.ndarray) -> np.ndarray:
    return np.clip(np.searchsorted(PRED_EDGES, np.asarray(pred, float), side="right") - 1, 0, len(PRED_EDGES) - 2)


def group_keys(depth: np.ndarray, pred: np.ndarray) -> np.ndarray:
    return depth_bin(depth) * 10 + pred_bin(pred)


@dataclass
class ResidualTable:
    """group key -> residual quantiles on GRID (plus a pooled-by-depth and global fallback)."""

    model_id: str
    version: str
    groups: dict[int, dict] = field(default_factory=dict)  # key -> {"n": int, "q": list[float]}
    depth_pool: dict[int, dict] = field(default_factory=dict)
    global_pool: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)  # calibration period, validation results

    @staticmethod
    def _quantiles(r: np.ndarray) -> dict:
        r = np.sort(r[np.isfinite(r)])
        n = len(r)
        # conformal (finite-sample) levels: upper tail rounds up, lower tail rounds down
        lv = np.where(GRID >= 0.5, np.minimum(np.ceil((n + 1) * GRID) / n, 1.0), np.floor((n + 1) * GRID) / n)
        lv = np.clip(lv, 0.0, 1.0)
        return {"n": int(n), "q": np.quantile(r, lv, method="inverted_cdf").round(4).tolist()}

    @classmethod
    def fit(cls, model_id: str, version: str, residual: np.ndarray, depth: np.ndarray, pred: np.ndarray,
            meta: dict | None = None) -> ResidualTable:
        residual = np.asarray(residual, float)
        keys = group_keys(depth, pred)
        t = cls(model_id, version, meta=dict(meta or {}))
        for k in np.unique(keys):
            m = keys == k
            if m.sum() >= MIN_GROUP_N:
                t.groups[int(k)] = cls._quantiles(residual[m])
        db = depth_bin(depth)
        for d in np.unique(db):
            m = db == d
            if m.sum() >= MIN_GROUP_N:
                t.depth_pool[int(d)] = cls._quantiles(residual[m])
        t.global_pool = cls._quantiles(residual)
        return t

    def _rows(self, depth: np.ndarray, pred: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(quantile matrix (n, len(GRID)), source code 0=group 1=depth-pool 2=global)."""
        keys = group_keys(depth, pred)
        db = depth_bin(depth)
        Q = np.empty((len(keys), len(GRID)))
        src = np.zeros(len(keys), int)
        cache: dict[tuple, np.ndarray] = {}
        for i, (k, d) in enumerate(zip(keys, db, strict=True)):
            if int(k) in self.groups:
                key = ("g", int(k))
                s = 0
            elif int(d) in self.depth_pool:
                key = ("d", int(d))
                s = 1
            else:
                key = ("a", 0)
                s = 2
            if key not in cache:
                src_tab = {"g": self.groups, "d": self.depth_pool}.get(key[0])
                cache[key] = np.asarray(src_tab[key[1]]["q"] if src_tab is not None else self.global_pool["q"])
            Q[i] = cache[key]
            src[i] = s
        return Q, src

    def interval(self, pred: np.ndarray, depth: np.ndarray, level: float = 0.8):
        pred = np.asarray(pred, float)
        Q, src = self._rows(depth, pred)
        lo_p, hi_p = (1 - level) / 2, (1 + level) / 2
        lo = np.array([np.interp(lo_p, GRID, q) for q in Q])
        hi = np.array([np.interp(hi_p, GRID, q) for q in Q])
        return pred + lo, pred + hi, src

    def prob_exceed(self, pred: np.ndarray, depth: np.ndarray, threshold: float = 15.0) -> np.ndarray:
        """P(y > threshold) = P(residual > threshold - pred) from the group residual distribution."""
        pred = np.asarray(pred, float)
        Q, _ = self._rows(depth, pred)
        out = np.empty(len(pred))
        for i, q in enumerate(Q):
            x = threshold - pred[i]
            cdf = np.interp(x, q, GRID, left=0.0, right=1.0)
            out[i] = 1.0 - cdf
        return np.clip(out, 0.0, 1.0)

    def sample_residuals(self, rng: np.random.Generator, pred: np.ndarray, depth: np.ndarray, n: int) -> np.ndarray:
        """(n, len(pred)) residual draws by inverse-CDF sampling on the group grid (independent per leg)."""
        Q, _ = self._rows(depth, np.asarray(pred, float))
        u = rng.uniform(GRID[0], GRID[-1], size=(n, len(pred)))
        out = np.empty_like(u)
        for j in range(len(pred)):
            out[:, j] = np.interp(u[:, j], GRID, Q[j])
        return out

    def _qrow(self, key: int, d: int) -> np.ndarray:
        if key in self.groups:
            return np.asarray(self.groups[key]["q"])
        if d in self.depth_pool:
            return np.asarray(self.depth_pool[d]["q"])
        return np.asarray(self.global_pool["q"])

    def quantile_at(self, u: np.ndarray, pred: np.ndarray, depth: np.ndarray) -> np.ndarray:
        """Vectorised residual quantile: u, pred, depth broadcastable 1-D arrays of equal length."""
        u, pred = np.asarray(u, float), np.asarray(pred, float)
        depth = np.broadcast_to(np.asarray(depth, int), pred.shape)
        keys = group_keys(depth, pred)
        db = depth_bin(depth)
        out = np.empty(len(pred))
        for k in np.unique(keys):
            m = keys == k
            out[m] = np.interp(u[m], GRID, self._qrow(int(k), int(db[m][0])))
        return out

    # ------------------------------------------------------------------ io
    def to_json(self) -> str:
        return json.dumps({"model_id": self.model_id, "version": self.version, "grid": GRID.tolist(),
                           "pred_edges": [str(x) for x in PRED_EDGES], "depth_bins": DEPTH_BINS,
                           "groups": {str(k): v for k, v in self.groups.items()},
                           "depth_pool": {str(k): v for k, v in self.depth_pool.items()},
                           "global_pool": self.global_pool, "meta": self.meta}, indent=1)

    @classmethod
    def from_json(cls, text: str) -> ResidualTable:
        d = json.loads(text)
        if not np.allclose(d["grid"], GRID):
            raise ValueError("calibration grid mismatch")
        return cls(d["model_id"], d["version"], {int(k): v for k, v in d["groups"].items()},
                   {int(k): v for k, v in d["depth_pool"].items()}, d["global_pool"], d.get("meta", {}))

    def digest(self) -> str:
        return hashlib.sha256(self.to_json().encode()).hexdigest()[:16]


def coverage(y: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> float:
    y = np.asarray(y, float)
    return float(np.mean((y >= lo) & (y <= hi))) if len(y) else math.nan
