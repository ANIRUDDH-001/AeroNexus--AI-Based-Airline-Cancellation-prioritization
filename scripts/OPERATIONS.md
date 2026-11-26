# AeroNexus local operations

## Start and stop

From the AeroNexus checkout in PowerShell:

```powershell
.venv/Scripts/python.exe scripts/run_operations.py
```

Open [Disruption control](http://127.0.0.1:3000/operations). See [API health](http://127.0.0.1:8000/v1/health), [readiness](http://127.0.0.1:8000/v1/ready) and the local [OpenAPI document](http://127.0.0.1:8000/openapi.json).

The launcher refuses occupied ports. Ports, console host and console mode also read `AERONEXUS_API_PORT`, `AERONEXUS_CONSOLE_PORT`, `AERONEXUS_CONSOLE_HOST` and `AERONEXUS_CONSOLE_MODE` (see `.env.example`). `--console-mode prod` builds the console once (`--rebuild` forces a new build) and serves it with `next start`. A non-loopback `--console-host` requires `--expose-console` and matching `AERONEXUS_ALLOWED_ORIGINS`; the API stays on 127.0.0.1 and access control must come from the network in front of the console. Set `--console-port 3001` or `--api-port 8001` to change ports. Ctrl+C stops both services when started in a terminal. For a hidden launch, create the job's `.stop` file in the confidential `runs` directory. The supervisor log gives the job name. Service logs are in `logs/product` in the same confidential root.

Core calculations share a compute slot with research and require machine-wide memory headroom. If the service reports a busy slot or insufficient headroom, retry after the active research job ends. Historical read-only views stay available.

## Prerequisites

- Use the repository `.venv` for startup, tests and benchmarks. Its dependencies are declared in `requirements-dev.txt`, including the trained model's LightGBM version.
- Node.js 24 was verified with the installed dependencies in `apps/occ/node_modules`.
- The launcher defaults to `~/AeroNexus-Confidential` (home-relative). Set `AERONEXUS_CONFIDENTIAL_ROOT` to another local copy outside synced folders.
- Canonical inputs are `data/canonical/legs_v1_1.parquet` and `data/features/ts_confidence_v1.parquet`. The cost registry, crew and curfew files use `data/canonical`. The event catalogue uses `reports/eda/events_v2.csv`. Evidence uses `handoff/phase2`. Models and calibration use `models/serving`.
- Startup and normal use work offline with dependencies already installed.

## API and data

- `GET /v1/health`, `/v1/ready`, `/v1/capabilities`, `/v1/models` and `/v1/reliability` report service, data, artifacts and targeted reliability evidence.
- `GET /v1/overview`, `/v1/flights`, `/v1/aircraft`, `/v1/stations/{station}` and `/v1/quality` query observed data. `/v1/events`, `/v1/replay` and `/v1/research` serve disruptions, decision-time state and evidence.
- `POST /v1/candidates` and `/v1/allocate` call the real cut allocator. The default ranking is exact top-k distinct plans, with explicit equal-cost ties. Alternatives can also be grouped by distinct objective values or distinct cut counts. Verified selections use `/v1/controller-decision` and are stored in the confidential `integration_coordination/controller_review.sqlite3`.
- `POST /v1/forecast`, `/v1/reconstruct`, `/v1/allocation-impact` and `/v1/recovery` depend on the corresponding core methods. Allocation impact requires the `result_request_id` from the verified allocation and its original inputs. Confirm exposure in `/v1/health` before acceptance.
- Operating dates and intervention windows use IST. Decision cutoffs and actual times use UTC. Responses carry request, dataset and contract metadata and identify the decision snapshot when one is used.

The schedule comes from the final historical extract. The cutoff masks future actuals, future assignments and bookings with undocumented timing. Cancellations become visible at scheduled departure. Costs use unverified solver units. Experimental network recovery has its own mode and feasibility scope. The console records historical review choices locally. Dispatch and full operational certification require separate systems and evidence.

## Verify

```powershell
.venv/Scripts/python.exe -m pytest tests/test_operations_real.py
Set-Location apps/occ
npm run typecheck
npm run test
node node_modules/@playwright/test/cli.js test --config playwright.operations.config.ts
```

Set `AERONEXUS_FULL_ACCEPTANCE=1` before running the Python and Chromium suites to require real forecast, simulation, reconstruction and recovery workflows. The full check fails if required artifacts or methods are unavailable.

With the local services already running, execute `.venv/Scripts/python.exe scripts/benchmark_operations.py --require-full` from the checkout for serial real-data latency measurements. Each core request acquires the shared compute slot. Use the confidential research supervisor's light admission mode for API suites, because the API acquires the slot for each core call. Run serially with browser verification and bulk research jobs.

Run browser tests while the local console is running. Set `OCC_OPERATIONS_URL` for alternate ports and `OCC_CHROMIUM_EXECUTABLE` to an installed compatible Chrome or Chromium when the pinned Playwright browser is unavailable offline. The suite disables screenshots, traces and videos. Any error context stays in confidential product logs.

If canonical readiness fails, check the configured root and expected files. If a core method is unavailable, confirm the local core update and restart the services.
