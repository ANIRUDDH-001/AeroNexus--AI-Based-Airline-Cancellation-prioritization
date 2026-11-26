"""C1 follow-up check (POST HOC, E-P2-C1-02): tie-breaking sensitivity of persistence P@k and owner-null proxy check.
nlargest() breaks ties by row order; persistence scores are heavily tied. Re-score persistence with random tie-breaks
(20 seeds) and report the share of groups whose k-boundary falls inside a tie. Also crosstab ac_owner null vs label."""
from __future__ import annotations
import sys, pathlib, json
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import ledger, runtime, c1_followup as c  # noqa: E402

OUT = runtime.ROOT / "experiments/C1_followup"


def main():
    with runtime.Job("J-C1-ties", "E-P2-C1-02", 3, "stages", ["experiments/C1_followup/ties.json"], 900, 3000) as job:
        L0 = c.base_table(); own = pd.crosstab(L0.ac_owner.isna(), L0.y, normalize="index").round(4).to_dict()
        F = c.persistence(L0); L = pd.concat([L0, F], axis=1); L = L[(L.date >= "2024-05-14") & L.ac_owner.notna()]; job.tick(stage="persistence")
        G = c.groups(L); te = G[G.date >= c.SPLIT].copy(); res = {"owner_null_vs_y_rowshare": own}
        for s in ["rt_rate_7", "rt_ewm_14", "rt_rate_28"]:
            te[s] = te[s].fillna(-1); boundary_tie = []
            for _, g in te.groupby("gid"):
                k = int(g.y.sum()); v = np.sort(g[s].to_numpy())[::-1]; boundary_tie.append(k < len(v) and v[k - 1] == v[k])
            vals = []
            for seed in range(20):
                te["_s"] = te[s] + np.random.default_rng(seed).random(len(te)) * 1e-9
                vals.append(c.p_at_k(te, "_s"))
            res[s] = {"p_at_k_row_order": round(c.p_at_k(te, s), 4), "p_at_k_random_ties_mean": round(float(np.mean(vals)), 4),
                      "p_at_k_random_ties_sd": round(float(np.std(vals)), 4), "share_groups_tie_at_k_boundary": round(float(np.mean(boundary_tie)), 4)}
            job.beat(stage=s)
        job.tick(stage="ties")
        runtime.atomic_write(OUT / "ties.json", json.dumps(res, indent=1, default=str))
        ledger.append("experiments", {"title": "C1 follow-up POST HOC: persistence tie-breaking sensitivity + owner-null proxy check", "status": "completed",
            "category": "experimentally_validated", "executed_at": runtime._now(), "preregistered": False, "code_version": ledger.code_version(),
            "results": res, "results_path": "experiments/C1_followup/ties.json", "reproduce": "python research/c1_ties.py"})
        job.tick(stage="done"); print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
