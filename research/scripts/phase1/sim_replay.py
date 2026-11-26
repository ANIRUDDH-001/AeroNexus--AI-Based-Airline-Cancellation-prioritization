"""W6 historical network replay: fidelity of tail-chain delay propagation mechanics (E-P2-W6-01).

Replay unit: a tail-day chain of OPERATED legs (observed actions: cancellations/swaps already applied, i.e.
observed-action replay). Anchor = first leg of the chain; its observed departure delay is the initial state.
Propagation rule (physical buffer model): dep_k = a*max(0, arr_{k-1} - (sched_turn_k - m)) + c [+ primary_k];
arr_k = dep_k + block deviation. Parameters (m,a,c) fit on FY24-25 legs only; evaluation on FY25-26 days.
Modes
  M1  initial-state only (decision-time-like): no knowledge of later primary delays; block dev = route history.
  M2  retrospective reconstruction: + observed NON-reactionary coded delay minutes as exogenous shocks
      (reactionary = codes starting 'R', hypothesis A-002 extended; sensitivity: only RA/RB), block dev = history.
  M2o M2 with OBSERVED block deviation (oracle airborne time) -> isolates ground-propagation mechanics.
  Rule test: modelled reactionary minutes max(0, inc - (turn - m)) vs coded reactionary minutes (R*) per leg.
Metrics per leg (MAE/bias by chain depth), per day (network mean dep delay, OTP15) for normal / moderate /
severe days (severity by day cancellation rate tertiles of event days; event days from events v2).
Turn-parameter sensitivity: m in {25, 35, 45} with a=1, c=0.
"""
from __future__ import annotations
import sys, pathlib, json
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger, runtime  # noqa: E402

ROOT = runtime.ROOT; OUT = ROOT / "experiments/W6_sim_replay"; OUT.mkdir(parents=True, exist_ok=True)


def main():
    with runtime.Job("J-W6-replay", "E-P2-W6-01", 8, "stages", ["experiments/W6_sim_replay/summary.json"], 900, 4000) as job:
        D = pd.read_parquet(ROOT / "data/features/delay_v1.parquet", columns=[
            "record_id", "date", "reg", "leg_seq", "has_prev", "prev_record_id", "ts_bad", "sched_turn", "inc_arr_delay",
            "dep_delay_min", "arr_delay_min", "sched_block_min", "blk_dev", "h_blk_mean", "dep"])
        C = pd.read_parquet(ROOT / "data/canonical/delays_v1.parquet", columns=["record_id", "code", "minutes"])
        C["react"] = C.code.str.startswith("R"); C["react_ab"] = C.code.isin(["RA", "RB"])
        C["m_r"] = C.minutes.where(C.react, 0.0); C["m_ab"] = C.minutes.where(C.react_ab, 0.0)
        agg = C.groupby("record_id")[["minutes", "m_r", "m_ab"]].sum().rename(columns={"minutes": "coded_total", "m_r": "coded_react", "m_ab": "coded_react_ab"})
        D = D.merge(agg, left_on="record_id", right_index=True, how="left")
        for c in ("coded_total", "coded_react", "coded_react_ab"):
            D[c] = D[c].fillna(0.0)
        D["primary"] = (D.coded_total - D.coded_react).clip(lower=0); D["primary_ab"] = (D.coded_total - D.coded_react_ab).clip(lower=0)
        job.tick(stage="loaded+codes")
        bad = D.prev_record_id.isin(set(D.record_id[D.ts_bad]))
        D = D[~D.ts_bad].sort_values(["reg", "date", "leg_seq"]).reset_index(drop=True)
        contiguous = D.groupby(["reg", "date"]).cumcount().eq(D.leg_seq)  # a removed (bad-timestamp) leg breaks the chain
        link = contiguous & (D.leg_seq.eq(0) | (D.has_prev & D.sched_turn.ge(0) & D.inc_arr_delay.notna()))
        D["chain_ok"] = link.astype(int).groupby([D.reg, D.date]).cumprod().astype(bool)
        D = D[D.chain_ok].copy()
        # fit physical params on FY24-25 one-step
        tr = D[(D.date < "2025-04-01") & D.leg_seq.gt(0)].sample(400_000, random_state=1)
        best = None
        for m in range(0, 65, 5):
            for a in (0.6, 0.7, 0.8, 0.9, 1.0):
                p0 = a * np.maximum(0, tr.inc_arr_delay - (tr.sched_turn - m)); c = float(np.median(tr.dep_delay_min - p0))
                mae = float(np.mean(np.abs(tr.dep_delay_min - p0 - c)))
                if best is None or mae < best[0]:
                    best = (mae, m, a, c)
        PH = dict(m=best[1], a=best[2], c=best[3], train_one_step_mae=round(best[0], 3))
        job.tick(stage="fit phys")
        T = D[D.date >= "2025-04-01"].copy()
        T["hblk"] = T.h_blk_mean.fillna(0.0)
        variants = {"M1": dict(prim=None, blk="hist", **PH), "M2": dict(prim="primary", blk="hist", **PH),
                    "M2_ab": dict(prim="primary_ab", blk="hist", **PH), "M2o": dict(prim="primary", blk="obs", **PH),
                    "M2o_m25": dict(prim="primary", blk="obs", m=25, a=1.0, c=0.0), "M2o_m35": dict(prim="primary", blk="obs", m=35, a=1.0, c=0.0),
                    "M2o_m45": dict(prim="primary", blk="obs", m=45, a=1.0, c=0.0)}
        maxk = int(T.leg_seq.max())
        T = T.set_index(["reg", "date", "leg_seq"]).sort_index()
        for name, v in variants.items():
            dep = pd.Series(np.nan, index=T.index); arr = pd.Series(np.nan, index=T.index)
            k0 = T.index.get_level_values(2) == 0
            dep[k0] = T.dep_delay_min[k0]
            bd = T.blk_dev if v["blk"] == "obs" else T.hblk
            arr[k0] = dep[k0] + bd[k0].fillna(0)
            for k in range(1, maxk + 1):
                mk = T.index.get_level_values(2) == k
                if not mk.any():
                    break
                prev_idx = pd.MultiIndex.from_arrays([T.index.get_level_values(0)[mk], T.index.get_level_values(1)[mk], np.full(mk.sum(), k - 1)])
                inc = arr.reindex(prev_idx).to_numpy()
                d = v["a"] * np.maximum(0, inc - (T.sched_turn[mk].to_numpy() - v["m"])) + v["c"]
                if v["prim"]:
                    d = d + T[v["prim"]][mk].to_numpy()
                dep[mk] = d; arr[mk] = d + bd[mk].fillna(0).to_numpy()
            T[f"sim_{name}"] = dep.to_numpy()
            job.beat(stage=f"replay {name}")
        job.tick(stage="replayed")
        T = T.reset_index()
        ev = pd.read_csv(ROOT / "reports/eda/event_days_v2.csv", parse_dates=["date"])
        cr = ev.set_index("date").cancel_rate; evd = set(ev.date[ev.event_day])
        T["day_class"] = np.where(T.date.isin(evd), np.where(T.date.map(cr) >= cr[ev.event_day.to_numpy()].median(), "severe_event", "moderate_event"),
                                  np.where(T.date.map(cr) > cr[~ev.event_day.to_numpy()].quantile(.75), "elevated_nonevent", "normal"))
        sims = [c for c in T.columns if c.startswith("sim_")]
        rows = []
        for cls, g in list(T[T.leg_seq > 0].groupby("day_class")) + [("ALL", T[T.leg_seq > 0])]:
            for s in sims:
                e = g[s] - g.dep_delay_min
                rows.append(dict(day_class=cls, sim=s, n=len(g), MAE=round(float(e.abs().mean()), 3), bias=round(float(e.mean()), 3),
                                 MAE_y_ge60=round(float(e[g.dep_delay_min >= 60].abs().mean()), 3)))
        LEG = pd.DataFrame(rows)
        depth = T[T.leg_seq > 0].assign(depth=T.leg_seq.clip(upper=6)).groupby("depth").apply(
            lambda g: pd.Series({s: float((g[s] - g.dep_delay_min).abs().mean()) for s in sims} | {"n": len(g)}))
        # network-level daily fidelity
        dd = T.groupby("date").agg(obs_mean=("dep_delay_min", "mean"), obs_otp=("dep_delay_min", lambda s: (s <= 15).mean()),
                                   day_class=("day_class", "first"), **{f"{s}_mean": (s, "mean") for s in sims},
                                   **{f"{s}_otp": (s, lambda x: (x <= 15).mean()) for s in sims})
        net = []
        for cls, g in list(dd.groupby("day_class")) + [("ALL", dd)]:
            for s in sims:
                net.append(dict(day_class=cls, sim=s, days=len(g), daily_mean_delay_MAE=round(float((g[f"{s}_mean"] - g.obs_mean).abs().mean()), 3),
                                daily_mean_delay_corr=round(float(np.corrcoef(g[f"{s}_mean"], g.obs_mean)[0, 1]), 4) if len(g) > 2 else None,
                                daily_otp15_MAE_pp=round(float((g[f"{s}_otp"] - g.obs_otp).abs().mean() * 100), 3)))
        NET = pd.DataFrame(net)
        job.tick(stage="metrics")
        # direct rule test vs coded reactionary minutes
        g = T[T.leg_seq > 0].copy()
        g["model_react"] = np.maximum(0, g.inc_arr_delay - (g.sched_turn - PH["m"]))
        rule = {"legs": len(g), "corr_model_vs_coded_R": round(float(np.corrcoef(g.model_react, g.coded_react)[0, 1]), 4),
                "MAE_model_vs_coded_R": round(float((g.model_react - g.coded_react).abs().mean()), 3),
                "share_coded_R_when_model_zero": round(float((g.coded_react[g.model_react == 0] > 0).mean()), 4),
                "share_model_pos_when_coded_R_zero": round(float((g.model_react[g.coded_react == 0] > 0).mean()), 4),
                "mean_coded_R_when_model_pos": round(float(g.coded_react[g.model_react > 0].mean()), 2),
                "mean_model_when_model_pos": round(float(g.model_react[g.model_react > 0].mean()), 2)}
        LEG.to_csv(OUT / "leg_fidelity.csv", index=False); depth.to_csv(OUT / "depth_fidelity.csv"); NET.to_csv(OUT / "network_fidelity.csv", index=False)
        summ = {"phys_params_fit_FY24_25": PH, "eval_days": int(T.date.nunique()), "eval_legs_depth_ge1": int((T.leg_seq > 0).sum()),
                "chain_ok_share": None, "rule_test": rule,
                "leg_ALL": LEG[LEG.day_class.eq("ALL")].set_index("sim")[["MAE", "bias", "MAE_y_ge60"]].to_dict("index"),
                "network_ALL": NET[NET.day_class.eq("ALL")].set_index("sim").drop(columns="day_class").to_dict("index")}
        runtime.atomic_write(OUT / "summary.json", json.dumps(summ, indent=1, default=str))
        ledger.append("experiments", {"title": "W6 historical replay fidelity of tail-chain delay propagation (M1/M2/M2o, rule test)", "status": "completed",
            "category": "experimentally_validated", "executed_at": runtime._now(), "preregistered": True, "code_version": ledger.code_version(),
            "results": summ, "results_path": "experiments/W6_sim_replay", "reproduce": "python research/sim_replay.py",
            "caveats": "observed-action replay over OPERATED chains only (cancelled legs absent, swaps already applied); reactionary = R* codes is a hypothesis; M2/M2o use future observed information (retrospective, not decision-time)"})
        job.tick(stage="done")
        print(json.dumps(summ, indent=1, default=str)); print(LEG.to_string(index=False)); print(depth.round(2).to_string()); print(NET.to_string(index=False))


if __name__ == "__main__":
    main()
