# L. Execution audit — Phase II (CONFIDENTIAL)

Source of truth: `ledger/process_registry.jsonl` (start / completed / failed / exited_without_result events) and
`runs/*.hb` heartbeats, both written by `research/runtime.py`. Watchdog: `python research/runtime.py watch`.

## L1. Execution rules
| Rule | Compliance |
|---|---|
| Native execution only, no subagents, no delegation | complied: all work ran as local Python processes started from this session |
| No GitHub access, pushes or commits | complied: no git command was run against any repo; the engine repo was imported read-only |
| No Kaggle / external compute / data transfer | complied: Kaggle declined (CLAUDE.md forbids transfer of derivatives); nothing was uploaded |
| Data stays in the confidential workspace | complied: all outputs are under `AeroNexus-Confidential/`; the engine repo received no files |
| No paid resources | complied |
| Record failures, never overwrite history | complied: append-only ledger; superseded runs are recorded as decisions/failures, not deleted |

## L2. Jobs
| Job | Experiment | Final state | Notes |
|---|---|---|---|
| J-W0-review2 | Phase I re-run | completed | output identical to original |
| J-W1-ts | timestamps | completed | |
| J-W1-pax | pax/capacity | completed (2 runs) | first run reported Infinity LF (seats=0); superseded, decision recorded |
| J-W2-data | feature table | completed | rebuilt once: station windows included ts_bad legs (min −1,249) |
| J-W2-ml-smoke_A0 / -smoke | delay ML smoke | completed | smoke A0 exposed early stopping at 8 trees → amendments A1/A2 before full run |
| J-W2-ml | delay ML 4 folds | completed after one crash + checkpoint resume (MLP arg) | long LightGBM/screening fits; watchdog flagged "no heartbeat" with CPU busy → productive |
| J-W2-eval(-smoke) | evaluation | full: completed; smoke exited_without_result *by design* (outputs to W2_delay_smoke, not the declared path) | |
| J-W3-r2(-smoke) | reconstruction | completed | pairing stage ran ~10 min without inner heartbeat (productive) |
| J-W4-engine(-smoke) | engine profiling | smoke exited_without_result by design; first full run superseded by idle rerun | 6 failures recorded (2 crashes, crew requirement, mixed types, forced-leg scoring, contention) |
| J-W5-overify | optimiser verification | completed | v1 killed as unproductive (per-subset groupby), vectorised, rerun |
| J-W6-replay | replay | completed | first attempt crashed (index alignment), fixed |
| J-W7-recovery | recovery | completed | |
| J-C1-follow, J-C1-ties | cancellation ML | completed | |

## L3. Parallelism and resources
Up to 4 concurrent jobs. Memory headroom fell to ~1 GB at peak, so no further jobs were started then. Thread caps were used:
W2 8 threads, C1 4, the others 1. Latency measurements (W4) were repeated on an idle machine because the contended run was
invalid for timing.

## L4. Orphan check
See final process audit at completion (appended below).

**Final process audit (2026-11-26, after J-W2-eval):**
* Registry: 17 jobs and 58 events. **No job is left in `start` state.** 15 completed; 2 smoke jobs exited without result by
  design.
* Watchdog: 0 running jobs.
* OS process list: no research Python process is running. The only Python processes are the user's MCP tool servers
  (basic-memory), which were not started by this work.
* **No orphan processes.** The W2 resume ran 2,190 s with peak RSS 4.08 GB; the W2 crash and resume are ledgered.
