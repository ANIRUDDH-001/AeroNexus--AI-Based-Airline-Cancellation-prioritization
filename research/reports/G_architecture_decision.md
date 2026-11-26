# G. Architecture decision document — Phase II (CONFIDENTIAL, local only)

Status: PROPOSED for IndiGo/mentor review. Nothing below has been integrated into the engine repo (mandate: no
irreversible integration during research). Evidence ids → `ledger/` (render `ledger/LEDGER.md`).

## G1. Decision summary

| # | Decision | Verdict | Evidence |
|---|---|---|---|
| ADR-P2-1 | Keep the existing `aeronexus_core` engine as the decision-support shell (state model, simulator, beam search, NIS scoring, explanation) | **RETAIN, with targeted refactors** | W4: full real day (2,081 legs, 355 tails) builds in 0.23 s, deterministic forecast 0.05–0.10 s, 0 spurious cancellations once crews are supplied |
| ADR-P2-2 | Add a crew-agnostic mode (`crew_mode: off`) instead of placeholder crews | **REQUIRED before real-data use** | W4: without crews every leg is force-cancelled; placeholder crews make every SWAP infeasible (failure record W4) |
| ADR-P2-3 | Fix candidate starvation: per-action-type quotas / refill after exclusion | **REQUIRED** | W4 disruption day 2025-12-05: 12/12 candidates were SWAPs, all excluded → "do nothing" against 144 forced cancellations |
| ADR-P2-4 | Calibrate the propagation core to data: min-turn ≈ 25–40 min plus an early-departure/turn-compression term (c ≈ -5) | **REQUIRED** | W6: m=40, a=1, c=-5 fits FY24-25. W4: engine (hard min-turn 40, no compression) bias +13 min, MAE 16.5 vs 10.0 for the physical rule; with min-turn 25 (post hoc) the engine's MAE drops to 10.0, but the same change makes the event day worse (68 → 86). Turn behaviour must be regime-dependent (learned), not one constant |
| ADR-P2-5 | Replace the engine's single forced-cancel delay rule (300 min) with data-driven cancellation-vs-long-delay behaviour | **RESEARCH** | W4 event day: engine force-cancels 144 legs that IndiGo actually operated late (65 via the 300-min rule, 79 cascading) |
| ADR-P2-6 | Separate a "forecast" service (ML delay models D1/D3/D2, W2) from the simulator; the simulator consumes forecasts as exogenous primary delays | **ADOPT** | W6: propagation mechanics are accurate (M2o leg MAE 9.3, daily corr 0.99). Most decision-time error comes from unseen new primary delays (M1 16.1 vs M2 10.8), so the forecasting layer is where accuracy is gained |
| ADR-P2-7 | Cancellation optimiser: keep controller-directed cut-target mode (exact greedy); defer constraint-driven mode | **ADOPT / DEFER** | W5: greedy = exhaustive optimum on 121/121 enumerable real instances + 6 fixtures. Constraint-driven mode needs crew, weather, slot, connection data and cost semantics (registry: 9/55 parameters exercised by any experiment) |
| ADR-P2-8 | Cancellation-risk ML is advisory ranking only, never the decision | **ADOPT** | C1 follow-up (E-P2-C1-01) and C1v2: see report B §C1 |
| ADR-P2-9 | Latency: scale by parallel scenario evaluation and incremental simulation, not by reducing S | **REQUIRED for full network** | W4 idle-machine rerun: at 2,081 legs recommend takes 4.4 s and the budget still forces S=1 and depth 2 (S=5 at 1,778 legs); at 569 legs it runs S=10, depth 3 in 2.0 s. `Simulator.run` dominates the profile |

## G2. Target architecture (logical)

```
 IndiGo feeds (schedule, movement msgs, delay codes, rosters*, bookings*, NOTAM/closures*)   (* = not yet available)
        |
 [Ingest + timestamp QA]  -- chain-consistency classes (W1) -->  [Feature store, horizon-tagged H0/H1/H2]
        |                                                                 |
        v                                                                 v
 [State builder: Instance + realised past]                       [Forecast service: D1 (H0), D3 (H1), D2 (H2),
        |                                                          quantiles + calibration; fallback = persistence]
        v                                                                 |
 [Simulator: tail-chain propagation (calibrated m, a, c) + crew/curfew/slot rules when data exists] <--+
        |
 [Recommenders]  +- cut-target allocator (exact, controller-directed)
                 +- beam search over CANCEL / DELAY / SWAP with per-type quotas
                 +- cancellation-risk ranking (advisory)
        |
 [Explanation + audit log (config hash, instance hash, every recommendation & override)]
        |
 Controller UI (decision support; the human decides)
```

## G3. Retain / refactor / replace

| Component | Verdict | Reason |
|---|---|---|
| Domain model (pydantic Instance/Flight/Decisions overlay) | Retain | adapts to real data in < 0.3 s; invariants (sta = std + block) hold on the real schedule |
| Simulator event loop | Retain + refactor | correct propagation; needs crew_mode switch, calibrated turn model, incremental re-simulation (only legs downstream of a change) |
| Beam search | Refactor | candidate starvation; budget cuts remove scenario sampling at network scale |
| Scenario sampler | Refactor | should sample primary delays from the D1/D3 quantile models instead of fixed block noise |
| NIS scoring weights | Re-derive | must map onto IndiGo's 55-parameter cost registry once semantics are confirmed (A-005) |
| Surrogate pre-ranker | Defer | trained on synthetic data; retrain only after real recommendations are logged |

## G4. Non-functional requirements (measured basis)

* Recommendation latency target ≤ 5 s at full network (≈2,100 legs): currently met only by degrading S to 1 (idle machine, single thread). Needs ≥ 10× faster
  `Simulator.run` (incremental) or ~8-way parallel scenario evaluation.
* Forecast refresh: per movement message; D3 inference is a single LightGBM call per leg.
* Reproducibility: every run stores config hash + instance hash (already in engine `Run`).
* Confidentiality: models and features trained on IndiGo data stay inside the IndiGo-approved environment. Nothing may be
  sent to external services (NDA; `CLAUDE.md`).
