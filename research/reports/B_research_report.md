# B. Full research report — Phase II (CONFIDENTIAL, local only)

Data: IndiGo leg extract FY24-25 + FY25-26 (1,586,162 legs; canonical `legs_v1_1`). All work was done locally, natively and
single-machine (8 cores, 16 GB, no GPU). Every experiment is in `ledger/experiments.jsonl` with code version, seed, results path
and reproduce command. Failures and corrections are in `ledger/failures.jsonl` and `ledger/decisions.jsonl`.

## B0. Methodology and honesty conventions
* **Test-period status.** FY25-26 was inspected in Phase I (EDA, events, O1/C1). Phase II pre-registered its designs and
  amendments before seeing full results (A1/A2 for W2; ledger timestamps), but **no Phase II result is a pristine
  prospective test**. Pristine validation needs a new extract (H S2).
* **Categories** follow the ledger: directly_observed, experimentally_validated, inferred, hypothesized, unverified.
  "Post hoc" analyses are labelled as such.
* **Retrospective vs decision-time.** Any use of same-day realised information is marked (e.g. W6 M2/M2o, C1 ACTUAL).
* **Imitation ≠ optimality.** IndiGo's historical choices are labels for imitation and ranking, not ground truth for good decisions.

## B1. W0 correctness and reproducibility
* Phase I results were re-run and reproduced identically (review-2 checks).
* Phase I claims corrected (decisions ledger):
  * R1 accuracy is not a lower bound (it used the operated tail and a mass proxy).
  * The C1 shuffled control kept true-label history and is superseded by the recomputed-history control.
  * The greedy exactness claim is scoped to the separable cut-target model.
  * The "largest event" is defined per analysis.
* Process supervision: job registry (`ledger/process_registry.jsonl`), heartbeats, watchdog classes, atomic writes and unit checkpoints (`research/runtime.py`). One unproductive job (o_verify v1) was killed, logged and fixed.

## B2. W1 data foundation
* **Timestamps (E-P2-W1-01).** Tail-chain consistency: 99.756 % of chained legs are consistent. 12,999 legs were corrected with high
  confidence, 3,702 are unresolved and 438 are untestable. Departures ≥ 180 min late are 0.597 % raw vs 0.472 % on verified legs only:
  the extreme-delay tail is partly a data artefact.
* **Passengers/capacity (E-P2-W1-02).** pax_booked is missing for all of 2024-04 and 41.8 % of 2024-05. seats = 0 on 23,224 legs,
  19,561 of them cancelled. The booked load factor of cancelled legs (0.732) is lower than that of operated legs (0.857); the booking-snapshot timing is unknown (J#5).
  pax_checked > pax_booked on 14.2 % of legs, so its semantics are unverified.
* **Feature catalogue** with decision horizons H0/H1/H2/POST: `handoff/feature_catalogue_v1.md`. Rotation-derived features
  (sched_turn, leg_seq, prev_origin) are H1 because they use the as-operated tail. D1 (H0) uses none of them.
* **Survivorship.** Cancelled legs have no tail and no actual times. All chain features and delay models are conditional on operating.

## B3. W2 delay ML (D1–D5)
Full tables are in report C. Four rolling quarterly folds over FY25-26, 0.79 M test legs, pre-registered (amendments A1/A2).

| Task (horizon) | Best model | Pooled MAE | Best baseline | ΔMAE, 95 % CI (day blocks) | Verdict |
|---|---|---|---|---|---|
| D3c next departure (H1) | hybrid (physical + LightGBM residual) | 7.23 | physical rule 9.78 | −2.55 [−2.62, −2.49] | **ML wins in every fold** |
| D1 day-ahead (H0) | LightGBM-L1 | 15.01 | flight history 16.33 | −1.32 [−1.59, −1.08] | small real gain; worse on y ≥ 60 |
| D2 arrival (H2) | ridge | 7.40 | dep + hist block 7.42 | −0.025 | **no practical gain** |
| C15 P(>15) at H0 | — | PR-AUC 0.474 | history 0.500 | — | **negative: history wins** |
| C15 P(>15) at H1 | LightGBM | PR-AUC 0.879, ECE 0.008 | history 0.498 | — | strong |

* D3 with same-day station features (7.07) is only 0.15 min better than D3c, so the simpler D3c is recommended.
* The 80 % quantile intervals cover 75 %, and only 11–57 % on delays ≥ 60 min. They need conformal recalibration.
* D4 recursion: MAE rises from 6.75 at depth 1 to 15.3 at depth 5 (oracle one-step ≈ 7), because errors compound. Use
  scenarios, not a point recursion, beyond 2–3 legs.
* Screening (F4): LightGBM is not beaten by CatBoost, XGBoost, MLP, RF or ExtraTrees.
* One crash (MLPRegressor argument) occurred in the screening stage. It was fixed and the job resumed from checkpoints;
  the failure is ledgered.

## B4. Cancellation ML follow-up (E-P2-C1-01, E-P2-C1-02 post hoc)
Problem framings are kept separate: (A) general cancellation risk, (B) conditional ranking given that k cancellations happen at
(date, station), i.e. imitation of IndiGo's choice, and (C) optimisation, which belongs to W5/W7.
Split: train < 2025-07-01, test ≥ 2025-07-01 (1,162 test groups). Decision-time-safe features only (ac_type_planned and pax banned).

| Ranker (B, all groups) | P@k |
|---|---|
| random / base rate | 0.172 |
| C1v2-like LightGBM (structure + 180-day history) | 0.227 |
| route cancel rate, 180 d | 0.284 |
| route cancel rate, 7 d (row-order ties) | 0.383 |
| route cancel rate, 7 d (random tie-break, 20 seeds) | **0.3875 ± 0.003** |
| EWMA half-life 14 d | 0.380 |
| LightGBM (structure + 10 persistence features) | 0.387 |
| logistic regression (same features) | **0.390** |

* Best model − best persistence (logreg − rt_rate_7, day-block bootstrap, 166 days): **+0.007, 95 % CI [−0.018, +0.027]**.
  With random tie-breaks the gap is about +0.002. **No detectable gain over short-window persistence.** The discretionary
  subset (closed destinations removed) gives the same picture: +0.011, CI [−0.013, +0.029].
* Phase I's C1v2 used a 180-day window. Short windows (7 d) are far stronger: recent cancellations on a route are the dominant signal.
* Negative control (labels permuted within groups over the whole period, all history features recomputed, 3 seeds): LightGBM
  P@k 0.167–0.172 vs base 0.172. There is no leakage path through the pipeline.
* General risk (A, all flights, base rate 1.83 %): PR-AUC 7-day rate 0.256, logreg 0.221, LightGBM 0.191. Persistence wins here too.
* Per event: performance is driven by large events (EV-024: 7-day rate 0.86). On small events all rankers are near random.
* Owner-null legs have no cancellations and are excluded, so they are not a label proxy.
**Conclusion (negative result, accepted).** On this extract, cancellation-choice imitation is essentially "keep cutting the
routes you cut last week". ML adds nothing measurable. A risk ranking can still be shown as advisory context (ADR-P2-8).

## B5. W3 reconstruction R2 (E-P2-W3-R2)
Masks: single, round-trip, mass, station closure, segment. 250 day-mask units, normal and disruption days.
R2 = global assignment with a type-family constraint and a slack term; R1 = Phase I global matching.

| Disruption days | R1 top-1 | R2 top-1 | R2 top-3 | R2 ECE |
|---|---|---|---|---|
| single | 0.819 | 0.854 | 0.901 | 0.044 |
| round-trip | 0.630 | 0.710 | 0.855 | 0.050 |
| mass | 0.588 | 0.672 | 0.808 | 0.112 |
| closure | 0.690 | 0.862 | 0.948 | 0.096 |

* The type constraint excludes the true tail in 3–6 % of units ("truth in feasible" 0.94–0.97), so it is not perfectly safe.
* Abstention works. At 50 % coverage accuracy is ≥ 0.94 under every mask. At 80 % coverage it is 0.82 (disruption, mass).
* Pairing rule check over 103,277 pairs: the earliest eligible return is flown by the same tail 80.6 % of the time, and a same-tail return exists 90.6 % of the time.
  At small stations (≤ 20 departures) the rule holds only 64 %. The O1 cycle definition is an approximation there.
* Solve time is ≈ 0.5–2.2 s per day.

## B6. W4 engine profiling — see E §E3 and F.
## B7. W5 optimisation verification and cost semantics — see D.
## B8. W6 historical simulator validation — see E.
## B9. W7 comparative recovery — see D.

## B10. Robustness and adversarial review
Each headline claim, the strongest objection to it, and what was done about it.

| Claim | Strongest objection | Check performed | Verdict |
|---|---|---|---|
| Greedy is exact for the cut-target model (D2) | Exactness only on small instances | Exhaustive enumeration 121/121 + 6 boundary fixtures + CP-SAT 1,730/1,730 (Phase I) | holds **for the separable model only**; says nothing about network-coupled recovery |
| IndiGo ≈ 1.37× model optimum (D4 O2) | Model omits crew/aircraft/slots; closed destinations inflate ACTUAL | Forced cycles pinned; load-weight ×0/×1/×5 sensitivity; day-block CI | holds as "cost under this model"; **not** evidence IndiGo chose badly; flips with unverified units (J#4) |
| Delay-vs-cancel break-even | Unit of delay cost unknown | Three readings computed | **undetermined** (2 min to 893 min); no recommendation until J#4 answered |
| C1: ML adds nothing over 7-day persistence | Tie-break artefact; leakage; small-event dilution | Random tie-break (20 seeds); recomputed-history negative control (3 seeds, at base rate); discretionary subset; per-event | negative result **robust** |
| Propagation mechanics are right (W6) | M2/M2o use future information | M1 decision-time mode reported separately; params fitted on FY24-25 only; event-day subset | holds for propagation; decision-time accuracy limited by primary-delay forecasting |
| Engine fidelity (W4) | Placeholder crews, no connections, contended timing, forced-leg scoring | Labelled placeholders; forced legs excluded; idle rerun; min-turn sweep marked post hoc | engine is **biased** (+13 min normal day) and over-cancels on event days; candidate starvation confirmed |
| R2 reconstruction gains (W3) | Type constraint can exclude truth | "truth in feasible" reported (0.94–0.97); abstention curves | gains hold; 3–6 % irreducible error from the constraint |
| W2 ML beats baselines (C) | Pooled gain driven by one quarter; event days; leakage via same-day features | Per-fold table; day- and week-block bootstrap; D3c without same-day features; event/non-event split; feature horizons audited in catalogue | see C2/C3 — reported per fold, not only pooled |
| Data quality | Extreme delays partly timestamp errors | W1 chain-consistency; unresolved legs excluded from training/eval | extreme-tail metrics (y ≥ 180) carry residual artefact risk |

**Untested by design (needs IndiGo data, J register):** crew legality, connections, maintenance, slots/curfews, weather. Any
claim that depends on them is labelled hypothesized or unverified. **Threat to validity common to all Phase II results:** the
same 2 FY extract was used for exploration and evaluation; only a fresh extract (H S2) gives a pristine test.
