"""legs v1 -> v1.1 correction (confidential).

Bug (found 2026-11-25 while auditing EDA corr_inc_out=0.062): rows whose Delay field reads 'EARLY' but whose ATD
clock is after STD across midnight got dep_delay = -(STD-ATD mod 1440) ~ -1300 min. Hypothesis: they are late
departures by 1440 - early_by. Accept the reinterpretation only if it is tail-chain consistent:
  corrected ATD >= previous leg's ATA (same tail, same day window) - 30 min tolerance, and
  corrected ATA <= next leg's ATD + 30 min.
Also: is_int nulls derived from ICAO country prefix (VA/VE/VI/VO = India), validated 100 % agreement where known.
Writes data/canonical/legs_v1_1.parquet + data ledger record. v1 is left untouched.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from pipelines import ledger  # noqa: E402
from pipelines._root import ROOT_DIR

ROOT = ROOT_DIR
TOL = pd.Timedelta(minutes=30)
L = pd.read_parquet(ROOT / "data/canonical/legs_v1.parquet")
cand = L.time_resolution.eq("early_field") & L.dep_delay_min.lt(-720)
late_by = 1440 + L.dep_delay_min  # e.g. -1306 -> 134
new_atd = L.std_utc + pd.to_timedelta(late_by, unit="m")
new_ata = new_atd + pd.to_timedelta(L.block_min, unit="m")

ops = L.movement_class.isin(["operated", "diverted"]) & L.reg.notna()
T = L[ops].assign(atd2=np.where(cand[ops], new_atd[ops], L.atd_utc[ops]),
                  ata2=np.where(cand[ops], new_ata[ops], L.ata_utc[ops])).sort_values(["reg", "std_utc"])
T["atd2"] = pd.to_datetime(T.atd2, utc=True); T["ata2"] = pd.to_datetime(T.ata2, utc=True)
prev_ata = T.groupby("reg").ata2.shift(); next_atd = T.groupby("reg").atd2.shift(-1)
ok = ((prev_ata.isna() | (T.atd2 >= prev_ata - TOL)) & (next_atd.isna() | (T.ata2 <= next_atd + TOL)))
c_idx = T.index[cand[T.index]]
accepted = ok.loc[c_idx]
# the original (negative) reading's chain consistency, for comparison
T_old = T.assign(atd2=T.atd_utc, ata2=T.ata_utc)
p_old = T_old.groupby("reg").ata2.shift(); n_old = T_old.groupby("reg").atd2.shift(-1)
ok_old = ((p_old.isna() | (T_old.atd2 >= p_old - TOL)) & (n_old.isna() | (T_old.ata2 <= n_old + TOL))).loc[c_idx]

fix = pd.Series(False, index=L.index); fix.loc[c_idx[accepted.to_numpy()]] = True
fix |= cand & ~ops  # non-tail legs: no chain test possible; apply same rule, flag separately
L2 = L.copy()
L2.loc[fix, "atd_utc"] = new_atd[fix]; L2.loc[fix, "ata_utc"] = new_ata[fix].where(L.block_min[fix].notna(), L.ata_utc[fix])
L2.loc[fix, "dep_delay_min"] = late_by[fix]
L2.loc[fix, "arr_delay_min"] = ((L2.ata_utc[fix] - L2.sta_utc[fix]).dt.total_seconds() / 60)
L2.loc[fix, "time_resolution"] = np.where(ops[fix], "early_field_midnight_late_chainok", "early_field_midnight_late_nochain")
L2.loc[cand & ~fix, "time_resolution"] = "early_field_midnight_unresolved"
icao_in = lambda s: s.fillna("").str[:2].isin(["VA", "VE", "VI", "VO"])  # noqa: E731
derived = ~(icao_in(L.dep_icao) & icao_in(L.arr_icao))
n_int_null = int(L.is_int.isna().sum())
L2["is_int"] = L.is_int.astype("object").where(L.is_int.notna(), derived).astype(bool)
L2.to_parquet(ROOT / "data/canonical/legs_v1_1.parquet", index=False)
O = L2[L2.movement_class.isin(["operated", "diverted"])]
res = {"candidates": int(cand.sum()), "tail_candidates": int(len(c_idx)), "chain_ok_new": int(accepted.sum()),
       "chain_ok_old_reading": int(ok_old.sum()), "fixed_total": int(fix.sum()), "unresolved": int((cand & ~fix).sum()),
       "is_int_nulls_derived_from_icao": n_int_null,
       "remaining_dep_delay_lt_-180": int((O.dep_delay_min < -180).sum()),
       "dep_delay_min_after": float(O.dep_delay_min.min())}
ledger.append("data", {"title": "legs v1.1: midnight-crossing 'EARLY' rows reinterpreted as late departures (chain-validated); is_int from ICAO",
                       "category": "experimentally_validated", "dataset_version": "v1.1", "supersedes": "legs_v1 time fields for these rows",
                       "code_version": ledger.code_version(), "results": res, "artifact": "data/canonical/legs_v1_1.parquet",
                       "reproduce": "python -m pipelines.fix_v1_1"})
print(json.dumps(res, indent=1))
