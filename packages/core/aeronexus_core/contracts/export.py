"""Render the contract to JSON Schema: python -m aeronexus_core.contracts.export <out.json>"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from aeronexus_core.contracts.types import ALL_MODELS, CONTRACT_VERSION

ACCEPTANCE = {
    "forecast": [
        "every LegForecast has model_id, model_version, horizon, confidence, fallback, feature_availability",
        "LegForecast.decomposition satisfies total == inherited + baseline_offset + residual_correction (|err| < 1e-6)",
        "no forecast uses an actual time later than snapshot.as_of_utc (snapshot validator rejects leakage)",
        "H0 (day-ahead) forecasts carry DAY_AHEAD_ONLY and CONFIDENCE_IS_EVIDENCE_LABEL limitations; confidence is an evidence-availability label, not a calibrated probability",
        "intervals carry validated_coverage measured on a period disjoint from calibration, marginal_only=True",
        "p_dep_delay_gt60 is accompanied by p_gt60_valid; valid only in calibration cells RELIABLE on both folds in E-CORE-09 "
        "(no evidence -> False); every interval lists the SEASONAL_SHIFT and fresh-data limitations",
    ],
    "allocation": [
        "plans[0] objective equals exhaustive-enumeration optimum on instances with <= 20 units (tests/core)",
        "every plan objective is independently recomputed at leg level (validation.recompute_ok == True)",
        "every returned unit is re-derived from raw snapshot legs (cycle: 2 legs, station->X then X->station, same ops day, return STD >= outbound STA + 20 min, outbound in window; leg: 1 leg touching the station) under its own expected unit id; schedule-paired cycles are never reported as confirmed same-aircraft rotations",
        "validation.quantisation reports plan_error_bound, optimality_gap_bound and near_tie_ranks; the returned "
        "optimum is within optimality_gap_bound of the float optimum of the formulation (tests/core)",
        "objective.units == 'solver_units_unverified' (never INR)",
        "K > eligible -> status INFEASIBLE with error.code INFEASIBLE_TARGET; mandatory & excluded overlap -> "
        "INVALID_REQUEST / CONTRADICTORY_RESTRICTIONS",
    ],
    "recovery": [
        "status OK only if verification.passed; FAILED_VERIFICATION plans are never returned as valid",
        "feasibility_scope is SUPPORTED_CONSTRAINTS_ONLY; unknown constraints are listed, never SATISFIED",
        "abstention is a structured Abstention object",
        "search stats report depth, scenarios, candidates by type, rejections by reason, timeout",
        "reported objective/improvement/scenario_stats are measured on fresh hold-out draws; plans ranked by that value",
        "no plans -> status ABSTAIN with reason NO_CANDIDATES | NO_IMPROVEMENT | ALL_FAILED_VERIFICATION | BUDGET_EXHAUSTED",
        "no recovery work continues after the call returns (hold-out worker stopped and joined)",
        "cooperative (not preemptive) deadline: checks between per-tail chunks and before every finalist stage (hold-out, stresses, reference verification); worst-case overrun is one already-started stage; search.stage_ms reports wall time per stage",
        "a kept plan's search-added cycles beat the mandatory-only plan by > 2 paired SE on the hold-out draws AND on "
        "the same draws with the severe tail inflated 2x AND deflated 2x (else PLAN:NOT_ROBUST_TO_TAIL_STRESS)",
    ],
    "serving": [
        "models/serving/MANIFEST.json pins sha256 of CURRENT.json (incl. physical parameters), every current model.txt/meta.json, calibration tables, reliability sidecars and the reconstruction card; any missing, uncovered or mismatched file makes the whole serving set unavailable (fail closed)",
    ],
    "simulation": [
        "departure delay of a leg equals the kernel's total prediction for its upstream state (no double count)",
        "incremental re-simulation equals full re-simulation within 1e-6 min",
        "delays above the configured policy maximum produce a warning, never an automatic cancellation",
    ],
}


def build() -> dict:
    return {
        "contract_version": CONTRACT_VERSION,
        "schemas": {m.__name__: m.model_json_schema() for m in ALL_MODELS},
        "acceptance_criteria": ACCEPTANCE,
    }


def main(argv: list[str]) -> None:
    out = Path(argv[1]) if len(argv) > 1 else Path("acceptance_contract.json")
    out.write_text(json.dumps(build(), indent=1), encoding="utf-8")
    print(f"wrote {out} (contract {CONTRACT_VERSION})")


if __name__ == "__main__":
    main(sys.argv)
