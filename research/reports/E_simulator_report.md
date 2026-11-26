# E. Simulator report — historical replay (W6) and engine fidelity (W4) (CONFIDENTIAL)

## E1. What was tested
* **W6 (E-P2-W6-01)**: observed-action replay of every FY25-26 tail-day chain of OPERATED legs (365 days,
  651k legs at depth ≥ 1). Propagation rule `dep_k = a·max(0, arr_{k-1} − (turn_k − m)) + c [+ primary_k]`,
  with (m, a, c) fitted on FY24-25 only: **m = 40, a = 1.0, c = −5.0** (one-step training MAE 9.34 min).
* **W4 (E-P2-W4-01)**: the existing engine (`aeronexus_core.Simulator`) on a restricted real-data instance built by
  `research/w4_engine.py`. Placeholder crews are used, there are no connections, capacities are disabled and
  min-turn is 40 (assumption). Each tail's first leg gets its observed delay injected.

Replay modes (W6): **M1** = initial state only (decision-time-like); **M2** = + observed non-reactionary coded delays
(retrospective); **M2o** = M2 + observed block times (isolates ground propagation).

## E2. Results (W6)

| Mode | Leg MAE (min) | Bias | Daily mean-delay MAE | Daily corr | Daily OTP15 error (pp) |
|---|---|---|---|---|---|
| M1 | 16.1 | −7.2 | 6.5 | 0.93 | 11.0 |
| M2 | 10.8 | | 2.3 | 0.985 | 2.6 |
| M2 (R = RA/RB only) | 10.1 | | 2.1 | 0.991 | 1.8 |
| M2o | 9.3 | | 2.6 | 0.991 | 2.2 |
| M2o, m = 45 | 21.0 | | 16.1 | 0.993 | 20.3 |

* Error grows with chain depth (M1: 10.3 min at depth 1 → 21.0 at depth ≥ 6; M2o: 6.6 → 14.8).
* Severe event days (29 days): M2o daily mean-delay MAE 3.4 min, corr 0.997. The mechanics hold under disruption.
* Rule test against coded reactionary minutes (R* codes, hypothesis A-002): corr 0.925, MAE 3.7 min.
* Turn sensitivity: m = 45 is badly wrong. m ≈ 25–40 fits; m = 25 is best at depth ≥ 5 (12.1 vs 14.8).

**Interpretation.** Given the true new (primary) delays, tail-chain propagation is reproduced with high network-level
fidelity. The gap between M1 and M2 (16.1 → 10.8 leg MAE; 11.0 → 2.6 pp OTP error) is the value of knowing the
primary delays. Decision-time accuracy is therefore limited by *forecasting* new primary delays (W2), not by the
propagation mechanics.

## E3. Engine fidelity (W4)
Final numbers are from the idle-machine rerun (see C/F). In the first run, forced-cancelled legs were scored as 0-minute
predictions, which made the event-day bias of −85 min an artefact. That run is superseded and its failure is recorded in the ledger.

Normal day 2026-03-02 (2,081 legs, 355 tails), depth ≥ 1, timestamp-verified legs:

| Model | MAE (min) | Bias (min) |
|---|---|---|
| predict 0 | 10.39 | |
| W6 physical rule (m40, a1, c−5) | 9.98 | |
| engine, min-turn 40 | 16.48 | +13.1 |
| engine, min-turn 25 *(post hoc)* | 10.01 | +3.8 |

Caveat: on a normal day neither model beats "predict 0" by much. W4 normal-day evidence only shows the gap
*between* the engine and the calibrated rule. Propagation fidelity evidence comes from W6. The engine's +13 min bias comes
from a hard min-turn with no early-departure / turn-compression term.

Disruption day 2025-12-05 (738 operated legs): the engine force-cancels 144 legs that IndiGo operated, all late.
65 of them breach the engine's 300-min forced-cancel rule ("could not depart within 300 min"). The remaining 79 cascade
("aircraft is at X, not Y (upstream cancellation)"). The engine encodes "cancel when > 5 h late". IndiGo operated those
flights very late instead, so this rule must be learned or made configurable (ADR-P2-5).
Scored only on legs the engine operates (401 depth ≥ 1, verified timestamps), on the idle rerun: engine MAE 68.4 min (bias −51.1),
physical rule 71.7, predict-0 128.9. Both models under-predict the event's new primary delays. A post hoc min-turn sweep
(25/30/35) makes the engine worse on this day (86.5 / 79.0 / 72.3), the opposite of the normal-day result. One min-turn
value does not fit both regimes.

## E4. Limitations
* Observed-action replay: cancelled legs are absent (no tail), and swaps are already applied. The replay tests propagation,
  not the choice of actions.
* M2/M2o use future information and are retrospective, not decision-time.
* R* = reactionary is a hypothesis, supported but unconfirmed by IndiGo (J#11).
* No crew, slot or curfew effects are modelled in W6. In W4 they are neutralised.
