# AeroNexus × IndiGo — Executive summary, self-review, next steps (v1, CONFIDENTIAL — local only)

Session date 2026-11-25. All numbers are measured on the IndiGo extract (FY24-25, FY25-26) and traceable to
`ledger/` records. "Modelled" = computed under IndiGo's solver cost parameters whose units/semantics are unverified.

## 1. What we now know (evidence-backed)
1. **Data foundation.** 1,586,162 leg records with provenance. Times are UTC; the delay field is modulo 24 h.
   A midnight bug in my own v1 resolution (4,675 legs) was found and fixed (v1.1; 97.4 % chain-consistent vs 3.6 %).
2. **Cancellation labels.** In Q1–Q3 FY24-25 cancelled scheduled flights are coded service type Y/Z, not J
   (A-003 reversed). Scheduled-pax cancellations: 19,597 over two years.
3. **Cancellations come in cycles.** In most cancellations the return leg is also cancelled the same day (88.6 %
   overall), so the decision unit is the out-and-back cycle.
4. **Disruption events.** 24 events cover 61 % of cancellations; the largest are the Dec-2025 crew crisis,
   the Feb–Mar 2026 Gulf disruption, winter fog, May-2025 northern closures and the Jul-2024 outage.
5. **Delay propagation is predictable.** Next departure delay ≈ max(0, incoming delay − (ground time − 35 min)),
   median abs. error 8 min; reactionary codes (RA/RB) carry ~58 % of delay minutes.
6. **Aircraft reconstruction for cancelled flights is limited.** Cancelled legs have no tail. Best method recovers
   the right aircraft 80–93 % on light masking but 63–72 % (lower bound) on heavy-cancellation days.
7. **ML for "which flights to cut": advantage not shown on this split with fixed hyperparameters.** Overall, best
   models (P@k ≈ 0.31) ≈ a recent-route-history rule (0.29). On discretionary cuts only (closed destinations removed)
   ML with booking features leads (≈0.30 vs 0.26–0.27), but without booking features it trails (0.23–0.25), so the
   verdict hinges on when booking counts are recorded. Planned-aircraft type is a confirmed label proxy (Y/Z rows use
   base codes) and is excluded. Not yet tried: tuning, rolling-origin training, short-window persistence features.
8. **The cost-model optimiser is exact and fast.** Under IndiGo's stated cost terms every per-destination cost
   curve was convex (3,323/3,323), greedy matched CP-SAT on the allocation (1,730/1,730) and a cycle-level binary
   CP-SAT model on a sample (71/71); max solve 0.58 s.
9. **IndiGo's discretionary choices are partly cost-aligned.** With closure-forced cancellations fixed (closed =
   ≥80 % of departures cancelled and ≥5 scheduled; the size floor was added post hoc after review), IndiGo captures
   ~13–33 % of the modelled saving available over random (27–53 % excluding the Gulf event), depending on how the
   frequent-route discount is read; agreement with the cost-optimal set is 2.3–2.9× random. Without the floor the
   figure was 32 %, partly an artefact of thin destinations. All modelled, cost terms only.

## 2. Recommended direction (for decision, not yet implemented)
- Product core for Problem 01: **cost-aware cut-target recommender** at cycle level (greedy-exact), seeded with
  the **route-persistence signal** and an explicit **forced-vs-discretionary** split; the delay-propagation model
  supports Challenge 02.
- ML role: risk/persistence features and calibrated probabilities, not a primary ranker, until pre-decision
  booking snapshots and decision timestamps exist.
- Heavier solvers (MILP/CP-SAT/LNS) earn their place only when tail, crew, connection or curfew constraints can be
  modelled; that needs data items 1, 2, 8, 9 of the requirements register.

## 3. Adversarial self-review (what could be wrong)
- **Cost semantics unverified (A-005).** All "saving" figures are modelled in unknown units; the frequent-route
  discount term is the one IndiGo's behaviour fits least — it may be mis-interpreted.
- **Decision time unknown.** Every comparison is retrospective; the cancel-close-to-now term (largest cost) is not
  modelled. Prospective claims are not supported yet.
- **Forced-cancellation rule is crude.** The ≥80 % closure threshold (pre-registered) misses partial airspace
  restrictions (Gulf event still negative). Not retuned to avoid fitting to results.
- **Cycle pairing is heuristic** (81 % same-tail on operated legs); cycles anchored at the busier station only.
- **Booking-field timing is ambiguous**; load-based terms and features may contain post-decision information.
  Load had to be imputed for 5.1 % of cancelled vs 0.6 % of operated legs.
- **Test concentration.** The crew crisis and Gulf event dominate the later test period; per-event and
  largest-excluded results are reported, but small events are noisy.
- **Shuffled-label control** is not a clean null overall (keeps cross-group destination signal) but is exactly
  random on the discretionary split.
- **Forced rule flags mostly thin destinations** (median 2 scheduled departures); O2 rerun with a ≥5 floor (post hoc).
- **My own bugs this session**: delay midnight bug, J-only label filter, event threshold inflation, two timeouts —
  all fixed and logged; others may remain undetected in code not yet independently reviewed.
- **Not done:** delay ML tasks, engine profiling on a real day, simulator replay, R2 reconstruction variants,
  written feature-availability catalogue, per-parameter cost semantics table.

## 4. Next steps (proposed order)
1. Send IndiGo the data-requirements register (top asks: planned tails, decision timestamps, booking snapshot
   timing, code lists, cost semantics).
2. Delay ML tasks on legs v1.1 (classification / quantile / propagation depth) with the same pre-registration rigour.
3. Profile the existing engine on a real disruption day; retain/refactor/replace assessment.
4. Prototype the cut-target recommender (offline, local) with forced/discretionary split and sensitivity bands.
5. Simulator replay of 3–5 catalogued events; compare actual vs recommended under the delay model.

## 5. Discussion questions for IndiGo / mentors
1. What do [restricted] families A, C, E, O, Q, R, T, W and delay codes RA/RB mean?
2. Units and conditions of the solver cost parameters; is "frequent route reduction" per remaining frequency?
3. When is the booked-pax figure captured for cancelled flights?
4. Can planned tail assignments and cancellation decision timestamps be shared for event days?
5. Is the curfew file in local time, and what do the weekday codes mean?
6. Were Y/Z service types the cancellation encoding in early FY24-25 extracts?
