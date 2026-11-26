# AeroNexus research ledger (CONFIDENTIAL — local only)

## data (11)

| id | when | title | status | category |
|---|---|---|---|---|
| D-001 | 2026-11-25T19:36 | Data foundation v1 built | built | directly_observed |
| D-002 | 2026-11-25T19:43 | Cancelled legs carry seats=0 (98.7%) and REG null; capacity must come from planned type |  | directly_observed |
| D-003 | 2026-11-25T19:43 | Cancellations come in cycles: reverse leg also cancelled same day for 88.6% overall, 80-98% per event |  | directly_observed |
| D-004 | 2026-11-25T19:43 | Delay propagation is buffer-absorbed: next dep delay ~= max(0, incoming arr delay - (ground time - 35 min)) |  | experimentally_validated |
| D-005 | 2026-11-25T19:43 | Distribution shift FY24-25 -> FY25-26: cancel rate 0.89% -> 1.61%, A321 share 28% -> 38% |  | directly_observed |
| D-006 | 2026-11-25T19:43 | Cancellation total 19,818 = 18,552 6E-owned + 1,266 wet-lease (6Y,QR,XC,N0,TK,FH); svc J 14,555, Z 3,022, Y 2, |  | directly_observed |
| D-007 | 2026-11-25T19:50 | legs v1.1: midnight-crossing 'EARLY' rows reinterpreted as late departures (chain-validated); is_int from ICAO |  | experimentally_validated |
| D-008 | 2026-11-25T21:16 | SUPERSEDES the J-only events v2 run (13 events): final events v2 uses svc J/Y/Z (24 events) |  | experimentally_validated |
| D-009 | 2026-11-25T21:16 | reports/eda/eda_v1.json now contains the v1.1 rerun; v1 values preserved only in ledger |  | directly_observed |
| D-010 | 2026-11-25T22:14 | Delay feature table v1 (horizon-tagged) |  | directly_observed |
| D-011 | 2026-11-25T22:16 | Delay feature table v1 (horizon-tagged) |  | directly_observed |

## experiments (43)

| id | when | title | status | category |
|---|---|---|---|---|
| E-001 | 2026-11-25T19:36 | F1 time semantics probe | completed | experimentally_validated |
| E-002 | 2026-11-25T19:36 | F2 delay resolution, multi-record keys, curfew & crew forensics | completed | experimentally_validated |
| E-003 | 2026-11-25T19:41 | EDA v1 (network, OTP, delay anatomy, propagation, cancellations, pax, turns, shift) | completed | directly_observed |
| E-004 | 2026-11-25T19:42 | Disruption event catalogue v1 | completed | directly_observed |
| E-005 | 2026-11-25T19:43 | EDA v1 note: who_is_cancelled load_factor 'Infinity' is the seats=0 artefact, not a computation bug | completed | directly_observed |
| E-006 | 2026-11-25T19:43 | R1 tail reconstruction: 5 methods x 4 masks x normal/disruption days | completed | experimentally_validated |
| E-007 | 2026-11-25T19:50 | C1 station-day conditional cancellation selection (P@k given k) | completed | experimentally_validated |
| E-008 | 2026-11-25T19:52 | C1 interpretation + per-event breakdown (supersedes headline reading of C1 record) | completed | experimentally_validated |
| E-009 | 2026-11-25T19:52 | Disruption event catalogue v2 (J only, v1.1) | completed | directly_observed |
| E-010 | 2026-11-25T19:53 | Disruption event catalogue v2 (J/Y/Z, v1.1, non-event baseline) | completed | directly_observed |
| E-011 | 2026-11-25T19:54 | EDA v1 (network, OTP, delay anatomy, propagation, cancellations, pax, turns, shift) | completed | directly_observed |
| E-012 | 2026-11-25T19:55 | EDA rerun on legs v1.1 (supersedes v1 delay/OTP/propagation numbers) | completed | directly_observed |
| E-013 | 2026-11-25T19:56 | EDA extra: booked>seats, missingness profile, curfew time-zone test | completed | experimentally_validated |
| E-014 | 2026-11-25T20:00 | C1 v2 station-day conditional cancellation selection (P@k given k; J/Y/Z, v1.1) | completed | experimentally_validated |
| E-015 | 2026-11-25T20:02 | C1 v2 verdict: ML does not robustly beat a route-persistence rule for which-flight selection | completed | experimentally_validated |
| E-016 | 2026-11-25T20:58 | O1 v2 cut-target cycle cancellation vs IndiGo actual (modelled, retrospective) | completed | experimentally_validated |
| E-017 | 2026-11-25T20:59 | O1 v2 interpretation | completed | experimentally_validated |
| E-018 | 2026-11-25T21:11 | O2 cut-target, closed destinations fixed (>=80% dep cancelled network-wide) | completed | experimentally_validated |
| E-019 | 2026-11-25T21:12 | O2 interpretation: discretionary cuts (closed destinations fixed) | completed | experimentally_validated |
| E-020 | 2026-11-25T21:16 | Review-2 verification checks | completed | experimentally_validated |
| E-021 | 2026-11-25T21:29 | O2 cut-target, closed destinations fixed (>=80% dep cancelled network-wide) | completed | experimentally_validated |
| E-022 | 2026-11-25T21:30 | O2 floor-5 (post hoc) interpretation - supersedes the 32% headline of O2 | completed | experimentally_validated |
| E-023 | 2026-11-25T22:13 | W1 timestamp confidence categories and >12h delay test | completed | experimentally_validated |
| E-024 | 2026-11-25T22:15 | O1 v1 cut-target cycle cancellation (FAILED RUN, retro-recorded) | failed | experimentally_validated |
| E-025 | 2026-11-25T22:23 | W2 delay ML protocol amendments A1/A2 (smoke-test driven, before any full result) | registered | experimentally_validated |
| E-026 | 2026-11-25T22:23 | W2 delay ML pre-registration (D1/D2/D3/D3c/D4/C15) | registered | experimentally_validated |
| E-027 | 2026-11-25T22:26 | W5 independent verification of restricted greedy optimiser (leg-level cost, exhaustive enumeration, fixtures) | completed | experimentally_validated |
| E-028 | 2026-11-25T22:29 | W6 historical replay fidelity of tail-chain delay propagation (M1/M2/M2o, rule test) | completed | experimentally_validated |
| E-029 | 2026-11-25T22:30 | W5 independent verification of restricted greedy optimiser (leg-level cost, exhaustive enumeration, fixtures) | completed | experimentally_validated |
| E-030 | 2026-11-25T22:31 | R2 aircraft reconstruction: correlated masks, type constraint, top-k, calibration, abstention; cycle pairing v | completed | experimentally_validated |
| E-031 | 2026-11-25T22:33 | W5 independent verification of restricted greedy optimiser (leg-level cost, exhaustive enumeration, fixtures) | completed | experimentally_validated |
| E-032 | 2026-11-25T22:38 | W1 passenger/capacity missingness, plausibility and survivorship | completed | directly_observed |
| E-033 | 2026-11-25T22:38 | W4 engine profiling and fidelity on restricted real-data instance (no crews/connections) | completed | experimentally_validated |
| E-034 | 2026-11-25T22:38 | W1 passenger/capacity missingness, plausibility and survivorship | completed | directly_observed |
| E-035 | 2026-11-25T22:40 | W5 cost-semantics registry (55 parameters) and mode assessment | completed | inferred |
| E-036 | 2026-11-25T22:47 | C1 follow-up: leakage-controlled ML vs strong persistence; general risk vs conditional ranking; recomputed-his | completed | experimentally_validated |
| E-037 | 2026-11-25T22:48 | W5 cost-semantics registry (55 parameters) and mode assessment | completed | inferred |
| E-038 | 2026-11-25T22:50 | R2 aircraft reconstruction: correlated masks, type constraint, top-k, calibration, abstention; cycle pairing v | completed | experimentally_validated |
| E-039 | 2026-11-25T22:54 | C1 follow-up POST HOC: persistence tie-breaking sensitivity + owner-null proxy check | completed | experimentally_validated |
| E-040 | 2026-11-25T23:06 | W7 comparative recovery (controller-directed): ACTUAL/OPT/RANDOM/LOWLOAD/FREQ/PERSIST + delay-vs-cancel break- | completed | experimentally_validated |
| E-041 | 2026-11-26T00:01 | W4 engine profiling and fidelity on restricted real-data instance (no crews/connections) | completed | experimentally_validated |
| E-042 | 2026-11-26T00:01 | W2 delay ML pre-registration (D1/D2/D3/D3c/D4/C15) | registered | experimentally_validated |
| E-043 | 2026-11-26T00:40 | W2 delay ML four-fold run + evaluation (E-P2-W2-01 completed, E-P2-W2-02 eval) | completed | experimentally_validated |

## decisions (17)

| id | when | title | status | category |
|---|---|---|---|---|
| DEC-001 | 2026-11-25T19:36 | Confidential workspace outside synced folders | approved | user_decision |
| DEC-002 | 2026-11-25T19:36 | Real data only; missing data documented as requirements, not synthesized | approved | user_decision |
| DEC-003 | 2026-11-25T19:36 | Delay>=720 min in the mod-1440 Delay field is read as an early departure | experimentally_validated | experimentally_validated |
| DEC-004 | 2026-11-25T19:44 | Optimiser decides at cycle level (station out-and-back) without requiring tail identity of cancelled legs; tai | proposed | recommendation |
| DEC-005 | 2026-11-25T19:53 | Event catalogue v2 rule: scheduled-pax cancellations (J/Y/Z) >= max(50, median+5*MAD of last 28 non-event days | approved | engineering_assumption |
| DEC-006 | 2026-11-25T19:56 | Amend cycle-level optimiser decision: R1 mass-mask accuracy (0.63-0.72) is a LOWER BOUND; P_line is prospectiv | proposed | recommendation |
| DEC-007 | 2026-11-25T22:15 | W0 correction batch 2026-11-25 Phase II: execution vs ledger timestamps | approved | engineering_assumption |
| DEC-008 | 2026-11-25T22:15 | Pre-registered vs post-hoc classification of Phase I experiments | approved | engineering_assumption |
| DEC-009 | 2026-11-25T22:15 | CORRECTION: R1 heavy-masking accuracy is not a lower bound | approved | recommendation |
| DEC-010 | 2026-11-25T22:15 | CORRECTION: scope of the greedy exactness claim (O1/O2) | approved | recommendation |
| DEC-011 | 2026-11-25T22:15 | CORRECTION: 'largest event' was defined differently across experiments | approved | recommendation |
| DEC-012 | 2026-11-25T22:15 | Clarification: service-type and wet-lease inclusion per experiment | approved | recommendation |
| DEC-013 | 2026-11-25T22:15 | Note: C1 shuffled-label control limitation | approved | recommendation |
| DEC-014 | 2026-11-25T22:38 | W1 pax first run superseded |  | directly_observed |
| DEC-015 | 2026-11-25T22:39 | Engine has no crew-agnostic mode |  | experimentally_validated |
| DEC-016 | 2026-11-25T22:48 | W5 cost registry reclassification |  | inferred |
| DEC-017 | 2026-11-26T00:40 | W2 reporting: screening models separated from pooled tables; D3c recommended over D3 |  | inferred |

## assumptions (10)

| id | when | title | status | category |
|---|---|---|---|---|
| A-001 | 2026-11-25T19:36 | Q-family [restricted]s mean fog/low visibility | hypothesized | hypothesized |
| A-002 | 2026-11-25T19:36 | RA/RB delay codes are reactionary (knock-on) delay | hypothesized | hypothesized |
| A-003 | 2026-11-25T19:36 | TYPE Y/Z legs are planned schedule changes, not disruption cancellations | hypothesized | hypothesized |
| A-004 | 2026-11-25T19:36 | Curfew times are local airport time | unverified | unverified |
| A-005 | 2026-11-25T19:36 | Solver cost values are INR and additive per flight | unverified | unverified |
| A-006 | 2026-11-25T19:36 | Crew qualification codes CP=captain, FO=first officer, CA/LD=cabin | hypothesized | hypothesized |
| A-007 | 2026-11-25T19:52 | Booked-pax on cancelled legs is mostly a pre-cancellation count | hypothesized | hypothesized |
| A-008 | 2026-11-25T19:53 | SUPERSEDES A-003: svc types Y/Z are how Q1-Q3 FY24-25 encode CANCELLED scheduled passenger flights (not planne | experimentally_validated | experimentally_validated |
| A-009 | 2026-11-25T19:56 | Curfew/restriction times are IST (local) | hypothesized | hypothesized |
| A-010 | 2026-11-25T22:15 | Delays >12 h are read as early departures by the mod-1440 rule (DEC-003 limitation) | experimentally_validated | experimentally_validated |

## failures (23)

| id | when | title | status | category |
|---|---|---|---|---|
| F-001 | 2026-11-25T19:36 | Confidential raw data synced to a cloud-synced folder | open |  |
| F-002 | 2026-11-25T19:36 | Spec/plan docs with confidential aggregates were written into the Drive-synced repo | contained |  |
| F-003 | 2026-11-25T19:36 | Profiling scratch parquet of all raw rows in session scratchpad (AppData Temp) | contained |  |
| F-004 | 2026-11-25T19:36 | Engine large-day budget blowout (pre-existing) | open |  |
| F-005 | 2026-11-25T19:38 | Earlier probe reported 44,446 duplicate crew rows: artifact of my own bug | corrected |  |
| F-006 | 2026-11-25T19:38 | Cost PDF parser missed 2 of 57 solver lines | open |  |
| F-007 | 2026-11-25T19:44 | R1 first run crashed: tz-aware canonical times vs naive window sentinels | fixed |  |
| F-008 | 2026-11-25T19:52 | EARLY-field midnight bug in legs v1 (4,675 legs got ~-1300 min delays) | fixed |  |
| F-009 | 2026-11-25T19:52 | Event catalogue v1 docstring says merge gap 1 day but code merges gaps up to 2; no svc/owner filter | open |  |
| F-010 | 2026-11-25T20:00 | F-001 update: Drive sync of <synced project folder> removed by user | partially_contained |  |
| F-011 | 2026-11-25T20:46 | F-001 closed by user: Drive sync removed and Drive cloud copies deleted | closed_by_user |  |
| F-012 | 2026-11-25T20:46 | O1 v2 first run timed out (exit 124 at 50 min, no output) | fixed |  |
| F-013 | 2026-11-25T21:16 | ac_type_planned coding differs between Y/Z (base types) and J (subtypes) -> label proxy in C1 training | contained |  |
| F-014 | 2026-11-25T21:17 | F-003 closed: scratch all.parquet (raw rows, 70 MB) deleted from session scratchpad | closed |  |
| F-015 | 2026-11-25T22:29 | W6 replay first run failed in metrics stage (pandas boolean index alignment) | fixed |  |
| F-016 | 2026-11-25T22:39 | W4: engine returns do-nothing on disruption day 2025-12-05 (restricted instance) |  | experimentally_validated |
| F-017 | 2026-11-25T22:48 | W4 smoke crash 1: cfg.hash is a property, not callable |  | directly_observed |
| F-018 | 2026-11-25T22:48 | W4 smoke crash 2: DataFrame column named std shadows DataFrame.std method |  | directly_observed |
| F-019 | 2026-11-25T22:48 | W4 smoke 3: all 2,081 legs force-cancelled (engine requires crews) |  | directly_observed |
| F-020 | 2026-11-25T22:48 | W4 smoke 4: one tail flew two types -> placeholder crew not rated |  | directly_observed |
| F-021 | 2026-11-25T22:48 | W4 first full run: fidelity scored CANCELLED_FORCED legs (delay_min=0) as predictions |  | directly_observed |
| F-022 | 2026-11-25T22:48 | W4 first full run: latency measured under CPU contention (4 concurrent jobs) |  | directly_observed |
| F-023 | 2026-11-26T00:01 | W2 full run crashed in F4 screening (MLPRegressor positional arg) |  | directly_observed |

## requirements (1)

| id | when | title | status | category |
|---|---|---|---|---|
| R-001 | 2026-11-25T19:44 | Data requirement: planned tail assignment (rotation plan) for cancelled legs |  | blocked |
