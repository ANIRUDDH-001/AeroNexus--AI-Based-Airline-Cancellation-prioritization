# AeroNexus — architecture and technical guide

Single technical reference for collaborators. Product scope: **cost-optimized cancellation decision support** for
an airline Operations Control Centre. Everything else is supporting or experimental and is labelled as such.

## 1. System map

```
confidential workspace (local, never in git)              repository (code only)
 raw extracts ──► pipelines/ingest ──► data/canonical ──┐
                  (schema map: config/ingest_schema_v1)  │  packages/data  aeronexus_data   root resolution, canonical
 pipelines/fix_v1_1, events, delay_* ────────────────────┤                                  store, resource slot
 pipelines/build_serving ──► models/serving (+MANIFEST) ─┤  packages/core  aeronexus_core   CoreService (contract 1.0.7)
 cost file + term map (cost_terms_v1.json) ──────────────┘  apps/api       operations*.py   FastAPI /v1/* on loopback
                                                            apps/occ       Next.js          /operations console
```

| Layer | Path | Role |
|---|---|---|
| Contracts | `aeronexus_core/contracts` | Typed requests/responses, `CONTRACT_VERSION`, acceptance criteria export |
| Core façade | `aeronexus_core/service.py` | `CoreService`: forecast, cut allocation, reconstruction, simulation, recovery; every call audited with input digest and model fingerprints |
| Data access | `packages/data/aeronexus_data` | Resolves `AERONEXUS_CONFIDENTIAL_ROOT`, decision-time snapshots, host headroom and the shared compute slot |
| API | `apps/api/aeronexus_api/operations*.py` | 20 routes; contract in `docs/api/operations-openapi.json` (regenerate: `python scripts/export_openapi.py --operations`) |
| Console | `apps/occ/src/app/operations`, `src/components/operations` | Operations UI |
| Pipelines | `pipelines/` | Offline ingestion, features, training, serving bundle, evaluations; all I/O under the confidential root |

The legacy synthetic prototype is registered in `LEGACY.md`; `tests/test_import_boundary.py` proves it is
unreachable from the API, the core engine and the pipelines.

## 2. Decision workflow

1. `GET /v1/events`, `/v1/replay` — choose a disruption and a decision cutoff. The snapshot masks everything after
   the cutoff (later actuals, later assignments, bookings without documented timing). A cancellation becomes visible
   at its scheduled departure.
2. `POST /v1/candidates` — eligible units at a station and time window: single legs (`LEG`) or out-and-back cycles
   (`CYCLE`: an outbound leg and the next return departing at least 20 min after its arrival — a schedule rule, not
   confirmed aircraft continuity). Mandatory and excluded actions are applied here.
3. `POST /v1/allocate` — exact top-k cut allocation for target K (section 3): ranked plans, ties, cost breakdown,
   verification checks, the frequency-first benchmark and a `result_request_id` receipt.
4. `POST /v1/allocation-impact` — deterministic network simulation of do-nothing vs the selected plan on the same
   snapshot, bound to the receipt and its original inputs (changed inputs or an expired receipt are rejected).
5. `POST /v1/controller-decision` — records the controller's choice in a local SQLite file in the confidential root.

Supporting: `POST /v1/forecast`, `POST /v1/reconstruct`. Experimental: `POST /v1/recovery`.

## 3. Cut allocation (core capability)

- **Objective** (`costs/cancel.py`, interpretation `o1_cancel_family_v1` in `costs/registry.py`): per route with
  `f` scheduled legs of which `n` are cancelled, `n·base·(1 − min(MAX, RED·(f−n))) + FULL·Σ load factor`
  (+ optional cancel-close-to-now). Costs couple within a route, so greedy rules are not guaranteed optimal.
  Values are **solver units with unverified semantics** and are never presented as money. Code addresses
  parameters by neutral term keys; the source labels live only in the confidential term map. Bookings are masked at
  the cutoff, so the load-factor term is 0 in decision-time runs.
- **Solver** (`allocation/solver.py`): per-route cost tables → exact dynamic programme across routes for the
  optimum → k-best extraction for ranked alternatives. Ranking modes: distinct plans (default), distinct objective
  values, distinct cut counts. Equal-cost plans are disclosed as ties.
- **Quantization**: objectives are compared on an integer grid (10⁶ per solver unit). The response carries
  `validation.quantisation.optimality_gap_bound`; API plan-equality checks use exactly that bound, and a missing or
  invalid bound is rejected.
- **Verification** (`verification/allocation.py`): units are re-derived from the snapshot legs and the objective is
  recomputed independently from a flat leg list. Any mismatch rejects the plan (`UNVERIFIED_PLAN`); it is never
  returned as valid. Constraints without data (crew, passengers, maintenance, slots) are reported `UNKNOWN`, never
  as satisfied.
- **Benchmark**: frequency-first (thin the busiest route first) on the identical eligible set, target and snapshot.
- Outcomes: `OK`, `INFEASIBLE_TARGET` (K exceeds eligible units), `ABSTAIN` (`EMPTY_CANDIDATES`).

## 4. Supporting capabilities

**Forecast** (`forecast/`): LightGBM models served from a hash-pinned bundle (`bundle.py`; any missing or
mismatched file disables all models — fail closed). Horizons: `H1` (incoming arrival observed), `H1R` (incoming
arrival itself predicted), `H0` (day-ahead baseline from schedule and prior history). Intervals come from residual
calibration tables. **Confidence is a configured evidence label, not a probability.** `H0` legs at stations with
cancellations visible at the cutoff are capped at LOW. Training and serving share `forecast/features.py`; the
bundle records the feature-schema hash.

**Reconstruction** (`network/reconstruct.py`): infers aircraft rotations when assignments are masked at the cutoff;
reliability is measured offline (`pipelines/eval_reconstruct.py`) and recorded in the bundle.

**Network impact** (`network/simulate.py`, `propagate.py`): deterministic delay propagation through rotations.
Results are decomposed into delay removed with cancelled legs (removal effect), change on continuing flights
(propagation), continuity warnings and remaining route frequency. These are model expectations, not outcomes.

**Recovery — experimental** (`recovery/search.py`): beam search over per-tail options with hold-out scenario draws
and two-sided stress tests; only verified plans are returned. The time budget is **cooperative, not preemptive**:
it is checked between per-tail evaluation chunks and before each finalist stage, so the worst-case overrun is one
already-started chunk or stage (tested in `tests/core/test_recovery_deadline.py`). The hold-out worker is stopped
and joined before returning, and the compute slot is released by a context manager. Common outcomes are
`NO_IMPROVEMENT` and `BUDGET_EXHAUSTED`.

## 5. Safety and confidentiality

- **Fail closed**: missing data ⇒ `/v1/ready` 503; missing cost file or term map ⇒ allocation unavailable; bundle
  mismatch ⇒ models unavailable. The product path has no synthetic fallback.
- **Network boundary**: the API binds to 127.0.0.1, accepts only a loopback `Host` and a loopback or explicitly
  listed exact `Origin` (`AERONEXUS_ALLOWED_ORIGINS`), rejects `sec-fetch-site: cross-site`, limits bodies to
  256 KiB and requires `application/json`. Exposing the console beyond loopback needs `--expose-console` plus
  allowed origins; user authentication must then come from the network in front of it (VPN or internal proxy).
- **Compute**: core calls take the machine-wide resource slot and require 2 GiB free RAM and 3 GiB Windows commit
  headroom; otherwise `503 CORE_BUSY`. Read-only views stay available.
- **Repository hygiene**: no data, models, logs, screenshots, cost values, raw headers or source labels in git.
  Source-specific names live in confidential configuration: `data/canonical/cost_terms_v1.json` (cost term map)
  and `config/ingest_schema_v1.json` (raw schema map, pipelines only).

## 6. Pipelines (offline; confidential root only)

Install `requirements-pipelines.txt`, run from the repository root with
`PYTHONPATH="packages/core;packages/data;apps/api;."`, and wrap anything memory-heavy in the watchdog:

```powershell
python -m pipelines.watchdog --job-id <ID> --mem-mb 2400 --timeout-s 900 --log <root>\runs\<ID>.log -- <absolute python.exe> -m pipelines.<module> [args]
```

| Module | Produces (under the confidential root) |
|---|---|
| `ingest <raw_dir>` | canonical legs, delays, crew qualifications, curfews, cost rows, manifest |
| `fix_v1_1` | `legs_v1_1.parquet` (early-across-midnight correction) |
| `events` | event days: cancellations ≥ max(50, trailing 28-non-event-day median + 5·MAD) |
| `delay_data`, `delay_ml`, `delay_eval` | features, models, metrics |
| `build_serving` | `models/serving` bundle and manifest |
| `cost_eval` | pre-registered 1,600-case allocation evaluation |
| `eval_summary` | recomputes that evaluation's summary from per-case records and checks it against the stored one |
| `eval_reconstruct` | reconstruction reliability |

`watchdog` enforces the shared slot lock, RAM/commit admission, RSS and wall-clock caps, and kills only its own
process tree (exit 137 memory, 124 timeout, 75 slot unavailable, 138 machine pressure). `runtime` and `ledger`
record every job and experiment in `<root>\ledger` (append-only).

## 7. Testing

| Suite | Needs data | Command |
|---|---|---|
| Core logic, adversarial, deadline, bundle, verification | no | `pytest tests/core` |
| Pipelines (watchdog, ingest schema, eval summary) | no | `pytest tests/pipelines` |
| API config, OpenAPI staleness, import boundary | no | `pytest tests/test_operations_config.py tests/test_import_boundary.py` |
| Real-data API acceptance | yes (skips otherwise) | `pytest tests/test_operations_real.py`; strict with `AERONEXUS_FULL_ACCEPTANCE=1` |
| Benchmarks | yes, services running | `python scripts/benchmark_operations.py --require-full` |
| Console | no | `npm run typecheck` in `apps/occ` |

Test fixtures are minimal, hand-written and generically named; they test logic and are never evidence.

## 8. Known limits

Retrospective evaluation only; solver units, not money; crew, passenger, maintenance and slot constraints are
unknown; impact figures are modelled; recovery is experimental and usually abstains; the operations API has no user
authentication of its own (single-user local design).
