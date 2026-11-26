# AeroNexus — NDA-safe methods handoff v1

Contains methods, structure and decisions only. It deliberately contains **no** values, counts, rates, cost
parameters, station names, dates, flight numbers or other content derived from the partner dataset.
Anyone needing results must be given access to the confidential workspace under the NDA.

## 1. Data handling
- Raw partner files are read-only; every derived artefact lives in one non-synced local workspace.
- Canonical tables carry provenance (source file and row) for every record; corrections are applied as new
  versions (v1 → v1.1) with a ledger record and validation, never by overwriting.
- Every claim is tagged with an evidence category: directly observed, experimentally validated, officially
  specified, inferred, hypothesised, unverified, blocked.

## 2. Methods used
- **Time semantics:** field meanings established by internal-consistency tests (chain continuity of the same
  aircraft), not by assumption. Ambiguous modulo-24h fields are resolved and then checked against the aircraft's
  previous and next flights.
- **Rotation reconstruction:** prospective pattern priors vs retrospective continuity fits vs global min-cost
  assignment; evaluated by masking known operated legs (single, round trip, block, mass masking) on normal and
  disruption days. Recovering the operated aircraft is not proof of recovering the planned one.
- **Event catalogue:** robust anomaly rule on daily cancellations with a baseline from earlier non-event days only;
  adjacent event days merged.
- **Cancellation selection (ML):** conditional framing — given how many flights a station had to cut, which ones.
  Time-forward split, pre-registered metric (precision at the actual cut count), simple rule baselines, linear,
  gradient-boosted (binary and learning-to-rank) and CatBoost models, ablations, a shuffled-label control, a
  per-event breakdown, and leakage audits of fields that may be recorded after the decision.
- **Cut-target optimisation:** out-and-back cycles as the decision unit; cost model built from the partner's
  solver parameter list (semantics unverified, so four sensitivity variants); greedy marginal allocation verified
  against an exact CP-SAT model; compared with the partner's actual choices against a random-choice reference.
  A variant treats cancellations to closed destinations as fixed rather than chosen.

## 3. Qualitative conclusions (no figures)
- Learned rankers did not robustly beat a simple recent-route-history rule for choosing which flights to cut;
  gains depended on fields whose recording time is unclear.
- Under the stated cost terms, the cut problem is solved exactly by a greedy method; heavier solvers add value only
  once tail, crew, connection or curfew constraints can be modelled.
- During airport/airspace closures many cancellations are forced, so "cost-optimal choice" comparisons must exclude
  them.
- The decisive missing inputs are: planned aircraft for cancelled flights, cancellation decision timestamps,
  booking snapshots before the decision, code dictionaries, and cost-parameter semantics.

## 4. Engineering practice
- Append-only ledgers (data, experiments, decisions, assumptions, failures, requirements) with code hashes.
- Background jobs supervised with explicit timeouts and exit codes; no result reported before its log is checked.
- External review mid-way; every point actioned or logged as an open item.
