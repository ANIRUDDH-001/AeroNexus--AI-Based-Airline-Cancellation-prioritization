"""Diagnose recovery finalists: search vs hold-out improvement (CONFIDENTIAL, local)."""
import json, sys
from datetime import date, timedelta
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "packages" / "core"))
from collections import Counter
from aeronexus_core.adapters.canonical import snapshot_for_day
from aeronexus_core.contracts.types import LegStatus, RecoveryRequest
from aeronexus_core.network.state import e0_utc
from aeronexus_core.service import CoreService
svc = CoreService.from_env()
for d, h in ((date(2026, 3, 2), 12), (date(2026, 1, 14), 14)):
    s = snapshot_for_day(d, e0_utc(d) + timedelta(hours=h), cancel_reveal="at_std", retrospective_tail=False)
    st_ = Counter(g.origin for g in s.legs if g.status == LegStatus.SCHEDULED and g.std_utc > s.as_of_utc).most_common(1)[0][0]
    for S in (4, 16):
        r = svc.recommend_recovery(RecoveryRequest(request_id="d", snapshot=s, stations=[st_], window_start_utc=s.as_of_utc,
                                                   window_end_utc=s.as_of_utc + timedelta(hours=6), n_scenarios=S, budget_ms=5000))
        print(d, h, "S", S, r.status.value, r.search.wall_ms, r.search.timed_out,
              json.dumps(r.abstention.details["finalists_not_beyond_noise"] if r.abstention else [p.explanation[:160] for p in r.plans]))
