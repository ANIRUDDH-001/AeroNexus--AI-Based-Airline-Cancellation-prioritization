# D. Optimisation report — W5 verification, cost semantics, W7 comparative recovery (CONFIDENTIAL)

## D1. Problem actually solved
Controller-directed cut target: for each (date, station s), given K out-and-back cycles to cut, choose which.
Cost model (IndiGo parameters, units unverified, A-005):
`Σ_routes n·base·(1 − min(MAXRED, RED·(f − n))) + FULL·Σ load factor of cancelled legs`, where base is 75k domestic / 150k international,
RED is 20 % per alternative, MAXRED is 75 % and FULL is 40k. The problem is separable by destination and discrete-convex, so greedy marginal allocation is exact.

## D2. Verification (W5, E-P2-W5-01) — correctness: established
* 60 seeded days, 158 real instances. Leg-level independent cost = vectorised cost = table cost on 100 % of greedy and actual sets.
* **Exhaustive enumeration** of all K-subsets on 121 instances (up to 17,205 subsets each): greedy = optimum on **121/121**,
  max relative gap 0. 5 instances have tied optima.
* Six hand-built boundary fixtures (K=1, K=n−1, f=1, MAXRED binding, ties, zero load): all pass.
* Phase I: greedy = cycle-level CP-SAT on 71/71, and on 1,730/1,730 in O1v2.

## D3. Cost semantics (W5, E-P2-W5-02)
`handoff/cost_semantics_registry_v1.md`: 55 parameters, **9 exercised by any experiment** (cancel family 6, delay 3).
The rest need data that is absent (weather, crew, connections, maintenance, slots) or are solver switches. Six blocking
semantic questions are listed there. **Constraint-driven mode is not executable on current data** (ADR-P2-7).

## D4. Comparative recovery (W7, E-P2-W7-01)
1,730 station-day instances, 5,818 cut cycles. Every policy gets the same K. Costs are relative to the model optimum.
**Caveat (important):** ACTUAL includes cycles to destinations that were effectively closed (forced). The fair
ACTUAL-vs-model comparison is O2 (forced cycles pinned) below. W7's value is the *heuristic baseline ladder*.

| Policy | default: total cost / OPT | median regret | load ×5: cost / OPT | no load term: cost / OPT | P@k vs IndiGo's choice |
|---|---|---|---|---|---|
| OPT (model optimum) | 1.000 | 0 % | 1.000 | 1.000 | 0.148 |
| FREQ (cut where most alternatives remain) | **1.214** | 8.4 % | 1.191 | 1.308 | 0.101 |
| RANDOM (mean of 20) | 1.520 | 70.8 % | 1.331 | 1.879 | 0.073 |
| ACTUAL (IndiGo) | 1.556 [1.41, 1.73] | 44.9 % | 1.271 | 2.060 | 1.000 |
| LOWLOAD (cut least-loaded) | 1.587 | 61.3 % | **1.123** | 2.362 | 0.207 |
| PERSIST (cut routes cut most in last 90 d) | 1.771 [1.60, 1.95] | 98.8 % | 1.370 | 2.462 | **0.255** |

[ ] = day-block bootstrap 95 % CI (645 days).

**Forced-pinned comparison (O2, headline).** Excluding closed destinations (≥ 80 % network-wide cancelled):
IndiGo's actual total cost is 1/0.731 ≈ **1.37× the model optimum**, its cost is 0.889× random, and P@k is 0.168 vs random 0.066.
With the post hoc floor of 5 departures: 1.47× optimum, 0.953× random.

**Interpretation.**
1. Under the cancel-cost family alone, the optimum concentrates cuts on high-frequency routes, where the frequency
   reduction lowers cost. A one-line frequency rule recovers most of that (1.21×).
2. IndiGo's choices sit near random *under this model*. That says the model omits what drives IndiGo (crew, aircraft
   position, connections, slots, curfews). It does not say IndiGo chose badly. The policy best at imitating IndiGo (PERSIST)
   is the worst under the model: **imitation and model-optimality point in opposite directions.**
3. Rankings of heuristics flip with the unverified load weight (LOWLOAD best at ×5, worst at ×0). Value claims are conditional on J#4.

## D5. Delay vs cancel (analytic, W7 part 2)
Domestic out-and-back, 186 seats, LF 0.914; cancel cost 223k (no frequency reduction) or 111k (max reduction); max allowed delay 300 min.

| Reading of "delay cost per minute" | Break-even delay (no red.) | Break-even (max red.) | Implication |
|---|---|---|---|
| per flight, plus base 25k | 693 min | 243 min | delay almost always preferred within 5 h |
| per passenger, plus base | 5 min | 2 min | cancel preferred for nearly any delay |
| per flight, no base | 893 min | 443 min | never cancel within 5 h |

The delay-vs-cancel decision is **entirely determined by an unverified unit** (J#4 question 3). Until it is confirmed, no
delay/cancel trade-off recommendation should be shown to controllers.

## D6. Limitations
Cycle pairing is an approximation (R2: same-tail return 80.6 %, 64 % at small stations). Cancelled-leg load uses type-modal
seats. The model covers one station-day at a time, so network coupling (aircraft/crew flow between stations) is not modelled. OPT is optimal for the model only.
