# AeroNexus research guide

This is the single entry point to the research and experimentation behind AeroNexus: cancellation prioritisation for
an airline operations control centre, with delay forecasting and propagation as supporting capabilities.

**Publication rule (team decision, 2026-11-26).** This folder holds code, sanitised reports, the experiment ledger and
**aggregate** evaluation metrics. It does not hold:
- partner cost parameters;
- raw source column headers;
- per-flight or per-case rows;
- models;
- data.

Sanitisation replaced the following:
- absolute objective totals (which on small fixtures reveal cost parameters) → `[abs-cost]`;
- restricted terms → `[restricted]`;
- local paths → `<CONFIDENTIAL_ROOT>` / `<RAW_DATA_DIR>` / `<REPO>`.

Report headers that still say "CONFIDENTIAL — local only" describe the original. The copy here is the sanitised one.
Everything withheld is listed with SHA-256 in [LOCAL_ONLY_MANIFEST.md](LOCAL_ONLY_MANIFEST.md).
`python scripts/publication_scan.py research` must report 0 findings before any change here is committed.

## 1. Problem and hypotheses

When weather, ATC or a closure forces the operator to cut capacity at a station, the controller has to decide *which*
flights or rotations to cancel, and must understand how delay will propagate through the rest of the network.

| id | hypothesis | outcome |
|---|---|---|
| H1 | ML predicts *which* flights the operator cancels better than simple rules | **Rejected.** No gain over "routes cut in the last 7 days": ΔP@k +0.007, 95 % CI [−0.018, +0.027]. |
| H2 | Given a controller cut target, an exact optimiser finds lower-cost plans than a frequency-first rule | **Supported, within the configured cost model.** Optimiser is lower in 16.7 % of 1,529 solved cases and never higher. Pooled reduction is 9.05 % over all cases and 28.4 % where lower. |
| H3 | Next-departure delay is forecastable once the incoming arrival is known | **Supported.** MAE 7.2 min, vs 9.8 for the calibrated physical rule and 16.5 for predict-0. Gain is −2.55 min [−2.62, −2.49] and holds in all 4 quarterly folds. |
| H4 | ML adds value for day-ahead arrival delay and P(>15 min) | **Rejected** (negative result, kept). Day-ahead gains only 1.3 min over flight history. |
| H5 | Tail-chain replay reproduces network delay given the true primary delays | **Supported.** Daily mean delay correlates at 0.99; OTP15 error 2.6 pp. |
| H6 | Aircraft rotation can be reconstructed where tails are missing | **Partially supported.** Top-1 rises 0.59 → 0.67 on disruption masks, and accuracy is ≥ 0.94 at 50 % coverage with abstention. Served as PARTIAL. |
| H7 | The pre-existing recovery engine is usable on real data | **Rejected.** It shows a +13 min bias, force-cancels operated legs and starves of candidates. It was replaced by the experimental recovery search, which abstains when it cannot improve. |

## 2. Data

The source is one operator's leg-level extract for FY24–26: about 1.59 M legs, with delay slots, crew-qualification
counts and a curfew table. Raw files are read-only and never leave the confidential root.

Data findings are recorded in `ledger/data.jsonl` (D-001 … D-011):
- cancelled legs carry seats = 0;
- cancellations come in cycles, with the reverse leg also cancelled in 88.6 % of cases;
- the next departure delay is approximately max(0, incoming arrival delay − (ground time − 35 min));
- the cancel rate and fleet mix shift between years;
- part of the extreme-delay tail is a data artefact;
- timestamps are 99.76 % chain-consistent.

Absent from the data, and never invented: crew rosters, passenger connections, maintenance, slots, weather and
planned rotations. Every capability that would need them reports `UNAVAILABLE` or `PARTIAL`. Data requests are in
`reports/J_data_requirements_v2.md`.

## 3. Methodology

Discipline:
- The ledger (`ledger/`) is append-only: experiments, decisions, failures and assumptions, each with a reproduce
  command.
- Protocols are pre-registered before full runs (E-025/E-026).
- Folds are time-ordered quarterly.
- Results carry bootstrap confidence intervals and negative controls.
- Prediction, policy imitation, optimisation and business impact are kept separate.

Maths and optimisation (`reports/D_optimization_report.md`, `reports/handoff_methods_v1.md`):
- **Cut allocation.** Choose exactly K admissible units (single legs, or schedule-paired out-and-back cycles at a
  station within a window) that minimise the configured cancellation cost. The cost is a per-leg base term plus a
  load term, with a frequency-dependent route reduction that is capped.
- **Why the greedy is exact.** Under this objective the greedy rule is exact. It was checked by exhaustive enumeration
  (121/121 instances, up to 17,205 subsets each) and against CP-SAT (1,730/1,730 instances, 100 % equal).
- **Alternatives.** The served allocator enumerates the exact k-best alternatives.
- **Independent verification.** A separate verifier re-derives the units from raw legs and recomputes the objective
  from a flat leg list (`packages/core/aeronexus_core/verification/allocation.py`).
- **Propagation.** Deterministic tail-chain replay, using the buffer-absorption rule calibrated as the physical
  baseline.
- **Forecasting.** LightGBM (L1 objective) with horizon-tagged features. The served model is a hybrid of the physical
  rule and an ML residual, with split-conformal calibration of the tails (D3c / D1; CORE_03, CORE_09).

## 4. Experiments by stage

| stage | what | where |
|---|---|---|
| **Initial** (Phase 1, 2026-11-25) | EDA; event catalogue; C1 cancellation-selection ML; R1 reconstruction; O1/O2 cut-target vs actual | `scripts/phase1/`, `results/C1_*`, `R1_*`, `O1v2_*`, `O2_*` |
| **Improved** (Phase 2) | W1 passenger/capacity; W2 delay ML (D1–D4, C15); W4 engine profiling; W5 optimiser verification; W6 replay; W7 recovery; R2 reconstruction; C1 follow-up | `results/W*`, `R2_*`, `C1_followup`, `reports/A–L` |
| **Final serving** (core, 2026-11-26) | sha256-pinned serving bundle; tail calibration; re-validation; parity kernel vs research code; reconstruction; facade benchmarks; pair reliability; P60 calibration; recovery root cause | `scripts/core/`, `results/CORE_01 … CORE_10` |
| **Retrospective** | Optimiser vs frequency-first and vs the operator's actual cuts on historical days, under the *configured* cost model | `results/O1v2_*`, `O2_*`, `student_track/cost_eval_*`, `eval_summary/` |
| **Independent** | Exhaustive enumeration, CP-SAT cross-check, independent cost recompute (ST-01…04), hand-written fixtures, parity kernel | `results/W5_opt_verify`, `student_track/independent_*`, `handcrafted.json`, `CORE_05_parity` |
| **Prospective** | **None performed.** Every test period has been inspected at least once. A pristine prospective claim needs a fresh extract. | — |

"Independently reproduced" means that only where a second implementation recomputed the result: W5, ST-01…04 and
CORE_05. Elsewhere the saved result was re-inspected, not re-run.

## 5. Model and algorithm comparison register

| task | candidates | chosen | why / why not |
|---|---|---|---|
| Next-departure delay (incoming known) | predict-0; flight history; calibrated physical rule; LightGBM L1; hybrid | **hybrid (D3c)** | Best MAE (7.23 vs 9.78 physical) in all folds |
| Day-ahead departure delay (D1) | history; LightGBM | LightGBM, advisory only | 15.0 vs 16.3 MAE: small gain |
| Arrival delay, P(>15) | rules; ML | rules | ML adds nothing (negative result) |
| Which flights get cancelled | random; persistence; gradient boosting | none served | ML does not beat persistence (C1 v2, C1 follow-up) |
| Cut allocation | greedy; CP-SAT; exhaustive; frequency-first | exact k-best + independent verifier | Exact, about 40 ms median, verifiable |
| Propagation | M1 / M2 / M2o replay | tail-chain replay | Correlation 0.99 on daily mean delay |
| Rotation reconstruction | R1 (5 methods); R2 with type constraint and abstention | R2, PARTIAL | Accuracy acceptable only with abstention |
| Network recovery | legacy engine; experimental search | experimental search, abstaining | Legacy biased and starved (W4/W7, CORE_10) |

Full model tables: `reports/C_model_benchmark.md`, `results/W2_delay/metrics.csv`.

## 6. Headline numbers (all retrospective; all under the configured cost model)

- **Cost evaluation:** 1,600 stratified cases (seed 20261126).
  - Outcomes: 1,529 OK, 68 infeasible targets, 3 abstentions.
  - The optimiser beats frequency-first in 16.7 % of cases and is never worse.
  - Relative gap when better: median 32 %, max 69 %.
  - Every objective was recomputed independently.
  - Source: `results/student_track/cost_eval_reconciled_summary.json`.
- **Operator comparison:** the operator's actual cuts cost about 1.37× the model optimum; a frequency rule reaches
  1.21×. This measures what the cost model omits, not operator error.
- **Release end-to-end (2026-11-26, real data, loopback API):**
  - LEG K=5 plan costs 31 % of frequency-first.
  - CYCLE K=5 costs 42 %.
  - Both are independently verified, receipt-bound and recorded by a controller.
- **Sustained operation (finding C, 56 requests):**
  - Day caches are now capped at 8 days; before the fix they had reached 14 and were still growing.
  - Peak RSS 707.8 MiB vs 734.9 MiB before; final RSS 635.9 vs 663.5 MiB.
  - Median latency unchanged: recovery 1.72 s, forecast 1.36 s.

## 7. Limitations

- Cost parameters' units and semantics are unconfirmed (J#4). For that reason the delay-vs-cancel break-even spans
  2–893 min, and no delay-vs-cancel recommendation is made.
- There is no crew, connection, maintenance, slot or weather data. Cycles are paired by schedule; aircraft continuity
  is reported, not assumed.
- Forecast intervals under-covered before calibration. The serving cells that P60 flagged as miscalibrated are listed
  in `results/CORE_09_p60`.
- There is no prospective validation (see §4).

## 8. Reproduction

1. Install: `pip install -r requirements-dev.txt`.
2. Point `AERONEXUS_CONFIDENTIAL_ROOT` at an authorised copy of the confidential root (default
   `~/AeroNexus-Confidential`).
3. Run the scripts from the repo root, for example `python research/scripts/core/revalidate.py`.

Scripts resolve the repo from their own location and the data root from the environment. Heavy runs take the shared
compute-slot lock (`aeronexus_data.resources.compute_slot`). The product pipelines live in `pipelines/`; the
`research/scripts/` copies are the historical versions that produced the recorded results. Without the confidential
root the scripts cannot run. Only their syntax and imports are checked in CI.

## 9. File map

```
research/
  README.md                this guide
  LOCAL_ONLY_MANIFEST.md   withheld artifacts with SHA-256
  scripts/phase1/          initial research (EDA, C1, O1/O2, R1/R2, W1–W7 drivers)
  scripts/core/            serving-core validation (CORE_01–10, smoke, parity)
  scripts/diag/            reconciliation and diagnostics
  scripts/evaluation/      student-track cost evaluation and probes
  scripts/release/         release end-to-end drivers
  results/<experiment>/    sanitised aggregate summaries
  reports/                 Phase-2 reports A–L, executive summary, data requirements, traceability, handoff
  ledger/                  append-only experiment / decision / failure / assumption ledger (sanitised)
```
