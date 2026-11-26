"""Hand-written fixtures for the serving engine, simulator and recovery tests (NOT operational data, never evidence).

Physical rule used everywhere here: m=40, a=1, c=-5 (dep = max(0, inc_arr - (turn - 40)) - 5); no residual model,
no calibration tables, no history (so block deviation = 0, H0 base = 0). Expected values below are hand-derived.

rotation(): tail T flies A..F, alternating AAA->BBB / BBB->AAA, 60 min blocks, 30 min turns after B.
  A  AAA->BBB std -120, ARRIVED (atd -60, ata 0): dep delay 60, arr delay 60, sta -60
  B  BBB->AAA std  10: turn 70  -> inherited 60-(70-40)=30 -> dep 25 (H1, depth 0)
  C  AAA->BBB std 100: turn 30  -> inherited 25+10=35     -> dep 30 (H1R)
  D  BBB->AAA std 190: 40 -> 35;  E AAA->BBB std 280: 45 -> 40;  F BBB->AAA std 370: 50 -> 45
  tail S: S1 AAA->BBB std 500 (H0: dep 0), S2 BBB->AAA std 590 (turn 30: inherited 10 -> dep 5)
Delay cost (TEST rows: 2/min domestic, base 10 if d > 15, OTP break 20 if d > 15 at origin AAA with service J):
  B 10+50=60, C 10+60+20=90, D 10+70=80, E 10+80+20=110, F 10+90=100, S2 2*5=10  -> do-nothing total 450
Cancelling the round trip (B, C): D follows A (turn 250 -> dep -5), E dep 0, F dep 5 -> delay cost F 10 + S2 10 = 20.
"""
from __future__ import annotations

import numpy as np

from aeronexus_core.contracts.types import LegStatus
from aeronexus_core.costs.registry import CostRegistry
from aeronexus_core.engine import ServingModels, build_context
from aeronexus_core.forecast.calibration import ResidualTable
from aeronexus_core.network.propagate import PhysParams

from .fixtures import TEST_COST_ROWS, leg, snapshot

PHYS = PhysParams(40.0, 1.0, -5.0)
EXPECTED_DEP = {"B": 25.0, "C": 30.0, "D": 35.0, "E": 40.0, "F": 45.0, "S1": 0.0, "S2": 5.0}
EXPECTED_BASELINE_OBJECTIVE = 450.0
EXPECTED_DELAY_AFTER_BC = 20.0


def models() -> ServingModels:
    return ServingModels(phys=PHYS)


# hand-written residual set (minutes) for the physical rule; fewer than MIN_GROUP_N values -> global pool only
FIXTURE_RESIDUALS = np.array([-15.0, -10.0, -5.0, 0.0, 0.0, 5.0, 10.0, 20.0, 40.0, 80.0])


def noisy_models() -> ServingModels:
    """Physical rule + a fixture residual table, so scenario sampling, hold-out SEs and noise tests are exercised."""
    n = len(FIXTURE_RESIDUALS)
    tab = ResidualTable.fit("phys", "fixture", FIXTURE_RESIDUALS, np.zeros(n, int), np.zeros(n))
    return ServingModels(phys=PHYS, cal_phys=tab)


def registry(domestic_cancel_base: str | None = None) -> CostRegistry:
    """TEST cost rows; optionally a different domestic cancellation base cost (close-to-now is not part of the
    experimental_delay_cancel_v1 interpretation, so it cannot be used as the lever)."""
    rows = [dict(r) for r in TEST_COST_ROWS]
    for r in rows:
        if domestic_cancel_base is not None and r["label"] == "cancel_dom":
            r["value_raw"] = domestic_cancel_base
    return CostRegistry.from_rows(rows)


def rotation(sid: str = "rot"):
    L = [leg("A", "AAA", "BBB", -120, status=LegStatus.ARRIVED, tail="T", atd=-60, ata=0)]
    for k, (name, std) in enumerate((("B", 10), ("C", 100), ("D", 190), ("E", 280), ("F", 370))):
        o, d = ("BBB", "AAA") if k % 2 == 0 else ("AAA", "BBB")
        L.append(leg(name, o, d, std, tail="T"))
    L.append(leg("S1", "AAA", "BBB", 500, tail="S"))
    L.append(leg("S2", "BBB", "AAA", 590, tail="S"))
    return snapshot(L, as_of_min=0, sid=sid)


def ctx_of(s, noisy: bool = False):
    return build_context(s, noisy_models() if noisy else models(), history=None)
