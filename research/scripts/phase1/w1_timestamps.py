"""W1 timestamp confidence categories + >12 h delay test (Phase II, E-P2-W1-01).

For every operated/diverted final leg with a tail, test tail-chain consistency of the CURRENT reading
(ATD >= previous leg ATA - 30 min and ATA <= next leg ATD + 30 min, same tail, chronological by STD).
Categories (written to data/features/ts_confidence_v1.parquet keyed by record_id):
  verified                 raw reading (delay/early field) chain-consistent
  corrected_high           a correction (v1.1 midnight fix / mod-1440 early) that is chain-consistent
  alt_plus1440_high        dep delay < -60 whose +1440 reading is chain-consistent and the raw reading is not
                           (=> a >12 h delay misread as early; NOT applied to canonical data, flagged)
  unresolved               chain-inconsistent under every tested reading, or unresolved/none resolution
  no_chain_test            no neighbour on the tail chain within 36 h (first/last leg of a tail)
Pre-registered: tolerance 30 min (same as v1.1 fix). Outputs counts and delay-stat sensitivity
(MAE-relevant statistics with/without unresolved legs).
"""
from __future__ import annotations
import sys, pathlib, json
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger, runtime  # noqa: E402

ROOT = runtime.ROOT; OUT = ROOT / "data/features/ts_confidence_v1.parquet"
TOL = pd.Timedelta(minutes=30); NB = pd.Timedelta(hours=36)

with runtime.Job("J-W1-ts", "E-P2-W1-01", 5, "stages", ["data/features/ts_confidence_v1.parquet"], 300) as job:
    L = pd.read_parquet(ROOT / "data/canonical/legs_v1_1.parquet", columns=[
        "record_id", "reg", "std_utc", "sta_utc", "atd_utc", "ata_utc", "dep_delay_min", "arr_delay_min",
        "block_min", "time_resolution", "movement_class", "is_final_movement"])
    O = L[L.movement_class.isin(["operated", "diverted"]) & L.reg.notna() & L.is_final_movement].sort_values(["reg", "std_utc"]).reset_index(drop=True)
    job.tick(stage="loaded")
    g = O.groupby("reg")
    p_ata, p_std = g.ata_utc.shift(), g.std_utc.shift()
    n_atd, n_std = g.atd_utc.shift(-1), g.std_utc.shift(-1)
    has_p = p_std.notna() & ((O.std_utc - p_std) < NB); has_n = n_std.notna() & ((n_std - O.std_utc) < NB)

    def chain_ok(atd, ata):
        okp = ~has_p | p_ata.isna() | (atd >= p_ata - TOL)
        okn = ~has_n | n_atd.isna() | ata.isna() | (ata <= n_atd + TOL)
        return okp & okn
    ok_raw = chain_ok(O.atd_utc, O.ata_utc)
    alt_atd = O.atd_utc + pd.Timedelta(minutes=1440); alt_ata = O.ata_utc + pd.Timedelta(minutes=1440)
    early = O.dep_delay_min < -60
    ok_alt = chain_ok(alt_atd, alt_ata)
    job.tick(stage="chain tests")
    corrected = O.time_resolution.isin(["early_field_midnight_late_chainok", "delay_field_mod1440_early"])
    unres_res = O.time_resolution.isin(["early_field_midnight_unresolved", "none"])
    cat = np.select(
        [unres_res, early & ~ok_raw & ok_alt, ~(has_p | has_n), ok_raw & corrected, ok_raw],
        ["unresolved", "alt_plus1440_high", "no_chain_test", "corrected_high", "verified"], "unresolved")
    O["ts_conf"] = cat
    job.tick(stage="categorised")
    runtime.atomic_parquet(O[["record_id", "ts_conf"]].assign(alt_dep_delay=np.where(cat == "alt_plus1440_high", O.dep_delay_min + 1440, np.nan)), OUT)
    vc = O.ts_conf.value_counts().to_dict()
    # sensitivity of headline delay statistics to excluding unresolved / applying the +1440 reading
    d = O.dep_delay_min
    alt = d.where(O.ts_conf != "alt_plus1440_high", d + 1440)
    def stats(x):
        x = x.dropna(); return {"n": int(len(x)), "mean": round(float(x.mean()), 3), "otp15": round(float((x <= 15).mean()), 5),
                                "p99": round(float(x.quantile(.99)), 1), "share_ge180": round(float((x >= 180).mean()), 5)}
    sens = {"as_is": stats(d), "exclude_unresolved": stats(d[O.ts_conf != "unresolved"]),
            "apply_plus1440": stats(alt), "verified_only": stats(d[O.ts_conf == "verified"])}
    early_tab = {"dep_delay_lt_-60": int(early.sum()), "of_which_alt_plus1440_chain_ok": int((early & ~ok_raw & ok_alt).sum()),
                 "of_which_raw_chain_ok": int((early & ok_raw).sum())}
    corr_ok = {"corrected_rows": int(corrected.sum()), "corrected_chain_ok": int((corrected & ok_raw).sum())}
    job.tick(stage="stats")
    res = {"categories": vc, "early_gt60": early_tab, "corrections": corr_ok, "sensitivity_dep_delay": sens,
           "chain_ok_rate_all": round(float(ok_raw.mean()), 5)}
    ledger.append("experiments", {"title": "W1 timestamp confidence categories and >12h delay test", "status": "completed",
        "category": "experimentally_validated", "dataset_version": "v1.1", "code_version": ledger.code_version(),
        "executed_at": runtime._now(), "preregistered": True, "question": "How reliable is each resolved timestamp; are >12h delays misread as early?",
        "params": {"TOL_min": 30, "neighbour_window_h": 36}, "results": res, "artifact": "data/features/ts_confidence_v1.parquet",
        "reproduce": "python research/w1_timestamps.py"})
    job.tick(stage="done")
    print(json.dumps(res, indent=1))
