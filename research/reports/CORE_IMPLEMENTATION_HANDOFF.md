# AeroNexus core — final implementation handoff (Claude, 2026-11-26)

Confidential workspace only. Contains no cost parameter values.

## 1. Executive implementation verdict
The core is **integration-ready**. All six `CoreService` methods (capabilities, reconstruct, forecast, simulate,
allocate_cuts, recommend_recovery) are implemented and tested. They run on real data under Codex's strict acceptance
gate: `tests/test_operations_real.py` with `AERONEXUS_FULL_ACCEPTANCE=1` gave 13 passed, 0 skipped.

The primary product, Mode-3 exact cut allocation with top-3 distinct alternatives, is complete. It is verified against
exhaustive enumeration and an independent verifier.

Experimental recovery optimisation works and stays within the 5 s budget. On the 5 benchmark days it abstains: it never
found a plan whose gain was beyond noise. It is correctly labelled non-authoritative. The E-CORE-10 root-cause study
(section 15) found the abstention justified under the current model and cost interpretation.

Gating: the user approved Option B (no cell gate), with conditions. This is NOT a statement that severe-delay
uncertainty is resolved:
* E-CORE-03 is kept as a negative result.
* The gate is not re-specified on F4.
* P(y>60) carries per-cell validity.
* Every interval carries the seasonal-shift and fresh-data limitations.
* Recovery plans must survive BOTH an inflated (×2 beyond q75) and a deflated (÷2 beyond the median) severe tail.
* Fresh-data validation is REQUIRED before operational deployment.

## 2. Completed core components
| Component | Module | State |
|---|---|---|
| Contracts v1.0.6 + acceptance export | `aeronexus_core/contracts/{types,export}.py` | done |
| Model serving (D3c hybrid, D1, H1 classifier), Mondrian calibration | `forecast/{registry,features,calibration}.py`, research `build_serving.py` | done, validated on F4 (E-044/045/048) |
| Forecast service H0/H1/H1R/H2 with fallbacks, interval validity + limitations, tail-gate mechanism | `forecast/service.py` | done (gate mechanism present, no gate installed) |
| Propagation kernel (phys + residual, HOLD floor, observed override, no double counting) | `network/propagate.py`, `network/state.py` | done; research parity E-049 |
| Aircraft reconstruction (R2) with confidence + abstention | `network/reconstruct.py` | done; E-050/051 |
| Network impact simulation (deterministic + scenario draws) | `network/simulate.py` | done |
| Cost registry (55 params, by label), interpretations | `costs/*` | done |
| Exact cut allocator, k-best distinct, FREQ comparator, marginal costs | `allocation/*` | done |
| Independent verification | `verification/allocation.py`, reference objective in recovery | done |
| Experimental recovery (exact per-tail subsets + beam, hold-out reporting, 2-SE noise test, two-sided tail stress, abstentions) | `recovery/search.py` | done |
| CoreService façade | `service.py` | done |
| Shared resource supervisor | research `core/watchdog.py` + `integration_coordination/resource_slot.lock` | adopted |

## 3. Final architecture and important decisions
* Façade over pure modules. `CoreService.from_env()` degrades to MODEL_UNAVAILABLE and does not crash.
* Calling the delay model: phys = a·max(0, inc_arr − (turn − m)) + c, with the LightGBM residual added on top. HOLD is
  a floor and observed values override predictions. Delay is counted once.
* Recovery selects plans on search scenarios and reports them on 32 fresh hold-out draws. A plan's gain must exceed
  2 paired SE, and plans are ranked by hold-out objective (contract §7, issues #25 and #28).
* Every recovery output has `authoritative=False`, because the cost interpretation is experimental and its objective
  is in solver_units_unverified.
* Inferred tails are used only at or above the method-card threshold. They are disclosed as `inferred_rotation`.
* Crew-agnostic: no crew or connection data is invented.

## 4. Model and solver selections
* Delay: D3c hybrid (primary) and D1 day-ahead. H1 classifier is served. R2 reconstruction (threshold 0.55, coverage
  0.34, conditional accuracy 0.94, confidence NOT calibrated).
* Calibration: Mondrian ResidualTable (depth × prediction bin, MIN_GROUP_N=400).
* Allocator: exact DP with k-best distinct objective values (CYCLE and LEG units).
* Recovery: exact subset enumeration per tail (≤3 cycles, quota 80) plus a beam over tails.

## 5. Actual test results (2026-11-26, after checkpoint 5)
* Canonical interpreter: the repo `.venv`, installed via `requirements-dev.txt` (`-e packages/core[serving]`,
  lightgbm==4.6.0, pyarrow, psutil). Issue #27 is resolved (#29d, #30).
* Full repo suite in `.venv` (VENV-FULL4, final code): 247 passed, 0 skipped, 0 failed, 67 s, peak 1507 MB.
  Both interpreters collect the same set: 123 core tests, 124 others.
  * An earlier unlogged count (276 passed and 75 skipped under system python) could not be reproduced and is
    withdrawn.
* Strict real-data gate in `.venv` with AERONEXUS_FULL_ACCEPTANCE=1 (VENV-STRICT4, final code): 13 passed, 0 skipped,
  10.8 s, peak 1457 MB.
  * This run used `watchdog --light`, because the API takes the shared slot itself.
  * A slot-holding run (VENV-STRICT2) correctly got CORE_BUSY and is logged as a harness failure, not a product
    defect.
* Superseded earlier figures: tests/core 74 passed; system python 276 passed and 75 skipped with sqlmodel errors;
  CODEX-STRICT-1 13 passed.

## 6. Actual performance benchmarks
* E-CORE-07i (E-054): 5 real days × 05:00 and 12:00.
  * Network recovery max 4.573 s; station recovery max 3.826 s (budget 5 s).
  * Forecast ≤ 1.76 s; reconstruct ≤ 0.77 s; simulate ≤ 0.2 s.
  * Peak RSS 1289 MB.
  * Outcomes: 1 BUDGET_EXHAUSTED and 9 NO_IMPROVEMENT.
* E-CORE-07h (E-053) breached at 5.28 s and is recorded as a failure. It was fixed by chunking the hold-out baseline
  and timing the finalists.
* Allocator (E-046/047), real day DEL: CYCLE K=113 in 124 ms; LEG K=226 in 494 ms. Single-day smoke only.

## 7. Changes relative to Phase II
* Phase II research models were promoted to a serving set, with research-to-serving parity shown (E-049).
* Recovery gained hold-out reporting, a noise test and explicit abstentions. Phase II reported only in-sample values.
* Severe-delay coverage was studied with pre-registration (E-052/055). Prediction-time regrouping does not fix it.

## 8. Remaining limitations
* Coverage for severe delays is poor. On F4, y≥60 coverage is 0.554 and y≥180 coverage is 0.492. Marginal coverage
  is 0.818.
* CORRECTION: the earlier claim "P(y>60) well calibrated (ECE 0.005)" was an aggregate on F4 only and is misleading.
  The E-CORE-09 results (E-057 pre-registered, E-058):
  * F3 primary: aggregate predicted 0.067 vs observed 0.084, ECE 0.018. 43 of 79 condition groups are MISCALIBRATED.
    Under-prediction is worst in Nov–Dec, at propagation depth ≥2, in the top historical-risk quartile and on event
    days.
  * F4 secondary: 7 groups miscalibrated, with slight over-prediction in Feb–Mar.
  * Only 8 of 30 evaluated serving cells are RELIABLE on both F3 and F4. Validity was tightened from "not
    miscalibrated" (11 cells), which excludes INCONCLUSIVE cells 0, 200 and 300 (E-063). All others return
    `p_gt60_valid=False`.
  * The probability is season-dependent. It is NOT a reliable severe-delay signal in winter peaks.
* Seasonal shift: no calibration variant met the coverage floor on F3.
* The recovery cost interpretation is experimental, and recovery produced no plans on the benchmark days.
* Reconstruction confidence is uncalibrated.
* F4 is not pristine.
* There is no crew, passenger-connection or maintenance data, so those constraints are UNKNOWN.

## 9. Integration contracts and file paths
* Contract: `integration_coordination/CONTRACT.md` (v1.0.6), `CONTRACT_CHANGES.md`, `acceptance_contract.json`.
* Code: `<synced project folder>/aeronexus/packages/core/aeronexus_core/` (code only, no data).
* Serving artifacts: `AeroNexus-Confidential/models/serving/`.

## 10. Changed file ownership
No change. Claude owns `packages/core/**`, `tests/core/**` and `research/core/**`. No Codex file was edited.

## 11. Instructions for running the core
* `CoreService.from_env()` (env root = confidential workspace).
* Interpreter: `aeronexus/.venv/Scripts/python.exe`, installed via `pip install -r requirements-dev.txt`.
* Tests: `.venv/Scripts/python.exe -m pytest tests/core -q`.
* Strict gate, from `aeronexus/`:
  `AERONEXUS_FULL_ACCEPTANCE=1 python <conf>/research/core/watchdog.py --light --job-id X --mem-mb 2500 --log <conf>/runs/X.log -- "<abs>/.venv/Scripts/python.exe" -m pytest tests/test_operations_real.py -rs`
  * Use `--light` because the API takes resource_slot.lock itself. Without it the gate correctly fails with
    CORE_BUSY.
  * Use the absolute interpreter path: a relative one fails to launch silently.
  (`watchdog.py` path relative to the confidential root).
* Heavy jobs always go through the watchdog, which holds the shared slot.

## 12. Outstanding issues requiring joint integration or user decision
* DECIDED: Option B, with the user's six conditions, all implemented:
  * (1) E-CORE-03 is preserved as a negative result.
  * (2) No F4 re-specification.
  * (3) SEASONAL_SHIFT and FRESH_DATA_REQUIRED limitations on every interval.
  * (4) E-CORE-09 condition-level reliability.
  * (5) Per-cell `p_gt60_valid`, plus recovery 2x tail-stress rejection.
  * (6) The fresh-data requirement is stated in the contract and the limitations.
* OPEN FOR USER:
  * (i) DECIDED 2026-11-26: keep the baseline-delay quota (ledger E-066). The exact single-cycle screen stays an
    option. Original question: adopt the exact single-cycle screen in place of the baseline-delay quota. It costs 0.21–0.42 s, while the
    current max is 4.57 s of a 5 s budget. No loss from the quota was measured.
  * (ii) Recovery value depends on unverified cost semantics and reconstruction coverage. Both need IndiGo input.
  * (iii) Fresh-data validation, with a new period, before any operational use.
* Codex: #23, #24 and #29(a) (the p60 display rule) are open. #27 is resolved.

## 13. Process and resource audit
* Every heavy job ran under the watchdog with the shared slot: E-CORE-03, E-CORE-07h/i and CODEX-STRICT-1. Exit
  statuses are logged in `runs/` and `ledger/process_registry.jsonl`.
* Today's jobs: QUANT-REAL2/3, VENV-FULL2 (CORE_BUSY), VENV-STRICT2 (CORE_BUSY), VENV-FULL3/4, VENV-STRICT3/4 and
  E-CORE-07j.
  * All exited and are recorded in `ledger/process_registry.jsonl`.
  * The only python processes still running are the basic-memory MCP server. They are neither core nor Codex
    processes.
* Nothing was committed or pushed, and no data left this laptop.

## 14. Updated ledger references
E-044, E-045, E-046, E-047, E-048, E-049, E-050, E-051, E-052 (pre-registration), E-053 (failure), E-054, E-055,
E-CORE-03-note (post-hoc gate reading; Option B since approved), E-057/E-058 (E-CORE-09), E-059 and the two run
records (E-CORE-10), E-062 (E-CORE-07j benchmark rerun), E-063 (p60 validity tightened), E-064 (two-sided
tail stress), E-065 (env and test verification).

## 15. Recovery root cause (E-CORE-10) and quantisation bounds
* Candidates and ex-ante value:
  * All 2,546 single-cycle and per-tail-subset candidates over 10 snapshots have negative expected net value. This holds
    on two independent draw sets and deterministically.
  * Under 2x stress, it holds in all but one case.
  * The best ex-ante saving/cancel-cost ratio is 0.38–0.96.
* Search mechanics:
  * Search vs hold-out net value: corr 0.997, sign agreement 1.0.
  * The quota never excluded the ex-ante best candidate.
  * Route coupling is super-additive (joint/sum 1.0–1.21).
  * So the noise threshold, beam, quota and budget are not the cause. Abstention is justified. No threshold was
    weakened.
* Coverage:
  * 47–59% of future legs have no tail.
  * 280–580 reverse-route pairs are unchained.
  * Reconstruction coverage is the main search-space limit.
* Hindsight:
  * In 4 of 10 snapshots, 1–4 cycles were net-positive.
  * They were mostly ranked low ex ante, and their value came from disruption the forecast did not predict (January,
    consistent with the F3 under-prediction).
  * Stress did not recover them.
* Scenarios: deterministic vs stochastic saving correlation is 0.72–0.95. Savings are heavily skewed. S=4.
* Quantisation:
  * q(c)=round(1e6·c), with per-term error ≤ 0.5e-6 + |c|·2^-52.
  * Plan bound = (K + groups)·that. Optimality gap ≤ 2× the plan bound.
  * Terms above 2^52/1e6 are rejected.
  * Near ties within the bound are flagged.
  * Real days 2025-12-05 and 2026-01-14 (CYCLE K=10, LEG K=20): gap_bound/|opt| ≤ 4.6e-10, recompute_ok.
  * On 2025-12-05 the top-3 plans in both modes are EXACT equal-objective ties (`tie_with_rank`=1).
    * Their order is set by the deterministic tie-break, not by cost, and the response exposes this.
    * No distinct-cost pair falls inside the error bound (near_tie_ranks empty).
* Benchmark rerun on the final code (E-062, E-CORE-07j):
  * Network recovery max 4.635 s (93% of budget); station recovery max 3.031 s; forecast max 1.467 s.
  * Outcomes: 9 NO_IMPROVEMENT and 1 BUDGET_EXHAUSTED.
  * The tail-stress stage was never reached on a real day, so its real-day cost is UNMEASURED. It runs only for
    finalists, inside the finalist time guard.
* The 2× factor covers the E-CORE-09 miscalibration ratios (0.62–1.75 at p75) except the single worst group (2.27×,
  cell 402), which is already served as invalid.
  * Exactness is relative to the formulation and its unverified solver units only. It is not optimal in currency and
    not network-optimal.
