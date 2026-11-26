# AeroNexus — Data requirements register v1 (CONFIDENTIAL, local only)

Each row: what is missing, the measured evidence that it matters, what it blocks, and the smallest useful ask.
Priorities: H = blocks the core cancellation-prioritisation claim; M = limits accuracy/realism; L = nice to have.

| # | Missing / ambiguous item | Evidence (measured on the IndiGo extract) | Blocks | Smallest useful ask | Pri |
|---|---|---|---|---|---|
| 1 | Planned tail (REG) of cancelled legs / planned rotation plan | REG null on 100 % of cancelled legs; best reconstruction R_global top-1 only 0.63–0.72 under mass masking (R1) | tail-level optimisation, aircraft-continuity constraint, swap modelling | planned REG per leg as of D-1 for event days | H |
| 2 | Decision timestamp of each cancellation | not in extract | "cancel close to now" cost term (1M within 5 h), prospective evaluation, lead-time analysis | time the cancellation was entered (OCC log) | H |
| 3 | Meaning of [restricted] families (A, C, E, O, Q, R, T, W …) | 13 families; seasonality suggests Q = fog (hypothesis A-001) | event typing, label filters | IndiGo code list | H |
| 4 | Unit, currency and conditionality of solver cost parameters | Data_Indigo.pdf gives values without units (A-005) | absolute cost claims; O1 is relative only | one-page semantics note per parameter | H |
| 5 | Timing of booked-pax figure for cancelled legs | cancelled legs median 156 booked vs 186 operated; cannot tell if counted before or after re-accommodation | load-based features (possible leakage), "fully booked" cost term | timestamp/definition of the PAX field | H |
| 6 | Seats/configuration on cancelled legs | seats = 0 on 98.7 % of cancelled legs | load factor of cancelled legs (currently modal seats of planned type) | planned config per cancelled leg | M |
| 7 | Pax figures 2024-04-01 .. 2024-05-13 | reporting gap (43 days, >90 % zero) | training data for that window | re-extract or confirm unavailable | M |
| 8 | Passenger connections / itineraries (PNR-level or O&D flows) | not in extract | connection-break and multileg costs | anonymised connecting-pax counts per leg pair | M |
| 9 | Crew rosters / pairings and standby | only qualification validity (37,062 IDs) | crew feasibility, crew-driven events (Dec 2025 crisis, EV-020) | anonymised pairing per leg for event days | M |
| 10 | Curfew time zone and ambiguous dates | 54 ambiguous, 23 day/month-swapped rules | curfew constraint correctness | confirm local time + date format | M |
| 11 | Delay code dictionary (RA/RB etc.) | RA+RB = 58 % of delay minutes; behaves as reactionary (propagation fit) | root-cause vs reactionary split | IndiGo delay code list | M |
| 12 | Weather advisories (red/amber) per airport-time | cost table references them; no feed in extract | weather cost reductions | historical advisory log | L |
| 13 | Meaning of crew qualification codes (CP, FO, CA, LD …) | inferred only (A-006) | crew pool description | code list | L |
| 14 | Confirmation that Y/Z = cancelled scheduled pax flights in Q1–Q3 FY24-25 extracts | Y/Z occur only in those files and are ~100 % cancelled; J has 0 cancellations there (ledger: A-003 superseded) | label definition across years; planned-type coding differs (Y/Z base types vs J subtypes) | one-line confirmation | M |
| 15 | Airport / airspace closure and restriction log (incl. partial restrictions) | forced-vs-discretionary split currently inferred from ≥80 % cancelled share; misses partial airspace restrictions (Gulf event) | fair evaluation of cancellation choices; optimiser constraints | NOTAM/OCC closure log for event days | H |

All figures above come from local experiments recorded in `ledger/` (E-, D-, A- ids).
