"""W1 passenger / capacity data quality and survivorship (E-P2-W1-02).
Missingness of seats / pax_booked / pax_checked / load_factor by month, movement class, service type and
owner; plausibility (booked > seats, checked > booked); whether missingness depends on the outcome (cancelled
legs) -> survivorship bias for any pax-weighted cost or ML feature.
"""
from __future__ import annotations
import sys, pathlib, json
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger, runtime  # noqa: E402

ROOT = runtime.ROOT; OUT = ROOT / "experiments/W1_pax"; OUT.mkdir(parents=True, exist_ok=True)


def main():
    with runtime.Job("J-W1-pax", "E-P2-W1-02", 3, "stages", ["experiments/W1_pax/summary.json"], 600, 2000) as job:
        L = pd.read_parquet(ROOT / "data/canonical/legs_v1_1.parquet", columns=["date", "svc_type", "movement_class", "is_final_movement", "ac_owner",
                            "seats", "pax_booked", "pax_checked", "load_factor", "pax_status", "is_int"])
        L["date"] = pd.to_datetime(L.date); L = L[L.is_final_movement | L.movement_class.eq("cancelled")]
        L["month"] = L.date.dt.to_period("M").astype(str); L["owner"] = np.where(L.ac_owner.eq("6E"), "6E", "wet/other")
        cols = ["seats", "pax_booked", "pax_checked", "load_factor"]
        miss = lambda g: pd.Series({c: round(float(g[c].isna().mean() | 0), 4) if False else round(float(g[c].isna().mean()), 4) for c in cols} | {"n": len(g)})  # noqa: E731
        by_month = L.groupby("month").apply(miss); by_class = L.groupby("movement_class").apply(miss)
        by_svc = L.groupby("svc_type").apply(miss); by_owner = L.groupby("owner").apply(miss)
        job.tick(stage="missingness")
        Z = L[L.pax_booked.notna() & L.seats.notna()]
        plaus = {"booked_gt_seats": round(float((Z.pax_booked > Z.seats).mean()), 5), "seats_zero_share": round(float((L.seats == 0).mean()), 5), "seats_zero_by_class": L[L.seats == 0].movement_class.value_counts().to_dict(), "booked_zero": round(float((Z.pax_booked == 0).mean()), 5),
                 "checked_gt_booked": round(float((L.pax_checked > L.pax_booked).mean()), 5),
                 "checked_present_on_cancelled": round(float(L.loc[L.movement_class.eq("cancelled"), "pax_checked"].notna().mean()), 4),
                 "seats_distribution": L.seats.value_counts().head(10).to_dict(),
                 "pax_status_values": L.pax_status.value_counts(dropna=False).head(8).to_dict()}
        # survivorship: does pax_booked availability depend on being cancelled? (within J/Y/Z, months with any pax data)
        P = L[L.svc_type.isin(["J", "Y", "Z"])].copy(); P["canc"] = P.movement_class.eq("cancelled")
        months_with = P.groupby("month").pax_booked.apply(lambda s: s.notna().mean() > 0.5); P = P[P.month.map(months_with)]
        surv = {"booked_missing_rate_cancelled": round(float(P.loc[P.canc, "pax_booked"].isna().mean()), 4),
                "booked_missing_rate_operated": round(float(P.loc[~P.canc, "pax_booked"].isna().mean()), 4),
                "mean_lf_booked_cancelled": round(float((P.pax_booked / P.seats.where(P.seats > 0))[P.canc].mean()), 4),
                "mean_lf_booked_operated": round(float((P.pax_booked / P.seats.where(P.seats > 0))[~P.canc].mean()), 4)}
        job.tick(stage="plausibility")
        by_month.to_csv(OUT / "missing_by_month.csv"); pd.concat({"class": by_class, "svc": by_svc, "owner": by_owner}).to_csv(OUT / "missing_by_group.csv")
        summ = {"overall_missing": {c: round(float(L[c].isna().mean()), 4) for c in cols}, "by_movement_class": by_class.to_dict("index"),
                "by_svc": by_svc.to_dict("index"), "by_owner": by_owner.to_dict("index"), "plausibility": plaus, "survivorship": surv,
                "months_mostly_missing_booked": by_month.index[by_month.pax_booked > 0.5].tolist()}
        runtime.atomic_write(OUT / "summary.json", json.dumps(summ, indent=1, default=str))
        ledger.append("experiments", {"title": "W1 passenger/capacity missingness, plausibility and survivorship", "status": "completed",
            "category": "directly_observed", "executed_at": runtime._now(), "preregistered": True, "code_version": ledger.code_version(),
            "results": summ, "results_path": "experiments/W1_pax", "reproduce": "python research/w1_pax.py"})
        job.tick(stage="done"); print(json.dumps(summ, indent=1, default=str)); print(by_month.to_string())


if __name__ == "__main__":
    main()
