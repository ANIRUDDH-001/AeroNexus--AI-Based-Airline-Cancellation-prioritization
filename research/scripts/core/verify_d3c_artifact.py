"""Verify the F4 D3c hybrid artifact reproduces research predictions in the serving environment."""
import json, sys, time, lightgbm as lgb, numpy as np, pandas as pd
R = str(__import__("pathlib").Path(__import__("os").environ.get("AERONEXUS_CONFIDENTIAL_ROOT") or __import__("pathlib").Path.home() / "AeroNexus-Confidential"))
H0 = ["hour_ist","dow","month","is_int","wet_lease","sched_block_min","dep_sched_day","dep_sched_hour","arr_sched_hour","h_sh_mean","h_sh_p15","h_sh_n","h_rt_mean","h_rt_p15","h_fl_mean","h_fl_p15","h_fl_n","h_st_mean","h_st_p15"]
NUM = H0 + ["inc_arr_delay","inc_dep_delay","sched_turn","leg_seq"]; CAT = ["dep","arr","ac_type_assigned"]
D = pd.read_parquet(R + r"\data\features\delay_v1.parquet", columns=["record_id","date"]+NUM+CAT, filters=[("date", ">=", pd.Timestamp("2026-01-01"))])
P = pd.read_parquet(R + r"\runs\J-W2-ml\units\F4_D3c.parquet", columns=["record_id","hybrid","phys_fit","lgb_l1"])
D = D.merge(P, on="record_id")
for c in CAT: D[c] = D[c].astype("category")
b = lgb.Booster(model_file=R + r"\runs\J-W2-ml\units\F4_D3c_hybrid.txt"); l1 = lgb.Booster(model_file=R + r"\runs\J-W2-ml\units\F4_D3c_lgb_l1.txt")
ph = 1.0*np.maximum(0, D.inc_arr_delay - (D.sched_turn - 40)) - 5.0
t=time.perf_counter(); r = b.predict(D[NUM+CAT], num_threads=4); dt=time.perf_counter()-t
print(json.dumps({"lightgbm": lgb.__version__, "rows": len(D), "phys_maxabs": float(np.abs(ph-D.phys_fit).max()),
 "hybrid_maxabs": float(np.abs(ph+r-D.hybrid).max()), "lgb_l1_maxabs": float(np.abs(l1.predict(D[NUM+CAT],num_threads=4)-D.lgb_l1).max()),
 "us_per_row": dt/len(D)*1e6, "pandas_categorical_saved": [len(x) for x in (b.pandas_categorical or [])], "num_feature": b.num_feature()}))
