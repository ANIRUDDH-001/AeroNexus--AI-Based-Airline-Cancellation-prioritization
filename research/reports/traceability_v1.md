# Requirements traceability matrix v1 (CONFIDENTIAL — local only)

Status: DONE = produced and verified; PARTIAL = produced, known gaps listed; NOT DONE = not started this session.
Evidence ids refer to `ledger/*.jsonl` (render: `ledger/LEDGER.md`).

| # | Mandate deliverable | Status | Evidence / artefact | Gaps |
|---|---|---|---|---|
| 1 | Environment, repo, security verification | DONE | F-001..F-003, DEC-001; CLAUDE.md rules | — |
| 2 | Confidential containment (no sync/upload, separate workspace) | DONE | DEC-001; F-001 closed by user (sync removed + Drive copies deleted) | Drive trash/version retention not verifiable locally |
| 3 | Data forensic profile | DONE | E-001, E-002, D-001, legs v1.1 fix record, EDA extra (missingness) | — |
| 4 | Canonical data foundation with provenance | DONE | `data/canonical/*_v1*.parquet`, manifest_v1.json, fix_v1_1.py | cost parser missed 2 PDF lines (F-006) |
| 5 | Rotation reconstruction: multiple methods, retrospective vs prospective, masks, disruption days | PARTIAL | R1 (`experiments/R1_reconstruction`) | R2 not run: multi-unit windows, decision-time-only variant, application to real cancelled legs, top-k |
| 6 | Comprehensive EDA | DONE | `reports/eda/eda_v1.json` (v1.1 run), figures, eda_extra.log | seasonality decomposition and crew-pool vs flying beyond descriptive not done |
| 7 | Disruption event catalogue (reproducible) | DONE | events v2 (`reports/eda/events_v2.csv`), rule in decision ledger | reason-family meanings unconfirmed |
| 8 | ML problem definitions, feature availability, leakage audit | PARTIAL | C1 docstring (pre-registered), leakage checks (pax timing, pax_status, ac_type_planned, is_int) | written feature-availability catalogue doc not yet produced |
| 9 | ML experiments: baselines → GBMs, rankers, calibration, ablations, negative controls | PARTIAL | C1 v1, C1 v2 (5 baselines, LR, LGBM bin/rank, CatBoost, 6 ablations, shuffled control, Brier, per-event) | delay ML tasks (classification/quantile/propagation) NOT DONE; rolling-origin training; sequence models not justified yet |
| 10 | Optimisation formulations on real instances | PARTIAL | O1 v2 (1,730 instances), O2 + O2 floor-5 (post hoc, supersedes O2 headline); greedy = cycle-level CP-SAT 71/71, 3,323 tables convex | beam/LNS/hybrid not needed at this model fidelity (greedy exact); tail-level MILP blocked by missing planned REG |
| 11 | IndiGo cost semantics + sensitivity | PARTIAL | costs_v1.json; O1 4-way sensitivity | per-parameter semantics table; units unverified (A-005) |
| 12 | Historical replay / counterfactuals with separated categories | PARTIAL | O1/O2 retrospective modelled comparison | full simulator replay of a disruption day NOT DONE |
| 13 | Production & performance assessment of existing engine | NOT DONE | — | engine profiling on a real day; retain/refactor/replace |
| 14 | Persistent ledgers (6 streams) | DONE | `ledger/*.jsonl`, LEDGER.md | — |
| 15 | Adversarial self-review | DONE | executive_summary_v1.md §3; two external reviews actioned (review-2 checks in ledger) | — |
| 16 | Executive summary, data requirements, next steps, discussion questions | DONE | executive_summary_v1.md, data_requirements_v1.md | — |
| 17 | NDA-safe handoff (separate) | DONE | handoff/nda_safe/handoff_methods_v1.md (scanned: no numbers/stations/events) | — |
| 18 | No integration into engine / no production architecture before review | DONE (respected) | no repo code changed this phase | — |
