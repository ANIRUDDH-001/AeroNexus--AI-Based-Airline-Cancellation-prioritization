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
| Cut allocation | Exact top-k selection of K cancellation units (round-trip cycles or single legs) at a station inside a time window, minimizing the configured cancellation cost. Every plan is checked by re-deriving its units from the snapshot and recomputing its objective independently. The result is compared with a frequency-first baseline on the same eligible set. | Core capability |
| Network impact | Deterministic propagation of a chosen cut through aircraft rotations on the decision-time snapshot. It separates delay removed with the cancelled legs, changes on continuing flights, continuity warnings and remaining route frequency. | Supporting; modelled expectations, not outcomes |
| Delay forecast | Day-ahead (H0) and in-day forecasts with calibrated intervals. H0 uses only the schedule and 28 days of history, so it does not react to same-day events. | Supporting; limits are stated in each response |
| Network reconstruction | Infers aircraft rotations at the decision cutoff when assignments are masked. The reliability of each inference is measured. | Supporting |
| Recovery search | Experimental network recovery with a hold-out noise test, two-sided stress tests and a cooperative time budget (checked between evaluation chunks and stages; overrun bounded by one stage, not preemptive). It often abstains with `NO_IMPROVEMENT` or `BUDGET_EXHAUSTED`. | Experimental |
| Review log | Controller selections are recorded locally with request, snapshot and contract identifiers. | Local only |

**Out of scope with current data:**
- Passenger re-accommodation and connection protection.
- Crew legality and roster recovery.
- Maintenance planning.
- Monetary cost.

Cost values are configured solver units. They have not been verified as rupees, and the product labels them that
way everywhere.

## Architecture

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the data flow, the allocation algorithm and its verification,
the supporting capabilities, the safety and confidentiality model, the pipelines and the test map.
The operations API contract is generated at [docs/api/operations-openapi.json](docs/api/operations-openapi.json)
(no data needed to read it).

## Stack

Python 3.11, FastAPI, Pydantic v2, pandas/pyarrow, LightGBM, numpy. Next.js 16 (React, TypeScript, Tailwind v4),
TanStack Query, Vitest, Playwright.

## Repository layout

```
apps/api              FastAPI service (operations routes in aeronexus_api/operations*.py)
apps/occ              OCC console (operations UI under src/app/operations, src/components/operations)
packages/core         aeronexus_core engine
packages/data         aeronexus_data: confidential-root resolution and canonical data access
pipelines/            offline ingestion, training, serving-bundle and evaluation jobs (confidential root only)
tests/core            core unit, adversarial, deadline, bundle and verification tests (hand-written fixtures)
tests/pipelines       watchdog, ingestion-schema and evaluation-summary tests (no data)
tests/test_operations_real.py   API acceptance suite (needs the local confidential workspace)
scripts/run_operations.py       local launcher (API + console)
scripts/benchmark_operations.py serial latency benchmark against the running services
scripts/OPERATIONS.md           operator runbook
scripts/publication_scan.py     pre-commit publication gate (restricted terms loaded from the confidential root)
research/                       research guide, historical scripts, sanitised aggregate results, ledger
Dockerfile                      operations API image (no data inside; mount the confidential root)
docs/ARCHITECTURE.md  technical guide;  docs/api  generated API contract;  docs/adr  decisions
LEGACY.md, docs/legacy          register and archive of the earlier synthetic prototype
```

## Onboarding without confidential data

Collaborators can install, run the tests and read the API contract with no airline data:

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
.venv/Scripts/python.exe -m pytest                     # real-data tests skip when the workspace is absent
Set-Location apps/occ
npm ci
npm run verify                                         # typecheck + lint + unit tests
```

Pipelines additionally need `requirements-pipelines.txt` (pinned research stack) and the confidential workspace.

## Configuration

The airline data and everything derived from it stay outside this repository and outside cloud-synced folders.
Copy `.env.example` to `.env`; it documents every variable. The main ones:

| Variable | Default | Purpose |
|---|---|---|
| `AERONEXUS_CONFIDENTIAL_ROOT` | `~/AeroNexus-Confidential` | Root holding canonical data, features, events, serving models, logs and the review database |
| `AERONEXUS_API_PORT` / `AERONEXUS_CONSOLE_PORT` | `8000` / `3000` | Launcher ports (the API always binds to 127.0.0.1) |
| `AERONEXUS_CONSOLE_HOST` | `127.0.0.1` | Console bind host; non-loopback also needs `--expose-console` and allowed origins |
| `AERONEXUS_CONSOLE_MODE` | `dev` | `prod` builds once (`--rebuild` to force) and runs `next start` |
| `AERONEXUS_ALLOWED_ORIGINS` | empty | Extra exact browser origins the API accepts |
| `AERONEXUS_FULL_ACCEPTANCE` | empty | `1` makes the real-data acceptance suite strict |

The root must not lie inside the checkout, a OneDrive folder, or the folder that holds the checkout (unless that
folder is your home directory); such a root is refused and tests error instead of skipping.
If the root or any expected file is missing, `/v1/ready` fails and `/v1/capabilities` marks the affected
capability unavailable with a reason. Nothing is substituted.

## Start

```powershell
.venv/Scripts/python.exe scripts/run_operations.py                       # development console
.venv/Scripts/python.exe scripts/run_operations.py --console-mode prod    # production build of the console
```

Open <http://127.0.0.1:3000/operations>; API health is at <http://127.0.0.1:8000/v1/health>. By default
everything binds to localhost. `scripts/OPERATIONS.md` covers ports, exposure, stopping, logs and troubleshooting.
Exposing the console on a network requires access control in front of it (VPN or internal proxy); the API itself
never leaves loopback.

### Container (operations API only)

```powershell
docker build -t aeronexus-ops .
docker run --rm -p 127.0.0.1:8000:8000 -v "$HOME/AeroNexus-Confidential:/data/confidential" aeronexus-ops
```

The image contains code only. Without the mount it starts and reports every operation `NOT_READY` (`/v1/ready` → 503).
The compute-slot lock is not shared between a container (fcntl on the bind mount) and host processes (msvcrt on
Windows), so do not run heavy host pipelines against the same root while the container serves.

### Capability statuses

`/v1/capabilities` reports each method from what is actually loaded:
- `CONNECTED`: the capability is `AVAILABLE`.
- `DEGRADED`: the capability is `PARTIAL`; it runs, with the stated limitation.
- `UNAVAILABLE`: the required artifact is missing, for example costs or the simulation model.
- `NOT_READY`: the core is not loaded.

Forecast is `AVAILABLE` only when the hybrid model, the day-ahead model, both calibrations and the history are all
present. Cut allocation, cost semantics and recovery need the cost file.

## Tests

```powershell
.venv/Scripts/python.exe -m pytest tests/core tests/pipelines tests/test_operations_config.py tests/test_import_boundary.py
.venv/Scripts/python.exe -m pytest tests/test_operations_real.py         # needs the confidential workspace
$env:AERONEXUS_FULL_ACCEPTANCE = "1"                                     # strict: real forecast/simulation/recovery required
Set-Location apps/occ
node node_modules/@playwright/test/cli.js test --config playwright.operations.config.ts   # needs running services
```

Test fixtures are small and hand-written. They test logic only and are not presented as evidence.

## Model serving

- `models/serving/CURRENT.json` in the confidential root pins the model and calibration versions; `MANIFEST.json`
  records the SHA-256 of every required file.
- Verify: `python -m aeronexus_core.forecast.bundle --verify`. Write a new manifest with `--write` only after the
  new artifacts have been checked.
- A failed check disables forecasting and the reconstruction card; the rest of the service keeps working.

## Benchmarks

With the services running, `scripts/benchmark_operations.py --require-full` measures serial real-data latency per
route. Timing depends on the machine and concurrent load. Measured results stay in the confidential workspace.

## Capabilities and limits

- The cost objective uses the airline-supplied cost structure, with values in unverified solver units. It is a
  cancellation-family interpretation (`o1_cancel_family_v1`), not a full delay-versus-cancel trade-off.
- Bookings are masked at the decision cutoff, so the load-factor term is zero in decision-time runs.
- The cycle pairing (outbound, then the next return at least 20 minutes after arrival) is a schedule rule. Aircraft
  continuity is confirmed only where the snapshot shows it.
- Forecast confidence is a configured evidence label, not a calibrated probability.
- Impact figures are model expectations on a reconstructed network, not observed outcomes.
- Evaluation so far is retrospective. Prospective validation and an OCC shadow pilot are the next step.
- Research history, the model comparison register and negative results: [research/README.md](research/README.md).

## Contributing

- Branch from `main` and keep commits focused.
- Run the data-free test set above and `npm run verify` before proposing changes. After changing operations
  routes, regenerate the contract with `python scripts/export_openapi.py --operations` (a test fails if it is stale).
- Never add airline data, derived tables, models, logs, screenshots, cost values, raw column names or source labels
  to this repository. Check `git status` against `.gitignore` before every commit.

## Legacy synthetic prototype

An earlier prototype was built on a seeded synthetic network before the airline data was available. Its code is
kept unchanged for history and is registered in [LEGACY.md](LEGACY.md); its documents are archived in
`docs/legacy`. Its results came from synthetic data and are not evidence for the current system. A test enforces
that no product code imports it.
