"""W0 ledger corrections (Phase II). Append-only: every correction is a new record with `supersedes`/`amends`.
Run once; guarded by a marker record so re-running does not duplicate entries."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger, runtime  # noqa: E402

if any(r.get("title", "").startswith("W0 correction batch") for r in ledger.records("decisions")):
    sys.exit("already applied")
cv = ledger.code_version(); now = runtime._now()

ledger.append("experiments", {"title": "O1 v1 cut-target cycle cancellation (FAILED RUN, retro-recorded)", "status": "failed",
    "category": "experimentally_validated", "executed_at": "2026-11-25 ~19:55-20:45 (from logs/O1.log mtime 19:54 and F-012)",
    "recorded_at_note": "retro-recorded in Phase II W0; original session never wrote an experiment record",
    "failure": "timed out (exit 124 at 50 min) with no output; pandas per-cycle pairing + per-instance cost evaluation too slow; no progress output",
    "artifacts": "none produced (experiments/O1_cut_target absent; logs/O1.log 9 bytes)", "superseded_by": "E-016 (O1 v2)",
    "related_failure": "F-012", "code_version": "unrecoverable (opt_o1.py was rewritten in place to v2)"})

ledger.append("decisions", {"title": "W0 correction batch 2026-11-25 Phase II: execution vs ledger timestamps", "status": "approved",
    "category": "engineering_assumption", "decision": "recorded_at = ledger-entry time. From Phase II every experiment record also "
    "carries executed_at. For Phase I records: scripted experiments were ledgered by the script at completion (recorded_at ~= end of execution: "
    "E-001..E-004, E-006, E-007, E-009..E-014, E-016, E-018, E-021). Interpretation records E-005, E-008, E-015, E-017, E-019, E-022 are "
    "ledger-only analyses (no execution). E-020 (review-2) was an inline heredoc run, recovered to research/review2_checks.py and re-executed "
    "in Phase II with identical output (logs/review2_checks_rerun.log).", "executed_at": now})

ledger.append("decisions", {"title": "Pre-registered vs post-hoc classification of Phase I experiments", "status": "approved",
    "category": "engineering_assumption", "classification": {
        "pre-registered (design fixed before results)": ["E-006 R1", "E-007 C1 v1", "E-016 O1 v2 design", "E-018 O2 80% closure threshold"],
        "revised after seeing earlier results (design revision, not confirmatory)": ["E-010 events v2 (after v1)", "E-014 C1 v2 (after C1 v1 J-only label bug)", "E-012 EDA v1.1"],
        "post hoc": ["E-021 O2 floor-5 (added after review)", "E-020 review-2 discretionary C1 rescoring", "E-008/E-015 per-event breakdowns"],
        "descriptive": ["E-001..E-005", "E-009", "E-011", "E-013"]},
    "consequence": "The FY25-26 test period (>=2025-07-01) has been inspected repeatedly during Phase I (C1 v1, v2, review-2 rescoring). "
    "It is NOT a pristine confirmation set for cancellation-selection models. Phase II reports it as 'previously inspected'."})

ledger.append("decisions", {"title": "CORRECTION: R1 heavy-masking accuracy is not a lower bound", "status": "approved", "category": "recommendation",
    "supersedes": "DEC-006 (phrase 'LOWER BOUND')", "decision": "R1 'mass' masking (15% of a day's operated legs in random round-trip units) is a "
    "proxy for heavy-cancellation days, not a bound. Real cancellations are spatially correlated (whole stations/routes), may remove whole "
    "rotations and change the set of remaining legs used as anchors; reconstruction on them can be harder OR easier. Report 0.63-0.72 as "
    "'accuracy under random mass masking (proxy)', with no bound claim. Also: R1 recovers the OPERATED tail of masked operated legs, not the planned tail."})

ledger.append("decisions", {"title": "CORRECTION: scope of the greedy exactness claim (O1/O2)", "status": "approved", "category": "recommendation",
    "decision": "Greedy marginal allocation is exact for the restricted destination-level model BY CONSTRUCTION: the objective is separable by "
    "destination and each destination's cost table is discretely convex in the number of cut cycles (within-destination ordering by load is "
    "optimal because the load term is additive). This is the classical separable-convex resource allocation result; CP-SAT agreement "
    "(1,730/1,730 allocation-level; 71/71 cycle-level sample) verifies the implementation, it is not independent empirical evidence of "
    "optimality for any larger problem. It says nothing about full-network recovery (tails, crews, connections, curfews, delays). "
    "Equality test tolerance was |obj_cpsat - round(obj_greedy)| <= n_destinations+1 because CP-SAT uses rounded integer costs."})

ledger.append("decisions", {"title": "CORRECTION: 'largest event' was defined differently across experiments", "status": "approved", "category": "recommendation",
    "decision": "C1 v2 per_event 'ALL_excl_largest' excluded EV-022 (most TEST ROWS); O1 v2 excluded EV-024 (most INSTANCES); O2 and O2 floor-5 "
    "excluded EV-022 (most instances after forced filtering). By cancellations the largest event is EV-021 (2025-12-02..09, 4,359). "
    "From Phase II, exclusion sensitivity names the event explicitly and is reported for EV-021, EV-022 and EV-024 separately."})

ledger.append("decisions", {"title": "Clarification: service-type and wet-lease inclusion per experiment", "status": "approved", "category": "recommendation",
    "decision": "Events v2, C1 v2, O1 v2/O2: svc J/Y/Z (Y/Z = cancelled scheduled pax flights in Q1-Q3 FY24-25, A-008). C1 v2 keeps owner 6E OR "
    "any non-6E owner (i.e. all owners; wet_lease is a feature). O1/O2 do not filter owner. R1 uses all operated final legs with a tail (all svc). "
    "Phase II delay work: operated/diverted final legs with a tail, all svc types, wet_lease flag as a feature; svc reported in data card."})

ledger.append("decisions", {"title": "Note: C1 shuffled-label control limitation", "status": "approved", "category": "recommendation",
    "decision": "E-014 shuffled control permuted labels within station-day groups for training only; target-derived history features "
    "(hist_route/flt_cancel_rate) were computed from TRUE labels, so the control retains real signal (explains 0.204 vs random 0.177). "
    "Phase II C1 follow-up recomputes history features under the permutation (E-P2-C1)."})

ledger.append("assumptions", {"title": "Delays >12 h are read as early departures by the mod-1440 rule (DEC-003 limitation)", "status": "experimentally_validated",
    "category": "experimentally_validated", "evidence": "W1 E-P2-W1-01: max operated dep delay 717 min; 497 legs with dep delay < -60; "
    "111 of them chain-consistent only under the +1440 reading (flagged alt_plus1440_high, not applied to canonical data)."})
ledger.render(); print("ok")
