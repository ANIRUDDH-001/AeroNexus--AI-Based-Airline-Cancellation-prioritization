# J. Data requirements register v2 (CONFIDENTIAL, local only)

Supersedes `handoff/data_requirements_v1.md` (kept unchanged for history). New or re-prioritised rows are marked **[P2]**,
with the Phase II measurement that motivates them. Priorities: H = blocks a core capability, M = limits accuracy/realism, L = nice to have.

| # | Missing / ambiguous item | Evidence (measured) | Blocks | Smallest useful ask | Pri |
|---|---|---|---|---|---|
| 1 | Planned tail of cancelled legs / planned rotation plan (D-1) | REG null on 100 % of cancelled legs; R1/R2 reconstruction top-1 well below 1 under correlated masks (R2) | tail-level optimisation, swaps, H0 turn features for day-ahead | planned REG per leg as of D-1 for event days | H |
| 2 | Decision timestamp of each cancellation / delay / swap | not in extract | "cancel close to now" cost, prospective evaluation, imitation-vs-decision-time split | OCC action log with entry times | H |
| 3 | Reason-family meanings | 13 families (A-001 hypothesis) | event typing, forced vs discretionary | IndiGo code list | H |
| 4 | Units/currency/conditionality of the 55 solver parameters | **[P2]** registry: only 9/55 parameters exercisable; W7 delay-vs-cancel break-even moves from minutes to never across readings | constraint-driven optimisation, absolute cost claims | one-page semantics note (6 questions in cost registry) | H |
| 5 | Timing/definition of booked-pax figure | **[P2]** booked LF on cancelled legs 0.732 vs 0.857 operated (W1_pax); cannot separate "IndiGo cuts low-load" from "pax re-accommodated before snapshot" | load-based cost term, pax features | snapshot time of PAX field | H |
| 6 | Seats/config on cancelled legs | **[P2]** seats=0 on 19,561 cancelled legs (W1_pax) | load factor of cancelled legs | planned config per cancelled leg | M |
| 7 | Pax figures 2024-04 .. 2024-05-13 | 100 % / 41.8 % missing (W1_pax) | training data for that window | re-extract or confirm unavailable | M |
| 8 | Passenger connections / O&D flows | absent | connection costs, misconnect metrics in engine | anonymised connecting-pax per leg pair | M |
| 9 | Crew rosters / pairings / standby | **[P2] raised to H**: engine force-cancels every leg without crew; placeholder crews make swaps infeasible (W4) | engine use on real data, crew-driven events, swap evaluation | anonymised pairing per leg for sample days | **H** |
| 10 | Curfew time zone and ambiguous dates | 54 ambiguous / 23 swapped rules | curfew constraint | confirm local time + format | M |
| 11 | Delay-code dictionary (R*, RA/RB …) | **[P2]** W6 rule test: modelled reactionary vs coded R* minutes corr 0.925, MAE 3.7 (hypothesis supported, unconfirmed) | primary-vs-reactionary split for forecasting | IndiGo delay code list | M |
| 12 | Weather advisories | cost table references them; none in extract | weather cost terms, D1 accuracy on event days | historical advisory log | M **[P2] ↑** |
| 13 | Crew qualification code meanings | inferred only (A-006) | crew pool description | code list | L |
| 14 | Confirm Y/Z = cancelled scheduled pax flights FY24-25 | A-003 | label definition across years | one-line confirmation | M |
| 15 | Airport/airspace closure & restriction log | forced-vs-discretionary split inferred (≥80 % share rule) | fair evaluation of cancellation choices | NOTAM/OCC closure log for event days | H |
| 16 | **[P2]** Real-time primary-delay causes (ATC flow, weather holds, technical) with entry times | W6: initial-state-only replay (M1) leg MAE 16.1 vs 10.8 when observed primary delays are added (M2); most decision-time error = unseen new primaries | D3/D4 accuracy, scenario sampler | timestamped delay-code entry feed | H |
| 17 | **[P2]** Movement-message timestamp provenance (ACARS vs manual) | 12,999 legs corrected under chain test, 3,702 unresolved, 497 with dep delay < -60 (W1 timestamps) | label quality, ts_bad exclusions | source flag per ATD/ATA | M |
| 18 | **[P2]** Airport slot / stand capacity and ATC flow restrictions | engine capacities disabled in W4 (no data) | capacity constraints in simulator | declared capacities for top-20 stations | M |
| 19 | **[P2]** Historical controller recommendations/overrides (if any tool is in use) | none | online evaluation, imitation vs optimisation separation | export of OCC decision log | L |
| 20 | **[P2]** Maintenance plan / MEL state | absent; 2 cost parameters reference maintenance | swap feasibility, AOG modelling | sample days of maintenance slots | M |

All figures come from local experiments recorded in `ledger/`. No data from this register has left the confidential workspace.
