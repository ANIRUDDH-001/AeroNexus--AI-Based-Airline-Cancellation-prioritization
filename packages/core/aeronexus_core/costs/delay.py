"""Delay-cost terms of interpretation experimental_delay_cancel_v1 (CONFIGURED_INTERPRETATION, units unverified).

Per operated leg with departure delay d (minutes):
    cost(d) = base * trigger(d) + per_minute(dom|int) * max(0, d) + otp_break * [d > otp_threshold and the leg's
              origin is an OTP station and its service type an OTP service type]
trigger: "gt_otp_threshold" (default) d > otp_threshold | "gt0" d > 0 | "off". Which delay (departure vs arrival) the
official parameters refer to is not documented: departure delay is used and stated. Never INR, never "savings".
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from aeronexus_core.costs.registry import Interpretation


def _set(v) -> frozenset[str]:
    return frozenset(x.strip() for x in str(v).split(",") if x.strip()) if v not in (None, "") else frozenset()


@dataclass(frozen=True)
class DelayParams:
    pm_dom: float
    pm_int: float
    base: float
    otp_break: float
    otp_thr: float
    otp_svc: frozenset[str]
    otp_stations: frozenset[str]
    trigger: str
    max_delay_min: float | None

    @classmethod
    def from_interpretation(cls, it: Interpretation) -> DelayParams:
        v = it.values
        if "delay_pm_dom" not in v:
            raise ValueError(f"interpretation {it.interpretation_id} has no delay terms")
        md = v.get("max_delay_min")
        return cls(float(v["delay_pm_dom"]), float(v["delay_pm_int"]), float(v["delay_base"]), float(v["otp_break"]),
                   float(v["otp_thr_min"]), _set(v.get("otp_svc")), _set(v.get("otp_stations")),
                   str(it.variant.get("delay_base_trigger", "gt_otp_threshold")),
                   float(md) if isinstance(md, (int, float)) and not isinstance(md, bool) else None)


def leg_terms(P: DelayParams, is_int: np.ndarray, origin: np.ndarray, svc: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(per-minute rate, OTP-applies flag) per leg."""
    pm = np.where(np.asarray(is_int, bool), P.pm_int, P.pm_dom).astype(float)
    otp = np.array([(o in P.otp_stations) and (s is not None and str(s) in P.otp_svc) for o, s in zip(origin, svc, strict=True)],
                   dtype=bool)
    return pm, otp


def delay_cost(P: DelayParams, d: np.ndarray, pm: np.ndarray, otp: np.ndarray) -> np.ndarray:
    """Elementwise cost; d may be (S, n) with pm/otp (n,)."""
    d = np.asarray(d, float)
    trig = {"gt_otp_threshold": d > P.otp_thr, "gt0": d > 0, "off": np.zeros_like(d, bool)}[P.trigger]
    return P.base * trig + pm * np.maximum(d, 0.0) + P.otp_break * ((d > P.otp_thr) & otp)
