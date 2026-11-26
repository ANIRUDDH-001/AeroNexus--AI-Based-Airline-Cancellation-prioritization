# Decision-time feature catalogue v1 (W1, E-P2-W1-03)

Source table: `data/features/delay_v1.parquet` (1,564,138 legs, built by `research/delay_data.py`) plus
`data/features/ts_confidence_v1.parquet` (`research/w1_timestamps.py`). All times are UTC in storage. Engine and IST
features are derived. **Horizon** = earliest decision point at which the value is legitimately known.

| Horizon | Meaning | Decision use |
|---|---|---|
| H0 | schedule time (day-ahead / before the tail's day starts) | D1 delay forecast, cancellation risk (A) |
| H1 | incoming leg has arrived: t1 = previous leg's ATA | D3/D3c one-step delay forecast, recovery trigger |
| H2 | after this leg's departure (airborne) | D2 arrival forecast |
| POST | only after the day / leg is complete | labels and evaluation only, **never a feature** |

## Features

| Feature | Horizon | Definition | Notes / leakage control |
|---|---|---|---|
| hour_ist, dow, month | H0 | scheduled departure hour (IST), weekday, month | calendar |
| is_int, wet_lease | H0 | international flag; owner != 6E | static |
| sched_block_min | H0 | STA - STD | schedule |
| dep_sched_day, dep_sched_hour, arr_sched_hour | H0 | scheduled departures at the origin that day / hour, arrivals at the destination that hour | schedule counts (as planned) |
| h_sh/h_rt/h_fl/h_st_{mean,p15,n} | H0 | trailing 28-day dep-delay mean, 15th percentile and count by station-hour / route / flight number / station | windows end the day BEFORE (day-shifted); no same-day information |
| h_blk_mean, h_arr_mean | H0 | trailing 28-day mean block deviation / arrival delay by route | day-shifted |
| dep, arr, ac_type_assigned (categorical) | H0 | stations, assigned type | ac_type_assigned can change on the day (swap); **ac_type_planned is banned (label proxy for cancellations, F-013)** |
| inc_arr_delay, inc_dep_delay | H1 | previous leg's (same tail) arrival / departure delay | requires has_prev; ts_bad chains excluded |
| sched_turn | H1 (as-operated tail) | STD - previous leg's STA (same tail) | uses the AS-OPERATED tail, known only once the incoming aircraft is assigned/arrives; H0 only with the planned rotation (not in data, J#1) |
| avail_slack | H1 | STD - previous leg's ATA | = sched_turn - inc_arr_delay |
| leg_seq, prev_origin | H1 (as-operated tail) | position of the leg in the tail's day; previous leg's origin | from the AS-OPERATED rotation; H0 only with planned rotation |
| stn_delay_2h_t1, stn_n_2h_t1 | H1 | mean dep delay / count of legs that DEPARTED from the origin in the 2 h before t1 | only legs with ATD < t1 (realised); ts_bad legs excluded |
| net_delay_2h_t1 | H1 | network-wide mean dep delay of legs departed in the 2 h before t1 | same |
| stn_delay_2h_std120, stn_n_2h_std120 | H1 at STD-120 | station delay window ending 120 min before STD | for D4 recursion |
| dep_delay_min | H2 (feature for D2) / POST (label for D1/D3) | ATD - STD | label for departure tasks |
| arr_delay_min, blk_dev | POST | ATA - STA; actual block - scheduled block | labels / evaluation only |
| pax_booked, seats | UNKNOWN timing | booked passengers, configured seats | booking snapshot time not documented; seats=0 on 19,561 cancelled legs -> **not used as ML features** |
| ts_conf | QA | chain-consistency class of the leg's timestamps | filtering only, never a feature |

## Survivorship and availability notes (W1_pax, E-P2-W1-02)
* pax_booked is 100 % missing in 2024-04 and 41.8 % in 2024-05; ~0 % afterwards. Passenger analyses start 2024-06.
* seats = 0 on 1.47 % of legs, **mostly cancelled legs (19,561 of 23,224)**: cancelled-leg capacity must come from the type, not the leg.
* Mean booked load factor of cancelled legs (0.732) is below that of operated legs (0.857). Either IndiGo cuts low-load flights or bookings were moved off flights before they were cancelled. The snapshot timing is unknown, so this cannot be resolved.
* pax_checked exceeds pax_booked on 14.2 % of legs and is present on 97 % of cancelled legs: semantics UNVERIFIED, not used.
* Cancelled legs have no tail (reg) and no actual times: every tail-chain feature and the W6 replay use OPERATED chains (survivorship). Delay models predict delay *conditional on operating*.
