# AeroNexus

**Decision support for flight-cancellation prioritization in an airline Operations Control Centre (OCC).**
Student-track entry, IndiGo × UPES AI Challenge, Problem Statement 01. This is an independent academic project. It
is not an IndiGo product and is not endorsed by IndiGo.

When a station has to lose departures (for example, because capacity drops during fog), AeroNexus answers this
question: **which K flights or rotations should be cancelled so the configured cancellation cost is as low as
possible?** It also shows what that choice does to the rest of the network.

The tool is advisory. A controller reviews every result, and nothing is dispatched.

## What it does

| Capability | What it does | Status |
|---|---|---|
| Cut allocation | Exact top-k selection of K cancellation units (round-trip cycles or single legs) at a station inside a time window, minimizing the configured cancellation cost. The solution is checked against an independent re-derivation of the units and a brute-force recomputation. The result is compared with a frequency-first baseline on the same eligible set. | Core capability |
| Network impact | Deterministic propagation of a chosen cut through aircraft rotations on the decision-time snapshot. It separates delay removed with the cancelled legs, changes on continuing flights, continuity warnings and remaining route frequency. | Supporting; modelled expectations, not outcomes |
| Delay forecast | Day-ahead (H0) and in-day forecasts with calibrated intervals. H0 uses only the schedule and 28 days of history, so it does not react to same-day events. | Supporting; limits are stated in each response |
| Network reconstruction | Infers aircraft rotations at the decision cutoff when assignments are masked. The reliability of each inference is measured. | Supporting |
| Recovery search | Experimental network recovery with a hold-out noise test, two-sided stress tests and a hard deadline. It often abstains with `NO_IMPROVEMENT` or `BUDGET_EXHAUSTED`. | Experimental |
| Review log | Controller selections are recorded locally with request, snapshot and contract identifiers. | Local only |

**Out of scope with current data:**
- Passenger re-accommodation and connection protection.
- Crew legality and roster recovery.
- Maintenance planning.
- Monetary cost.

Cost values are configured solver units. They have not been verified as rupees, and the product labels them that
way everywhere.

## Architecture

```
confidential workspace (local, not synced)          this repository (code only)
  canonical legs, features, events  ───────────►   packages/data   aeronexus_data   data access, readiness checks
  cost registry, crew/curfew files  ───────────►   packages/core   aeronexus_core   CoreService façade (contract 1.0.7)
  models/serving + MANIFEST.json    ───────────►     adapters · allocation · costs · forecast · network · recovery
                                                    · verification · contracts
                                                   apps/api        FastAPI  /v1/* (operations.py)
                                                   apps/occ        Next.js console  /operations
```

- **Contracts** (`packages/core/aeronexus_core/contracts`): typed requests and responses, and an exported
  acceptance contract.
- **Fail closed:**
  - A missing or tampered serving bundle (see `forecast/bundle.py`) makes the model capabilities report
    `MODEL_UNAVAILABLE`.
  - Missing data makes the API report not ready.
  - Neither case falls back to synthetic data.
- **Shared compute slot:** core calculations take a machine-wide resource slot. When it is busy, the API returns
  `503 CORE_BUSY`; historical read-only views stay available.

## Stack

Python 3.11, FastAPI, Pydantic v2, pandas/pyarrow, LightGBM, numpy. Next.js 16 (React, TypeScript, Tailwind v4),
TanStack Query, Vitest, Playwright.

## Repository layout

```
apps/api              FastAPI service (operations routes in aeronexus_api/operations*.py)
apps/occ              OCC console (operations UI under src/app/operations, components/operations)
packages/core         aeronexus_core engine
packages/data         aeronexus_data: confidential-root resolution and canonical data access
tests/core            core unit, adversarial, deadline, bundle and verification tests (hand-written fixtures)
tests/test_operations_real.py   API acceptance suite (needs the local confidential workspace)
scripts/run_operations.py       local launcher (API :8000 + console :3000)
scripts/benchmark_operations.py serial latency benchmark against the running services
scripts/OPERATIONS.md           operator runbook
docs/                 design specs, ADRs, earlier prototype documents
packages/datagen, packages/ml, configs, render.yaml   legacy synthetic prototype (see below)
```

## Setup

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
Set-Location apps/occ
npm ci
```

## Confidential data configuration

The airline data and everything derived from it stay outside this repository and outside cloud-synced folders.
Copy `.env.example` to `.env` and set:

| Variable | Default | Purpose |
|---|---|---|
| `AERONEXUS_CONFIDENTIAL_ROOT` | `%USERPROFILE%/AeroNexus-Confidential` | Root holding `data/canonical`, `data/features`, `reports/eda`, `handoff/phase2`, `models/serving`, logs and the review database |
| `AERONEXUS_CORS` / `AERONEXUS_CORS_REGEX` | localhost origins | Allowed browser origins |
| `AERONEXUS_WRITE_KEY` | unset | When set, write routes need header `X-AeroNexus-Key` |
| `NEXT_PUBLIC_API_URL` | unset (proxy to local API) | Console API origin |

If the root or any expected file is missing:
- `/v1/ready` fails, and `/v1/capabilities` marks the affected capability unavailable with a reason.
- Nothing is substituted.

## Start

```powershell
.venv/Scripts/python.exe scripts/run_operations.py
```

Open <http://127.0.0.1:3000/operations>. The service health check is at <http://127.0.0.1:8000/v1/health>.
Everything binds to localhost only. `scripts/OPERATIONS.md` covers ports, stopping, logs and troubleshooting.

## Tests

```powershell
.venv/Scripts/python.exe -m pytest tests/core                          # core, no confidential data needed
.venv/Scripts/python.exe -m pytest tests/test_operations_real.py       # needs the confidential workspace
$env:AERONEXUS_FULL_ACCEPTANCE = "1"                                   # strict: real forecast/simulation/recovery required
Set-Location apps/occ
npm run verify                                                         # typecheck + lint + unit tests
node node_modules/@playwright/test/cli.js test --config playwright.operations.config.ts   # needs running services
```

The core tests use small hand-written fixtures. They test logic only and are not presented as evidence.

## Model serving

- **Version pins:** `models/serving/CURRENT.json` in the confidential root pins the model and calibration versions.
- **Integrity:** `MANIFEST.json` records the SHA-256 of every required serving file.
- **Commands:**
  - Verify the bundle: `python -m aeronexus_core.forecast.bundle --verify`.
  - Write a new manifest: `--write`. Run it only after you have checked the new artifacts.
- **On failure:** a failed check disables forecasting and the reconstruction card. The rest of the service keeps
  working.

## Benchmarks

With the services running, `scripts/benchmark_operations.py --require-full` measures serial real-data latency per
route.

Timing depends on the machine and on concurrent load. Full-network recovery sits close to its 5 s budget and often
abstains with `BUDGET_EXHAUSTED`. Measured results are kept in the confidential workspace, not in this repository.

## Capabilities and limits

- The cost objective uses the airline-supplied cost structure, with values in unverified solver units. It is a
  cancellation-family interpretation (`o1_cancel_family_v1`), not a full delay-versus-cancel trade-off.
- Bookings are masked at the decision cutoff, so the load-factor term is zero in decision-time runs.
- The cycle pairing (outbound, then the next return at least 20 minutes after arrival) is a schedule rule. Aircraft
  continuity is confirmed only where the snapshot shows it.
- Forecast confidence is a configured evidence label, not a calibrated probability.
- Impact figures are model expectations on a reconstructed network, not observed outcomes.
- Evaluation so far is retrospective. Prospective validation and an OCC shadow pilot are the next step.

## Contributing

- Branch from `main` and keep commits focused.
- Run `pytest tests/core` and `npm run verify` before proposing changes.
- Never add airline data, derived tables, models, logs, screenshots or cost values to this repository. Before every
  commit, check `git status` against `.gitignore`.

## Legacy synthetic prototype (September 2026)

`packages/datagen`, `packages/ml`, `configs/`, `render.yaml` and `docs/AeroNexus_Implementation_Plan.md` belong to
an earlier prototype. It was built on a seeded synthetic network before the airline data was available.

That prototype's results came from synthetic data. They are not evidence for the current system and are not used
in submission material. The code stays in place for history and is not part of the real-data product.
