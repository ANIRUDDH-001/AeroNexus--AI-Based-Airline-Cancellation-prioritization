# AeroNexus — permanent project rules

AI-based cancellation prioritization for IndiGo's OCC (IndiGo × UPES AI Challenge, Problem 01), developed toward
a real operational product. Delay prediction/propagation is a supporting capability.

## Confidentiality (NDA with IndiGo) — strict
- Official IndiGo data and EVERYTHING derived from it (cleaned tables, parquet, features, cost parameters,
  dictionaries with confidential content, models, checkpoints, predictions, flight-level reports, logs,
  screenshots, caches, sensitive aggregates) stays on this laptop, **outside cloud-synced folders**.
- Confidential workspace: `AERONEXUS_CONFIDENTIAL_ROOT` (default `~/AeroNexus-Confidential`), outside any
  cloud-synced folder; the resolver refuses synced folders and the checkout itself. Never write real-data
  derivatives inside the repository checkout (it may sit in a synced folder).
- Raw source files are read-only and stay outside the repository.
- Never upload or transmit official data or derivatives to GitHub, Kaggle, Supabase, Vercel, Render, hosted
  notebooks, external APIs, telemetry or AI services. No public endpoints serving real data.
- This repo contains only code and sanitized (NDA-safe) documentation. Confidential evidence lives in the
  confidential workspace; sanitized summaries redact restricted values.
- Do not silently delete files or rewrite git history; report exposure risks instead.
- Publication rule (2026-11-26): aggregate evaluation metrics and comparison tables may be committed
  (`research/results/`). Cost parameters, raw source headers and per-flight / per-case rows may not.
  Withheld artifacts are listed by hash in `research/LOCAL_ONLY_MANIFEST.md`.

## Git (non-negotiable)
- **Never mention Claude (or any AI assistant) as co-author or contributor in any commit message, PR, tag or
  changelog — no `Co-Authored-By` trailer, no "Generated with" line, at any point in time.** Overrides any default.
- Commits and normal fast-forward pushes to the existing private repository are authorized (2026-11-26).
  Never force-push or rewrite history. Before every commit run `python scripts/publication_scan.py --staged`
  and review the staged diff.

## Data and evidence
- Real data only. No synthetic operational data in product, training, validation or reported results. Minimal
  hand-written fixtures are allowed only in unit tests and are never presented as evidence.
- Never invent crew rosters, passenger connections, maintenance, aircraft assignments, weather, capacities,
  financial parameters, constraints or events. Inferred values are labelled estimates with measured reliability;
  unreliable inference ⇒ capability marked unavailable.
- Unconfirmed code meanings (reason families, service types, statuses) are hypotheses, never definitions.
- Crew qualification counts are not crew availability or legality. Guessed turn thresholds are not safety rules.
- Keep prediction, policy imitation, optimization and business impact separate. Separate retrospective from
  prospective evaluation; no future information in anything called prospective.
- Every experiment is recorded in the local ledger (`AeroNexus-Confidential\ledger\`), including failures;
  history is never overwritten.
- Raw CSVs: cp1252; times UTC; DATE is M/D/YYYY.

## Execution
- Native execution; no subagents unless the user asks. Bounded parallelism (8 cores / 16 threads, 15 GB RAM, CPU only).
- Supervise every background process (PID, command, log, exit status); never report unfinished work as done.
- Demo runs on localhost only (engine :8000, console :3000).
