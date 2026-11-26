# F. Performance report (CONFIDENTIAL)

Hardware: 8 physical / 16 logical cores, 16.5 GB RAM, no GPU, Python 3.11. Engine timings are single-threaded on an
**idle machine** (W4 rerun, 2026-11-26). The first W4 run under 4-job contention is superseded (failure record).

## F1. Engine (`aeronexus_core`) on restricted real-data instances — normal day 2026-03-02

| Tails | Legs | Forecast (s) | recommend (s) | Plans evaluated | Depth | Scenarios S | Budget cuts |
|---|---|---|---|---|---|---|---|
| 10 | 51 | 0.001 | 0.013 | 1 | 0 | 10 | — |
| 30 | 171 | 0.002 | 0.31 | 16 | 2 | 10 | — |
| 100 | 569 | 0.009 | 1.96 | 89 | 3 | 10 | — |
| 300 | 1,778 | 0.027 | 4.46 | 60 | 2 | 5 | S → 5 |
| 355 (full day) | 2,081 | 0.037 | 4.38 | 60 | 2 | **1** | depth 2, S → 1 |

* Building the instance from the canonical table takes 0.23 s for the full day.
* Deterministic full-day forecast: 0.03–0.04 s. Each `Simulator.run` takes ≈ 0.1–0.2 s at full size, and the beam
  needs tens of runs × S scenarios. The 5 s budget is reached at network scale, so the engine sacrifices uncertainty
  evaluation (S = 1) and search depth (2). The cProfile (`experiments/W4_engine/cprofile_2026-03-02.txt`) is dominated by the
  simulator event loop (heap, dict lookups) and by `dataclasses.asdict` in metrics.
* Disruption day 2025-12-05 (738 legs): recommend 0.5 s. It is fast because no candidate survives (candidate starvation, ADR-P2-3), not because the engine is efficient.

**Required improvement (ADR-P2-9):** about 10× for S ≥ 8 at depth 3 within 5 s, via incremental re-simulation (only legs downstream
of the changed action), parallel scenario evaluation (8 cores) and removing `asdict` from the hot path.

## F2. Offline research pipeline
| Job | Wall time | Notes |
|---|---|---|
| Delay feature table (1.56 M legs, 60 cols) | 18 s | |
| W6 replay, 7 variants × 365 days | 15 s | vectorised by chain depth |
| W5 verification, 60 days + enumeration ≤ 17k subsets | 162 s | vectorised cost |
| R2 reconstruction, 250 day-mask units | 1,173 s | assignment ≈ 0.5–2.2 s/day |
| C1 follow-up incl. 3 recomputed-history controls | 775 s | 4 threads |
| W7 recovery, 1,730 instances × 6 policies × 3 cost sets | ≈ 40 min | single thread; pandas cycle builder dominates |
| W2 delay ML, 4 folds × 6 tasks + screening | ≈ 37 min resume (2,190 s) + earlier units | 8 threads. Per-unit LightGBM fit 4–164 s (C8). Screening on F4: XGBoost 598 s, CatBoost (400k) 313 s, RF 43 s, ET 32 s, MLP 23 s |
| W2 evaluation (metrics, bootstrap, D4 recursion) | < 10 min | |

## F3. Model inference cost
LightGBM delay models (D1/D3/D2, ≤ 63 leaves, early-stopped) are tree ensembles. Measured prediction cost is 21–73 µs per row (C8), so scoring a full
day of ~2,100 legs takes ≈ 0.1 s on one core. This is not the bottleneck; the simulator is.
