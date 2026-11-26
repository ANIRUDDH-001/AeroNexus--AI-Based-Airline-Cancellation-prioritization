# A. Executive summary — AeroNexus × IndiGo Phase II (CONFIDENTIAL)

**Verdict.** On IndiGo's FY24-26 leg extract (1.59 M legs), AeroNexus has three components that work on real data:
* a verified **delay-forecasting** stack (W2);
* a verified **propagation model** (W6);
* an **exact allocator** for controller-directed cut targets (W5).

It is **not ready** for constraint-driven recovery optimisation. Crew, connections, maintenance, slots and weather data
are absent, and the existing engine is biased and starves of candidates on disruption days. Recommended next step:
advisory shadow mode for forecasts and the cut-target allocator. Engine refactors (ADR-P2-2..5, 9) and the J-register
data requests come before any optimisation claim. No result is above readiness R2. Every test period was inspected at
least once, so a fresh extract is needed for pristine validation.

## What is established (evidence level R2)
* **Delay forecasting (C):** once the incoming arrival is known, next-departure delay is forecast with
  MAE 7.2 min, vs 9.8 for the calibrated physical rule and 16.5 for predict-0. The gain is −2.55 min [−2.62, −2.49] and holds
  in all four quarterly folds.
  * Day-ahead forecasts gain only 1.3 min over flight history.
  * For arrival delay and day-ahead P(> 15 min), ML adds nothing over simple rules. These are negative results, accepted.
  * Uncertainty intervals under-cover and need recalibration.
* **Propagation (E):** given true primary delays, tail-chain replay reproduces daily mean delay with a correlation of 0.99 and
  an OTP15 error of 2.6 pp. Decision-time accuracy is limited by forecasting the new primary delays, not by the mechanics.
* **Allocator correctness (D):** greedy equals the optimum on 121/121 exhaustively enumerated real instances, all fixtures pass,
  and it matches CP-SAT on 1,730/1,730 instances.
* **Reconstruction (B5):** the R2 tail reconstruction lifts top-1 on disruption mass masks from 0.59 to 0.67. With
  abstention, accuracy is ≥ 0.94 at 50 % coverage.
* **Data QA (B2):** timestamps are 99.76 % chain-consistent. Part of the extreme-delay tail is a data artefact.

## What is negative or undetermined
* **Cancellation ML (B4):** no gain over "routes cut in the last 7 days". ΔP@k is +0.007 with 95 % CI [−0.018, +0.027]. The
  negative control sits at the base rate, so there is no leakage. This negative result is accepted.
* **Value vs IndiGo (D4):** under the cancel-cost model, IndiGo's cuts cost about 1.37× the model optimum. A one-line
  frequency rule reaches 1.21×. This reflects what the model omits, not a finding that IndiGo chose badly. Heuristic
  rankings flip with the unverified load weight.
* **Delay vs cancel (D5):** the break-even ranges from 2 to 893 minutes depending on the unit of delay cost, which is
  unconfirmed. No recommendation can be made until IndiGo answers J#4.
* **Existing engine (E3/F1):**
  * On a normal day it shows a +13 min bias (MAE 16.5 vs 10.0 for the calibrated rule).
  * On the 2025-12-05 event day it force-cancels 144 legs that IndiGo actually operated.
  * It returns empty plans because candidates are pruned before feasibility (candidate starvation).
  * A full day needs 4.4 s with only S = 1 scenario, so it needs about 10× speed-up.

## Decisions needed from IndiGo (J register, top 5)
1. J#4 cost-parameter units and semantics.
2. J#1 planned tail rotation.
3. J#9 crew rosters and pairings.
4. J#8 passenger connections.
5. J#2 / J#15 decision timestamps and closure log.

## Process
* Everything ran natively on one local machine. No subagents, no external compute and no data transfer. Kaggle was
  declined for confidentiality.
* The ledger holds 42+ experiments, 23+ failures and 16+ decisions, all append-only and each with a reproduce command.
* The final process audit is in L4.
