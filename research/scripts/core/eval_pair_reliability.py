"""E-CORE-08: reliability of round-trip (cycle) candidates built on decision-time inferred tails (CONFIDENTIAL, local).

Pre-registered (written before running):
* product path exactly: CoreService.with_inferred_tails (r2_sweep_v1, no_type, threshold from the E-CORE-06 card);
* snapshots: the E-CORE-06 EVALUATION days (incl. its 3 disruption days), as_of 05:00 and 12:00 IST, decision-time tails;
* candidate pair = two consecutive legs of one (known + inferred) tail chain forming A->B->A, both SCHEDULED, first leg
  after as_of, at least one leg INFERRED (the same rule recovery uses);
* truth: operated/diverted legs with a registration, ordered per registration by actual (else scheduled) departure;
  pair CORRECT iff both legs were flown by the same aircraft AND consecutively (removing both keeps that aircraft
  continuous). Secondary: exact tail = the inferred tail. Pairs with a leg cancelled in reality have no truth
  (reported separately, excluded from the shares);
* threshold is NOT re-tuned here; the result is recorded on the method card as `pair_reliability`.
Run: python research/core/watchdog.py --job-id E-CORE-08 --mem-mb 4000 --timeout-s 3600 --log runs/E-CORE-08.log -- python research/core/eval_pair_reliability.py
"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

ROOT = __import__("pathlib").Path(__import__("os").environ.get("AERONEXUS_CONFIDENTIAL_ROOT") or __import__("pathlib").Path.home() / "AeroNexus-Confidential")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "packages" / "core"))
sys.path.insert(0, str(ROOT / "research"))
from aeronexus_core.adapters.canonical import canonical_legs, snapshot_for_day  # noqa: E402
from aeronexus_core.contracts.types import LegStatus, TailProvenance  # noqa: E402
from aeronexus_core.network.state import e0_utc  # noqa: E402
from aeronexus_core.service import CoreService  # noqa: E402

OUT = ROOT / "experiments/CORE_08_pair_reliability"
ASOF_H = (5, 12)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    s06 = json.loads((ROOT / "experiments/CORE_06_reconstruction/summary.json").read_text(encoding="utf-8"))
    days = [date.fromisoformat(x) for x in s06["eval_days"]]
    dis = set(s06["eval_disruption_days"])
    L = canonical_legs()
    op = L[L.movement_class.isin(["operated", "diverted"]) & L.reg.notna()].copy()
    op["t"] = op.atd_utc.fillna(op.std_utc)
    op = op.sort_values(["reg", "t", "record_id"], kind="stable")
    op["pos"] = op.groupby("reg").cumcount()
    truth = {str(r): (str(g), int(p)) for r, g, p in zip(op.record_id, op.reg, op.pos, strict=True)}
    svc = CoreService.from_env()
    thr = svc.recon_threshold
    rows = []
    for d in days:
        for h in ASOF_H:
            s = snapshot_for_day(d, e0_utc(d) + timedelta(hours=h), cancel_reveal="at_std", retrospective_tail=False)
            si, _n = svc.with_inferred_tails(s)
            chains: dict[str, list] = {}
            for g in si.legs:
                if g.tail_id is not None and g.status != LegStatus.CANCELLED:
                    chains.setdefault(g.tail_id, []).append(g)
            for t, ch in chains.items():
                ch.sort(key=lambda g: (g.std_utc, g.leg_id))
                for a, b in zip(ch, ch[1:]):
                    if not (a.origin == b.destination and a.destination == b.origin and a.origin != a.destination):
                        continue
                    if not (a.status == b.status == LegStatus.SCHEDULED and a.std_utc > s.as_of_utc):
                        continue
                    inf = [g for g in (a, b) if g.tail_provenance == TailProvenance.INFERRED]
                    if not inf:
                        continue
                    ta, tb = truth.get(a.leg_id), truth.get(b.leg_id)
                    has = ta is not None and tb is not None
                    rows.append(dict(day=str(d), asof_h=h, disruption=str(d) in dis, tail=t, n_inferred=len(inf),
                                     min_conf=min(g.tail_confidence or 0.0 for g in inf), has_truth=has,
                                     same_ac_consecutive=bool(has and ta[0] == tb[0] and tb[1] == ta[1] + 1),
                                     exact_tail=bool(has and ta[0] == tb[0] == t and tb[1] == ta[1] + 1)))
            print(d, h, len(rows), flush=True)
    R = pd.DataFrame(rows)
    R.to_parquet(OUT / "pairs.parquet", index=False)

    def summ(X):
        T = X[X.has_truth]
        return {"n_pairs": int(len(T)), "n_without_truth": int((~X.has_truth).sum()),
                "correct_share": round(float(T.same_ac_consecutive.mean()), 4) if len(T) else None,
                "exact_tail_share": round(float(T.exact_tail.mean()), 4) if len(T) else None}

    res = {"experiment": "E-CORE-08", "method": "r2_sweep_v1", "threshold": thr, "days": [str(x) for x in days],
           "all": summ(R), "disruption_days": summ(R[R.disruption]), "non_disruption": summ(R[~R.disruption]),
           "by_asof": {str(h): summ(R[R.asof_h == h]) for h in ASOF_H},
           "by_n_inferred": {str(k): summ(R[R.n_inferred == k]) for k in (1, 2)}}
    (OUT / "summary.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    card_p = ROOT / "models/serving/reconstruction/r2_sweep_v1.json"
    card = json.loads(card_p.read_text(encoding="utf-8"))
    card["pair_reliability"] = {**res["all"], "experiment": "E-CORE-08", "disruption_days": res["disruption_days"],
                                "definition": "share of inferred-tail round-trip candidates whose two legs were flown "
                                              "consecutively by one aircraft (eval days, as_of 05/12 IST)"}
    card_p.write_text(json.dumps(card, indent=1, default=str), encoding="utf-8")
    import ledger
    ledger.append("experiments", {"title": "E-CORE-08 pair reliability of inferred-tail round-trip candidates",
                                  "status": "completed", "category": "experimentally_validated", "preregistered": True,
                                  "results": res, "results_path": "experiments/CORE_08_pair_reliability/summary.json",
                                  "reproduce": "research/core/watchdog.py ... -- python research/core/eval_pair_reliability.py",
                                  "caveats": "retrospective; truth ordering by actual departure; cancelled-in-reality pairs excluded"})
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
