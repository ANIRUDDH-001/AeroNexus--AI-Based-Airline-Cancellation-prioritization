# H. Integration plan and roadmap (CONFIDENTIAL, local only)

Principle: research → shadow → advisory → assisted. No stage starts without the exit criteria of the previous stage
measured on IndiGo data inside an IndiGo-approved environment. Nothing here has been executed; no engine code was changed in Phase II.

## H1. Stages

| Stage | Scope | Entry criteria | Exit criteria (measured) | Main risks |
|---|---|---|---|---|
| S0 Research (done) | offline experiments on the extract | — | this package | test periods previously inspected (see B §methodology) |
| S1 Engine hardening (offline) | ADR-P2-2 crew_mode, ADR-P2-3 candidate quotas, ADR-P2-4 calibrated propagation, ADR-P2-9 incremental sim | IndiGo approval of G | W4 harness re-run: engine forecast MAE ≤ physical rule (≈10 min on normal days); non-empty plan on every forced-cancel day; ≤ 5 s at full network with S ≥ 4 | refactor regressions → keep the W4 harness as regression test |
| S2 Pristine prospective test | freeze models + configs; evaluate on data AFTER 2026-03-31 that nobody has inspected | new extract (≥ 3 months) | pre-registered metrics (D1/D3 MAE vs persistence, calibration, C1 P@k vs persistence, replay fidelity) reproduced within CI | concept drift; schedule changes |
| S3 Shadow mode | read-only feeds; recommendations logged, not shown | data-feed access (movement msgs, delay codes); rosters (J#9) | ≥ 60 days of logs; latency SLO met; no crashes; recommendation-vs-actual analysis | feed latency, timestamp quality (J#17) |
| S4 Advisory | recommendations shown to controllers, decisions remain human, every override logged with reason | S3 review by IndiGo OCC | controller usefulness survey + override analysis; no safety finding | automation bias; must not be used for unvalidated actions (swaps until crew data) |
| S5 Assisted | cut-target allocation + delay forecasts embedded in OCC workflow | S4 acceptance | business KPIs agreed with IndiGo (not defined by us) | cost semantics (J#4) must be confirmed first |

## H2. Work packages for S1–S2 (ordered)

1. **Cost semantics workshop** (J#4): resolve the six questions in `handoff/cost_semantics_registry_v1.md`. Blocks constraint-driven mode and any absolute cost claim.
2. **Engine crew_mode + candidate quotas** (ADR-P2-2/3), regression-tested with `research/w4_engine.py` on the two W4 days plus 20 more.
3. **Propagation calibration** (ADR-P2-4): make min-turn per station/type a configurable table fitted as in W6, with the turn-compression term.
4. **Forecast service** (ADR-P2-6): package the D1/D3/D2 LightGBM models (W2) behind a versioned interface with persistence fallback and drift monitors.
5. **Scenario sampler from forecast quantiles** (G3) to replace fixed block noise.
6. **Pristine evaluation protocol** (S2): write the pre-registration before the new extract is opened.

## H3. Interfaces (minimum)

* `forecast(legs, horizon) -> {leg_id: {p10, p50, p90, model_version}}`
* `simulate(instance, decisions, primary_delays) -> legs outcome` (existing `Simulator.run` plus an exogenous primary-delay input)
* `allocate_cuts(station, window, K, cost_params) -> cycles` (O1 greedy, exact)
* audit record per recommendation: config hash, instance hash, model versions, inputs snapshot id.

## H4. Explicitly out of scope until data exists
Crew recovery, passenger re-accommodation, maintenance-aware swaps, weather-driven costs, and constraint-driven cancellation (see J).
