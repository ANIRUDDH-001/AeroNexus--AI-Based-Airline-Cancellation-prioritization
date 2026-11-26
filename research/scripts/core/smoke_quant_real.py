"""Real-day quantisation bounds of the cut allocator (relative values only; CONFIDENTIAL, local)."""
import sys
from collections import Counter
from datetime import date, timedelta
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "packages" / "core"))
from aeronexus_core.adapters.canonical import snapshot_for_day
from aeronexus_core.contracts.types import AllocationUnitType, CutAllocationRequest, LegStatus
from aeronexus_core.network.state import e0_utc
from aeronexus_core.service import CoreService
svc = CoreService.from_env()
for d in (date(2025, 12, 5), date(2026, 1, 14)):
    s = snapshot_for_day(d, e0_utc(d) + timedelta(hours=5), cancel_reveal="at_std", retrospective_tail=False)
    st = Counter(g.origin for g in s.legs if g.status == LegStatus.SCHEDULED).most_common(1)[0][0]
    for ut, K in ((AllocationUnitType.CYCLE, 10), (AllocationUnitType.LEG, 20)):
        r = svc.allocate_cuts(CutAllocationRequest(request_id="q", snapshot=s, station=st, window_start_utc=s.as_of_utc,
                                                   window_end_utc=s.as_of_utc + timedelta(hours=18), unit_type=ut, cut_target=K))
        qv = r.validation["quantisation"]; opt = abs(r.plans[0].objective.value)
        gaps = [abs(b.objective.value - a.objective.value) for a, b in zip(r.plans, r.plans[1:])]
        print(d, ut.value, "K", K, "groups", r.validation["n_groups"], "gap_bound/|opt|", f"{qv['optimality_gap_bound'] / opt:.2e}",
              "gap_bound", f"{qv['optimality_gap_bound']:.2e}", "min_rank_gap/gap_bound",
              f"{(min(g for g in gaps if g > 0) / qv['optimality_gap_bound']) if any(g > 0 for g in gaps) else None}",
              "near_ties", qv["near_tie_ranks"], "tie_with_rank", [p.tie_with_rank for p in r.plans], "recompute_ok", r.validation["recompute_ok"], flush=True)
