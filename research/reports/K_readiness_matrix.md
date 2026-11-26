# K. Readiness matrix (CONFIDENTIAL)

Readiness levels: **R0** idea · **R1** offline evidence on the extract · **R2** offline evidence robust (multi-fold, bootstrap,
controls) · **R3** prospective/pristine validation · **R4** shadow-mode validated · **R5** advisory use.
Nothing is above R2: every test period here has been inspected at least once (B §methodology), so no claim is pristine.

| Capability | Level | Strongest evidence | Main blocker to next level |
|---|---|---|---|
| Timestamp QA (chain-consistency classes) | R2 | W1: 99.76 % chain-consistent; corrected/unresolved classes | J#17 source flags |
| Delay forecast D3/D3c (H1, next departure) | R2 | W2: MAE 7.2 vs rule 9.8, −2.55 [−2.62, −2.49], all 4 folds | pristine extract (H S2), primary-delay feed J#16 |
| Delay forecast D1 (H0, day-ahead) | R2 (small gain) | W2: −1.32 [−1.59, −1.08] vs flight history; worse on y ≥ 60 | planned rotation J#1, weather J#12 |
| Arrival forecast D2 (H2) | R2 (rule suffices) | W2: ML ≈ dep + historical block (−0.025 min) | — |
| Multi-leg forecast D4 (recursion) | R1–R2 | W2: MAE 6.8 → 15.3 from depth 1 to 5 (compounding) | scenario sampler + recalibrated quantiles (cover 0.75 vs 0.80) |
| Delay-propagation mechanics (replay) | R2 | W6: M2o leg MAE 9.3, daily corr 0.99, 365 days | crew/slot effects absent |
| Existing engine on real data | R1 | W4: runs on a full day with placeholder crews; biased +13 min; candidate starvation | ADR-P2-2/3/4 refactors (S1) |
| Engine latency at full network | R1 | W4 idle rerun (see F) | incremental simulation / parallel scenarios |
| Cut-target cancellation allocator (controller-directed) | R2 (correctness) / R1 (value) | W5: exact on 121/121 enumerated + fixtures; O1/O2/W7 modelled costs | cost semantics J#4 (value claims depend on it) |
| Constraint-driven cancellation optimisation | R0 | registry: 9/55 parameters exercised | crew, weather, slots, connections, semantics |
| Cancellation-risk ranking (C1) | R2 (negative/neutral result) | C1 follow-up: ML ≈ 7-day persistence (CI includes 0); recomputed-history control at base rate | decision timestamps J#2; closure log J#15 |
| Tail-assignment reconstruction (R2) | R1–R2 | R2: type constraint raises top-1 (disruption mass 0.59 → 0.67); calibrated abstention | planned rotation J#1 would make it unnecessary |
| Crew feasibility | R0 | — | rosters J#9 |
| Passenger re-accommodation / connections | R0 | — | J#8 |
