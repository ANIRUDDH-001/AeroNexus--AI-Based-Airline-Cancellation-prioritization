# C. Model benchmark — W2 delay ML (E-P2-W2-01/02) (CONFIDENTIAL)

Source: `experiments/W2_delay/` (computed by `research/delay_eval.py`, rendered by `research/report_c.py`).
Folds: F1, F2, F3, F4 (rolling origin, test = one FY25-26 quarter each; ALL = pooled).
Population: operated legs with tail and verified timestamps (own and incoming). Cancelled legs excluded (survivorship).
Design, folds, models and amendments A1/A2 were pre-registered before full results; FY25-26 was seen in Phase I EDA, so this
is not a pristine prospective test (B0).

Tasks: **D1** dep delay at H0 (schedule only) · **D3** dep delay at H1 (incoming arrival known + same-day station features) ·
**D3c** D3 without same-day station/network features (recursion model) · **D2** arr delay at H2 (own departure known) ·
**C15** P(dep delay > 15) at H0/H1 · **D4** recursive multi-leg propagation.

## C0. Key findings (read this first)
1. **D3, next departure once the incoming arrival is known (H1): ML is the clear winner.** Pooled MAE is 7.07 min (hybrid =
   physical rule + LightGBM residual) vs 9.78 for the calibrated physical rule, 13.1 for persistence and 16.5 for zero. ΔMAE
   vs the physical rule (D3c, no same-day features) is −2.55 min, 95 % CI [−2.62, −2.49] by day blocks and [−2.72, −2.41] by
   week blocks. The gain holds in every quarter (C2). The same-day station features add only ≈ 0.15 min (D3 vs D3c), so the
   simpler D3c is the recommended production model.
2. **D1, day-ahead (H0): a small, real gain.** LightGBM-L1 scores 15.01 vs 16.33 for the flight-number history (−1.32, CI
   [−1.59, −1.08]; week blocks [−1.98, −0.74]). It is better in all four quarters. But L1 shrinks towards the median, so on
   long delays (y ≥ 60) it is worse than history (105.8 vs 90.8). Schedule-only information cannot foresee large disruptions.
3. **D2, arrival once departed (H2): ML adds nothing practical.** The best model (ridge) beats "departure delay + historical
   block" by 0.025 min. Use the simple rule.
4. **C15 P(delay > 15):**
   * At H1 the classifier is strong: PR-AUC 0.88 vs a base rate of 0.20, ECE 0.008.
   * **At H0 LightGBM does not beat the historical flight-number frequency** (PR-AUC 0.474 vs 0.500; Brier 0.1375 vs 0.1344).
     Negative result: use the historical rate for day-ahead risk flags.
   * Calibration degrades on event days (ECE 0.08 at H0).
5. **Quantiles under-cover.** Nominal 80 % intervals cover 75 % overall and only 11 % (D1) or 57 % (D3) of delays ≥ 60 min.
   They need conformal recalibration before use in a scenario sampler.
6. **D4 recursion: errors compound.**
   * Depth-1 MAE is 6.75, rising to 10.7 at depth 2 and 15.3 at depth 5. The oracle one-step stays at about 7, so the
     growth comes from feeding back predicted arrivals.
   * The ML core beats every baseline at every depth, but its margin over predict-0 shrinks from 7.5 min to 3.1 min.
   * Forecasts beyond 2–3 legs ahead need scenario sampling, not a point recursion.
7. **Screening (F4 only): no other family beats LightGBM.** On F4 the hybrid scores 6.77 and LightGBM-L1 6.82, ahead of
   CatBoost (400k subsample) 6.96, XGBoost 7.05, MLP 7.55, RF 7.94 and ExtraTrees 8.84. In C3 the evaluator auto-selected
   CatBoost as the "best D3 ML" across rows with different n; that D3 row is therefore F4-only. Use the D3c row for the pooled claim.
8. **Caveats.**
   * Several F3/F4 LightGBM fits hit the 3,000-tree cap, so a slightly better model may exist. This is a conservative bias.
   * Event-quarter F3 (Dec-2025) is the hardest fold for every model.
   * The test periods are not pristine (B0).

## C1. Pooled metrics (minutes) — primary metric MAE

### D1

| model | n | MAE | RMSE | MedAE | P95 | bias | MAE_y_ge60 | MAE_y_ge180 | MAE_event | MAE_nonevent |
|---|---|---|---|---|---|---|---|---|---|---|
| lgb_l1 | 787854 | 15.01 | 33.39 | 7.59 | 52.51 | -6.27 | 105.77 | 264.73 | 24.73 | 13.29 |
| ridge | 787854 | 15.90 | 32.27 | 9.51 | 47.19 | -0.89 | 95.35 | 252.10 | 25.26 | 14.24 |
| lgb_l2 | 787854 | 16.10 | 32.88 | 9.59 | 49.52 | -1.50 | 99.35 | 256.77 | 25.18 | 14.49 |
| hist_fl | 787854 | 16.33 | 32.73 | 9.26 | 51.04 | 0.02 | 90.82 | 245.45 | 26.46 | 14.54 |
| train_median | 787854 | 16.93 | 35.96 | 9.00 | 61.00 | -8.21 | 118.14 | 276.01 | 27.32 | 15.10 |
| zero | 787854 | 16.97 | 35.77 | 9.00 | 61.00 | -7.47 | 117.33 | 275.13 | 27.21 | 15.16 |

### D3

| model | n | MAE | RMSE | MedAE | P95 | bias | MAE_y_ge60 | MAE_y_ge180 | MAE_event | MAE_nonevent |
|---|---|---|---|---|---|---|---|---|---|---|
| hybrid | 778959 | 7.07 | 17.46 | 4.00 | 20.15 | -2.69 | 34.08 | 92.87 | 9.89 | 6.58 |
| lgb_l1 | 778959 | 7.15 | 17.76 | 4.01 | 20.52 | -2.71 | 35.27 | 101.42 | 10.20 | 6.62 |
| lgb_l2 | 778959 | 7.62 | 17.32 | 4.55 | 21.71 | -0.44 | 33.69 | 96.42 | 10.92 | 7.04 |
| phys_fit | 778959 | 9.78 | 20.05 | 6.00 | 28.00 | -3.04 | 42.93 | 105.75 | 13.28 | 9.16 |
| phys_prior | 778959 | 10.65 | 20.05 | 8.00 | 26.00 | 0.39 | 42.15 | 104.82 | 13.75 | 10.10 |
| ridge | 778959 | 11.73 | 22.36 | 7.24 | 34.76 | -1.16 | 53.65 | 148.93 | 16.86 | 10.83 |
| persist | 778959 | 13.11 | 26.32 | 8.00 | 41.00 | 5.65 | 37.39 | 90.93 | 16.94 | 12.44 |
| hist_fl | 778959 | 15.85 | 30.75 | 9.21 | 49.32 | 0.41 | 87.60 | 242.64 | 25.36 | 14.19 |
| train_median | 778959 | 16.42 | 34.03 | 9.00 | 59.00 | -7.75 | 115.41 | 273.67 | 26.12 | 14.72 |
| zero | 778959 | 16.47 | 33.84 | 9.00 | 58.00 | -7.01 | 114.60 | 272.78 | 26.01 | 14.79 |

### D3c

| model | n | MAE | RMSE | MedAE | P95 | bias | MAE_y_ge60 | MAE_y_ge180 | MAE_event | MAE_nonevent |
|---|---|---|---|---|---|---|---|---|---|---|
| hybrid | 778959 | 7.23 | 17.84 | 4.06 | 20.88 | -2.81 | 35.45 | 96.31 | 10.27 | 6.69 |
| lgb_l1 | 778959 | 7.31 | 18.12 | 4.09 | 21.12 | -2.82 | 36.66 | 104.85 | 10.57 | 6.74 |
| lgb_l2 | 778959 | 7.79 | 17.74 | 4.69 | 21.77 | -0.59 | 35.03 | 100.26 | 10.87 | 7.25 |
| phys_fit | 778959 | 9.78 | 20.05 | 6.00 | 28.00 | -3.04 | 42.93 | 105.75 | 13.28 | 9.16 |
| phys_prior | 778959 | 10.65 | 20.05 | 8.00 | 26.00 | 0.39 | 42.15 | 104.82 | 13.75 | 10.10 |
| ridge | 778959 | 11.73 | 22.66 | 7.14 | 35.06 | -1.32 | 55.51 | 153.91 | 17.11 | 10.78 |
| persist | 778959 | 13.11 | 26.32 | 8.00 | 41.00 | 5.65 | 37.39 | 90.93 | 16.94 | 12.44 |
| hist_fl | 778959 | 15.85 | 30.75 | 9.21 | 49.32 | 0.41 | 87.60 | 242.64 | 25.36 | 14.19 |
| train_median | 778959 | 16.42 | 34.03 | 9.00 | 59.00 | -7.75 | 115.41 | 273.67 | 26.12 | 14.72 |
| zero | 778959 | 16.47 | 33.84 | 9.00 | 58.00 | -7.01 | 114.60 | 272.78 | 26.01 | 14.79 |

### D2

| model | n | MAE | RMSE | MedAE | P95 | bias | MAE_y_ge60 | MAE_y_ge180 | MAE_event | MAE_nonevent |
|---|---|---|---|---|---|---|---|---|---|---|
| ridge | 787854 | 7.40 | 10.26 | 5.71 | 19.59 | 0.10 | 11.55 | 12.16 | 7.60 | 7.36 |
| lgb_l1 | 787854 | 7.41 | 12.11 | 5.50 | 19.91 | -0.99 | 13.03 | 21.68 | 8.19 | 7.27 |
| dep_plus_hblk | 787854 | 7.42 | 10.35 | 5.69 | 19.81 | -0.03 | 11.61 | 11.89 | 7.59 | 7.39 |
| lgb_l2 | 787854 | 7.56 | 11.60 | 5.69 | 20.04 | -0.08 | 12.97 | 21.47 | 8.28 | 7.43 |
| dep_persist | 787854 | 8.71 | 11.77 | 7.00 | 23.00 | 1.93 | 12.31 | 12.58 | 8.86 | 8.68 |
| zero | 787854 | 20.38 | 37.69 | 13.00 | 63.00 | -5.55 | 116.42 | 274.05 | 30.01 | 18.67 |
| train_median | 787854 | 20.43 | 37.82 | 13.00 | 63.00 | -5.79 | 116.91 | 274.69 | 30.13 | 18.72 |

## C2. Per-fold MAE (stability)

**D1**

| model | F1 | F2 | F3 | F4 |
|---|---|---|---|---|
| lgb_l1 | 13.32 | 10.97 | 20.90 | 14.59 |
| ridge | 14.12 | 12.10 | 21.37 | 15.77 |
| lgb_l2 | 14.28 | 12.31 | 21.40 | 16.18 |
| hist_fl | 14.36 | 11.38 | 22.70 | 16.59 |
| train_median | 14.83 | 12.17 | 23.44 | 17.00 |
| zero | 14.83 | 12.46 | 23.32 | 17.01 |

**D3**

| model | F1 | F2 | F3 | F4 |
|---|---|---|---|---|
| hybrid | 6.60 | 6.01 | 8.83 | 6.77 |
| lgb_l1 | 6.64 | 6.02 | 9.06 | 6.82 |
| lgb_l2 | 6.96 | 6.28 | 9.68 | 7.47 |
| phys_fit | 8.96 | 8.35 | 12.08 | 9.64 |
| phys_prior | 10.04 | 9.76 | 12.38 | 10.35 |
| ridge | 10.73 | 9.68 | 14.64 | 11.75 |
| persist | 12.74 | 11.52 | 15.19 | 12.89 |
| hist_fl | 13.92 | 11.09 | 21.91 | 16.23 |
| train_median | 14.37 | 11.88 | 22.57 | 16.62 |
| zero | 14.37 | 12.17 | 22.46 | 16.63 |

**D3c**

| model | F1 | F2 | F3 | F4 |
|---|---|---|---|---|
| hybrid | 6.68 | 6.11 | 9.10 | 6.94 |
| lgb_l1 | 6.74 | 6.13 | 9.32 | 6.97 |
| lgb_l2 | 7.09 | 6.82 | 9.68 | 7.50 |
| phys_fit | 8.96 | 8.35 | 12.08 | 9.64 |
| phys_prior | 10.04 | 9.76 | 12.38 | 10.35 |
| ridge | 10.73 | 9.63 | 14.82 | 11.60 |
| persist | 12.74 | 11.52 | 15.19 | 12.89 |
| hist_fl | 13.92 | 11.09 | 21.91 | 16.23 |
| train_median | 14.37 | 11.88 | 22.57 | 16.62 |
| zero | 14.37 | 12.17 | 22.46 | 16.63 |

**D2**

| model | F1 | F2 | F3 | F4 |
|---|---|---|---|---|
| lgb_l1 | 7.60 | 7.04 | 7.83 | 7.13 |
| lgb_l2 | 7.68 | 7.29 | 7.96 | 7.27 |
| ridge | 7.72 | 6.84 | 7.52 | 7.48 |
| dep_plus_hblk | 7.76 | 6.89 | 7.52 | 7.49 |
| dep_persist | 8.82 | 8.55 | 8.64 | 8.81 |
| zero | 18.64 | 16.32 | 25.92 | 20.38 |
| train_median | 18.82 | 16.32 | 25.99 | 20.36 |

## C3. Best ML vs best baseline — block bootstrap of ΔMAE (negative = ML better)

| task | best_ml | best_baseline | blocks | delta | ci_lo | ci_hi |
|---|---|---|---|---|---|---|
| D1 | lgb_l1 | hist_fl | 365 date | -1.322 | -1.586 | -1.076 |
| D1 | lgb_l1 | hist_fl | 53 week | -1.322 | -1.975 | -0.736 |
| D2 | ridge | dep_plus_hblk | 365 date | -0.025 | -0.037 | -0.014 |
| D2 | ridge | dep_plus_hblk | 53 week | -0.025 | -0.049 | -0.003 |
| D3 | catboost_l1_400k | phys_fit | 90 date | -2.673 | -2.822 | -2.530 |
| D3 | catboost_l1_400k | phys_fit | 14 week | -2.673 | -3.001 | -2.352 |
| D3c | hybrid | phys_fit | 365 date | -2.551 | -2.619 | -2.491 |
| D3c | hybrid | phys_fit | 53 week | -2.551 | -2.723 | -2.414 |

## C4. MAE by incoming arrival delay bin (pooled)

**D3**

| inc_bin | persist | phys_fit | lgb_l1 | hybrid | n |
|---|---|---|---|---|---|
| (-[abs-cost].0, 0.0] | 9.51 | 8.13 | 6.22 | 6.23 | 443050.00 |
| (0.0, 15.0] | 10.11 | 9.42 | 6.68 | 6.67 | 164917.00 |
| (15.0, 30.0] | 14.81 | 11.41 | 7.56 | 7.54 | 74201.00 |
| (30.0, 60.0] | 21.79 | 13.78 | 9.16 | 9.07 | 56741.00 |
| (60.0, 120.0] | 36.47 | 17.65 | 12.08 | 11.81 | 28432.00 |
| (120.0, 240.0] | 68.46 | 24.61 | 18.29 | 17.50 | 9338.00 |
| (240.0, [abs-cost]] | 140.09 | 44.85 | 52.24 | 33.55 | 2280.00 |

**D3c**

| inc_bin | persist | phys_fit | lgb_l1 | hybrid | n |
|---|---|---|---|---|---|
| (-[abs-cost].0, 0.0] | 9.51 | 8.13 | 6.31 | 6.31 | 443050.00 |
| (0.0, 15.0] | 10.11 | 9.42 | 6.81 | 6.81 | 164917.00 |
| (15.0, 30.0] | 14.81 | 11.41 | 7.78 | 7.75 | 74201.00 |
| (30.0, 60.0] | 21.79 | 13.78 | 9.44 | 9.37 | 56741.00 |
| (60.0, 120.0] | 36.47 | 17.65 | 12.57 | 12.33 | 28432.00 |
| (120.0, 240.0] | 68.46 | 24.61 | 19.49 | 18.38 | 9338.00 |
| (240.0, [abs-cost]] | 140.09 | 44.85 | 53.70 | 35.56 | 2280.00 |

## C5. Probabilistic outputs

LightGBM quantile q10/q50/q90, nominal 80 % interval (pooled):

| task | cover_80 | width_mean | width_median | pinball_q10 | pinball_q50 | pinball_q90 | cover_80_event | cover_80_y_ge60 |
|---|---|---|---|---|---|---|---|---|
| D1 | 0.750 | 37.640 | 33.880 | 2.306 | 7.467 | 6.385 | 0.691 | 0.112 |
| D3 | 0.754 | 18.030 | 15.140 | 1.241 | 3.576 | 2.747 | 0.744 | 0.570 |

C15 P(dep delay > 15), isotonic-calibrated on validation days:

| task | model | subset | n | base | brier | pr_auc | ece |
|---|---|---|---|---|---|---|---|
| C15_H0 | p_lgb | all | 787854 | 0.2047 | 0.1375 | 0.4743 | 0.0088 |
| C15_H0 | p_lgb | event | 118266 | 0.3005 | 0.1841 | 0.5576 | 0.0824 |
| C15_H0 | p_lgb | nonevent | 669588 | 0.1878 | 0.1292 | 0.4578 | 0.0137 |
| C15_H0 | p_lgb_iso | all | 787854 | 0.2047 | 0.1378 | 0.4721 | 0.0140 |
| C15_H0 | p_lgb_iso | event | 118266 | 0.3005 | 0.1889 | 0.5482 | 0.0954 |
| C15_H0 | p_lgb_iso | nonevent | 669588 | 0.1878 | 0.1287 | 0.4578 | 0.0084 |
| C15_H0 | p_hist_fl | all | 787854 | 0.2047 | 0.1344 | 0.4996 | 0.0319 |
| C15_H0 | p_hist_fl | event | 118266 | 0.3005 | 0.1756 | 0.5780 | 0.0532 |
| C15_H0 | p_hist_fl | nonevent | 669588 | 0.1878 | 0.1272 | 0.4771 | 0.0317 |
| C15_H0 | p_base | all | 787854 | 0.2047 | 0.1642 | 0.2047 | 0.0176 |
| C15_H0 | p_base | event | 118266 | 0.3005 | 0.2192 | 0.3005 | 0.0846 |
| C15_H0 | p_base | nonevent | 669588 | 0.1878 | 0.1545 | 0.1878 | 0.0357 |
| C15_H1 | p_lgb | all | 778959 | 0.2017 | 0.0590 | 0.8787 | 0.0078 |
| C15_H1 | p_lgb | event | 116172 | 0.2960 | 0.0718 | 0.9172 | 0.0137 |
| C15_H1 | p_lgb | nonevent | 662787 | 0.1852 | 0.0567 | 0.8672 | 0.0068 |
| C15_H1 | p_lgb_iso | all | 778959 | 0.2017 | 0.0591 | 0.8766 | 0.0084 |
| C15_H1 | p_lgb_iso | event | 116172 | 0.2960 | 0.0721 | 0.9145 | 0.0155 |
| C15_H1 | p_lgb_iso | nonevent | 662787 | 0.1852 | 0.0568 | 0.8651 | 0.0072 |
| C15_H1 | p_hist_fl | all | 778959 | 0.2017 | 0.1328 | 0.4982 | 0.0315 |
| C15_H1 | p_hist_fl | event | 116172 | 0.2960 | 0.1735 | 0.5759 | 0.0508 |
| C15_H1 | p_hist_fl | nonevent | 662787 | 0.1852 | 0.1257 | 0.4760 | 0.0316 |
| C15_H1 | p_base | all | 778959 | 0.2017 | 0.1624 | 0.2017 | 0.0179 |
| C15_H1 | p_base | event | 116172 | 0.2960 | 0.2170 | 0.2960 | 0.0828 |
| C15_H1 | p_base | nonevent | 662787 | 0.1852 | 0.1528 | 0.1852 | 0.0355 |

## C6. D4 recursive multi-leg propagation (anchor = observed first arrival of tail-day; MAE by depth)

| depth | hist_fl | hybrid_core | lgb_core | oracle_one_step_lgb | persist | phys | zero |
|---|---|---|---|---|---|---|---|
| 1.00 | 14.24 | 6.75 | 6.84 | 6.84 | 11.01 | 9.44 | 14.25 |
| 2.00 | 15.02 | 10.71 | 10.72 | 7.51 | 14.39 | 13.38 | 14.92 |
| 3.00 | 16.41 | 13.02 | 13.03 | 6.59 | 16.38 | 16.30 | 16.68 |
| 4.00 | 16.97 | 14.29 | 14.29 | 7.31 | 17.66 | 17.98 | 17.59 |
| 5.00 | 17.57 | 15.32 | 15.31 | 6.64 | 18.63 | 19.42 | 18.39 |

## C7. Screening of other model families (fold F4, D3 features; subsample size in model name)

| model | n | MAE | RMSE | bias | MAE_y_ge60 | MAE_event |
|---|---|---|---|---|---|---|
| hybrid | 193723 | 6.77 | 15.59 | -2.45 | 29.02 | 6.30 |
| lgb_l1 | 193723 | 6.82 | 15.64 | -2.46 | 29.38 | 6.33 |
| catboost_l1_400k | 193723 | 6.96 | 15.78 | -2.52 | 29.64 | 6.46 |
| xgb_l1 | 193723 | 7.05 | 16.05 | -2.07 | 30.96 | 6.55 |
| lgb_l2 | 193723 | 7.47 | 15.46 | 0.09 | 27.68 | 6.88 |
| mlp_200k_numeric | 193723 | 7.55 | 15.63 | -0.68 | 29.03 | 6.94 |
| rf_200k | 193723 | 7.94 | 16.03 | 0.73 | 30.13 | 7.30 |
| extratrees_200k | 193723 | 8.84 | 17.29 | 0.86 | 33.68 | 8.04 |
| phys_fit | 193723 | 9.64 | 18.51 | -3.54 | 38.38 | 8.87 |
| phys_prior | 193723 | 10.35 | 18.40 | -0.25 | 37.62 | 10.11 |
| ridge | 193723 | 11.75 | 20.56 | -0.45 | 44.22 | 11.17 |
| persist | 193723 | 12.89 | 24.84 | 5.35 | 32.18 | 12.19 |
| hist_fl | 193723 | 16.23 | 27.66 | 3.36 | 69.21 | 14.19 |
| train_median | 193723 | 16.62 | 31.69 | -9.09 | 105.97 | 15.05 |
| zero | 193723 | 16.63 | 31.42 | -8.09 | 104.97 | 15.21 |

Screening fit times (s, 8 threads): `{"F4_D3": {"xgb_l1_s": 598.2, "catboost_s": 313.0, "et_s": 31.8, "rf_s": 43.2, "mlp_s": 23.4}}`

## C8. Training cost per fold-task (LightGBM L1 where applicable)

| unit | n_train | trees | train_s | predict_us_per_row |
|---|---|---|---|---|
| F1_C15_H0 | 732567 | 37 | 3.60 |  |
| F1_C15_H1 | 726196 | 368 | 17.00 |  |
| F1_D1 | 732567 | 1435 | 33.80 | 21.19 |
| F1_D2 | 732566 | 2588 | 59.40 | 65.42 |
| F1_D3 | 726196 | 1490 | 63.60 | 36.71 |
| F1_D3c | 726196 | 2089 | 51.50 | 35.04 |
| F2_C15_H0 | 933798 | 428 | 14.10 |  |
| F2_C15_H1 | 925623 | 465 | 24.20 |  |
| F2_D1 | 933798 | 1418 | 51.80 | 25.55 |
| F2_D2 | 933797 | 2983 | 82.30 | 73.47 |
| F2_D3 | 925623 | 1887 | 106.60 | 37.76 |
| F2_D3c | 925623 | 2410 | 91.90 | 49.24 |
| F3_C15_H0 | 1125622 | 499 | 18.00 |  |
| F3_C15_H1 | 1115455 | 382 | 18.30 |  |
| F3_D1 | 1125622 | 1523 | 57.40 | 25.78 |
| F3_D2 | 1125621 | 2975 | 96.10 | 50.59 |
| F3_D3 | 1115455 | 2649 | 108.10 | 53.61 |
| F3_D3c | 1115455 | 2976 | 120.10 | 44.11 |
| F4_C15_H0 | 1326477 | 937 | 30.30 |  |
| F4_C15_H1 | 1313785 | 508 | 33.30 |  |
| F4_D1 | 1326477 | 2967 | 125.50 | 56.76 |
| F4_D2 | 1326476 | 2992 | 95.50 | 47.20 |
| F4_D3 | 1313785 | 3000 | 164.20 | 54.12 |
| F4_D3c | 1313785 | 2999 | 113.00 | 43.15 |
