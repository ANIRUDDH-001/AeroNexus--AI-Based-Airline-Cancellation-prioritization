# AeroNexus on IndiGo's real data — rebuild design and roadmap

Date: 2026-11-25 · Status: proposed (awaiting review) · Supersedes the synthetic-data parts of
`docs/AeroNexus_Implementation_Plan.md`.

## 1. Intent

IndiGo has delivered the official dataset. Every number AeroNexus shows — costs, turn times, delays, loads,
curfews, crew pools — must now come from that data or from IndiGo's own solver parameters, and nothing synthetic
may remain in the product. The project keeps its engine (simulate → hard rules → search → explain) and its
console, and gains an evidence-first ML programme: EDA → several algorithms per task → pick the best on
pre-registered metrics → only then decide how the winning models are used in the engine.

Problem: IndiGo × UPES Challenge 01, AI-Based Cancellation Prioritization (student + faculty tracks combined;
faculty items the data cannot support are dropped, not faked).

## 2. Goals, non-goals, anti-goals

Goals
- One reproducible pipeline from the raw files to every table, model, figure and console screen.
- Engine runs on any real IndiGo day (full real network scale), full network, with real-world
  latency targets measured and reported.
- Two ML tasks benchmarked across model families: (1) which flights OCC cancels during a disruption (primary);
  (2) departure/arrival delay and knock-on propagation along the rotation (secondary).
- Backtests on real disruption days: IndiGo's actual decisions vs the engine vs ML vs simple rules, all scored
  with IndiGo's cost parameters in the same simulator.
- A data-gaps / requirements document listing exactly what further data would complete the system.

Non-goals
- Crew legality (FDTL), standby, crew out of position, passenger connections/misconnects, special-assistance,
  high-value and partner passengers — no data exists; these become data requests, not features.
- Public deployment, GitHub pushes, Supabase/Vercel/Render use with real data.
- Faculty items the data cannot support (e.g. RL policy, MIP optimality gap) unless results later justify them.

Anti-goals (failure even if it "works")
- Any invented value presented as IndiGo fact. Every assumption is labelled with its source.
- Leakage: features that use information not available at decision time (actual times, the leg's own outcome).
- Choosing a model or engine role before the results are in.
- Real flight-level data leaving the laptop.

## 3. What the data gives us

[REDACTED - NDA] Measured data characteristics and IndiGo solver parameter values are kept in the local
confidential workspace (`AeroNexus-Confidential/research/`), not in this synced repository.

## 4. Approaches considered

| Area | Options | Decision |
|---|---|---|
| Project shape | keep engine + console / rebuild core / ML + simple UI | **Keep engine + console** (user) |
| Day scale | disruption-scoped search / full-network | **Full real network, best-possible** (user): performance-engineer the simulator and search for a full day; scoping is evaluated as a search *strategy* by measurement, not used to dodge scale |
| ML role in engine | pre-ranker / OCC view / score term / forecast | **Decided at Gate G2 from results** (user) |
| Missing data | derive / drop / wait | **Use only what exists; list the rest as data requirements** (user) |

## 5. Architecture after the rebuild

```
<raw source extract>/ (raw, read-only, outside the repo)
   └─ packages/data  aeronexus_data   load → canonicalise → reconstruct plan → quality report
        └─ data/real/*.parquet (git-ignored)
             ├─ packages/ml   aeronexus_ml   EDA · event catalogue · model zoo · selection · SHAP
             │     └─ data/real/models/, data/real/reports/
             └─ packages/core aeronexus_core instance builder (real day) · IndiGo cost objective ·
                   data-backed constraints · simulator · search · explain · backtest
                         └─ apps/api (FastAPI, localhost) ── apps/occ (console, localhost)
```

Removed: `packages/datagen`, synthetic presets, `data/cases`, `data/static-runs`, `data/benchmarks`,
`data/instances`, the offline demo bundle and its parity check, deploy configs that would ship data
(`render.yaml`, Vercel/Supabase wiring kept out of the localhost path). Unit tests use small hand-written
fixtures under `tests/fixtures/` — test scaffolding only, never product data. Reports derived from real data
live under the git-ignored `data/real/reports/`.

## 6. Phases and evidence gates

Each phase gets its own detailed plan in `docs/superpowers/plans/`, written when the previous gate is passed,
because its design depends on that gate's evidence.

**P0 Hygiene (done 2026-11-25).** `CLAUDE.md` (no AI attribution, no push, data rules), `data/real/` ignored.

**P1 Data foundation** — plan: `docs/superpowers/plans/2026-11-25-p1-data-foundation.md`.
Canonical legs (UTC datetimes, station/terminal split, pax/seat parsing, provenance), long delay table, reason
and code dictionary, curfew parser with date disambiguation, crew pool counts, IndiGo cost parameters as config,
planned-rotation reconstruction for cancelled legs with measured accuracy, data-quality report, data dictionary,
questions-for-IndiGo list.
*Gate G1:* reconstruction accuracy measured on held-out operated round trips; quality report reviewed.

**P2 EDA + event catalogue.** Network and fleet profile, OTP, delay-code anatomy (root vs reactionary),
cancellation taxonomy and seasonality, load factors, turn buffers and their distribution by station/type,
crew pools vs flying, curfew exposure. Automatic disruption-event detection (station × time window × reason
family, from cancellation and delay bursts) → event catalogue used by ML and backtests. Output:
`data/real/reports/eda/` (figures + markdown).

**P3 ML lab 1 — cancellation decision (primary).**
Unit: an at-risk leg inside a detected event. Label: operationally cancelled (planned-change types excluded per
P1 dictionary). Features restricted to decision-time knowledge: schedule, aircraft type, booked pax and load
factor, route frequency and same-day alternatives, rotation position and downline legs, round-trip structure,
hub/spoke, time to curfew, event type/station/start, route and station history computed only from earlier
dates. Models: logistic regression, random forest, extra trees, XGBoost, LightGBM, CatBoost, MLP, LightGBM
LambdaRank (per-event ranking). Imbalance handled by class weights / ranking objective, compared.
Splits: time-forward (train Apr 2024–Sep 2025, validate Oct–Dec 2025, test Jan–Mar 2026) plus
leave-one-major-event-out (5 Dec crew, 19 Jul outage, cyclone, May closures).
Primary metric (pre-registered): mean per-event average precision on test; secondary: PR-AUC, ROC-AUC,
precision@k where k = IndiGo's actual cancellation count in the event, Brier score and calibration, latency.
Explainability: SHAP on the winner.

**P4 ML lab 2 — delay and propagation (secondary).** Targets: departure delay > 15 min (classification),
departure and arrival delay minutes (regression, quantiles for confidence), next-leg delay given incoming delay
and scheduled buffer (propagation). Models: persistence / buffer-absorption baselines, linear, random forest,
XGBoost, LightGBM, CatBoost, quantile GBM, and a sequence model (GRU over the tail's rotation) if GBMs plateau.
Metrics: MAE, RMSE, pinball loss, PR-AUC for the > 15 min class, propagation MAE by downline depth.

*Gate G2 (user decision with results on the table):* which models win, and how each is used — candidate
pre-ranker, "what IndiGo OCC would do" view, score term, and/or the simulator's delay forecast.

**P5 Engine on real data.** Real-day `Instance` builder (planned schedule incl. reconstructed cancelled legs,
UTC → minutes from day start, overnight legs, tails' first positions); IndiGo cost objective replacing the NIS
placeholder terms (every term traceable to a row of the supplied cost-parameter document or a measured statistic); constraints
limited to what data supports (aircraft continuity, minimum turn from measured percentiles per station/type,
curfews, max delay 5:00, cancel-close-to-now); crew and passenger-connection terms and generators deleted;
G2 model roles wired in. Performance engineering for the full day: profile, cache tail locations, incremental
re-simulation from the first affected leg, vectorised metrics; target and measured p50/p95 latency on real
event days. Search strategy (full vs scoped neighbourhood) chosen by measured cost and latency.

**P6 Backtests on real disruption days.** For each catalogued event: reconstruct decision-time state at chosen
decision times, run engine, ML-only and rule baselines (cancel lowest-load / cancel round trips at affected
station), and replay IndiGo's actual cancellations; score all with the same simulator and IndiGo costs.
Report cost, cancellations, pax affected, forced downstream cancellations, OTP; with the limitation stated
plainly that unchosen plans are evaluated in simulation, not observed.

**P7 API + console on real data (localhost).** Day/event picker over real dates, the event catalogue, the
recommendation board on real days, ML lab page (model comparison tables, curves, SHAP), backtest page, data
quality and data-gaps pages. Remove demo-bundle and synthetic flows. Playwright verification as before.

**P8 Deliverables.** Data requirements / gaps document, technical report, white professional PPT (spec to come
from the user), one-command reproduction (`aeronexus-data build` → ML runs → backtests).

## 7. Constraints

- Python 3.11, existing package layout (`packages/*`, editable installs), ruff line length 110, pytest.
- New dependency: `catboost` (lightgbm, xgboost, scikit-learn, pyarrow already installed).
- Seeds fixed everywhere; every model and report records data hash, config hash and code version.
- Git: stage only; never commit for the user; never push; no AI attribution anywhere.

## 8. Left to the builder

File-level design inside each phase, plotting library choices, exact hyper-parameter search spaces (bounded
and seeded), console layout of new pages within the existing "Sodium night" design system.
