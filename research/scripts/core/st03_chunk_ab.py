"""ST-03 A/B: EVAL_CHUNKS=1 (pre-change behaviour) vs 4, interleaved, cold service per run. Summaries only."""
import json, sys, time
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from smoke_core_real import snapshot_for_day, e0_utc  # noqa: E402
from aeronexus_core.service import CoreService  # noqa: E402
from aeronexus_core.contracts.types import RecoveryRequest  # noqa: E402
from aeronexus_core.recovery import search  # noqa: E402

rows = []
for d, h in ((date(2026, 1, 14), 5), (date(2026, 3, 3), 5)):
    s = snapshot_for_day(d, e0_utc(d) + timedelta(hours=h), cancel_reveal="at_std", retrospective_tail=False)
    for rep in range(3):
        for chunks in ((1, 4) if rep % 2 == 0 else (4, 1)):
            search.EVAL_CHUNKS = chunks
            svc = CoreService.from_env()
            t0 = time.perf_counter()
            r = svc.recommend_recovery(RecoveryRequest(request_id="ab", snapshot=s, stations=None,
                                                       window_start_utc=s.as_of_utc, window_end_utc=None,
                                                       n_scenarios=4, budget_ms=5000))
            st = r.search.stage_ms
            row = {"day": str(d), "h": h, "chunks": chunks, "wall_s": round(time.perf_counter() - t0, 3),
                   "status": r.abstention.reason_code if r.abstention else r.status.value, "timed_out": r.search.timed_out,
                   "per_tail_ms": st.get("per_tail_evaluation"), "holdout_wait_ms": st.get("holdout_baseline_wait"),
                   "setup_ms": st.get("setup_before_search")}
            rows.append(row)
            print(json.dumps(row), flush=True)
for c in (1, 4):
    sel = [r for r in rows if r["chunks"] == c]
    print("chunks", c, "mean per_tail_ms", round(sum(r["per_tail_ms"] for r in sel) / len(sel), 1),
          "mean wall_s", round(sum(r["wall_s"] for r in sel) / len(sel), 3),
          "timeouts", sum(r["timed_out"] for r in sel), "/", len(sel))
