"""Sustained-operation memory check for the CoreService caches (finding C).

Drives forecast + experimental recovery across many operating dates, two cutoffs per date and several recovery seeds
in ONE process, recording process RSS and cache sizes after every request. A bounded service plateaus after warm-up;
an unbounded one keeps growing with the number of distinct dates / seeds.

    python scripts/sustained_cache_bench.py --days 14 --seeds 3 --out <confidential root>/experiments/C_cache/<tag>.json

Uses the real confidential root (AERONEXUS_CONFIDENTIAL_ROOT) and holds the shared compute slot for the whole run.
The output contains only timings, RSS and cache counts (no records), but keep it in the confidential root.
"""
from __future__ import annotations

import argparse
import gc
import json
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / p) for p in ("packages/core", "packages/data")]

import psutil  # noqa: E402

from aeronexus_core.contracts.types import ForecastRequest, RecoveryRequest  # noqa: E402
from aeronexus_core.service import CoreService  # noqa: E402
from aeronexus_data.resources import compute_slot  # noqa: E402
from aeronexus_data.store import CanonicalStore, confidential_root, utc_start  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--end", default="2026-03-31")
    ap.add_argument("--stride", type=int, default=9, help="days between sampled operating dates")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    root = confidential_root()
    store = CanonicalStore(root)
    proc = psutil.Process()
    rows = []
    t_start = time.perf_counter()
    with compute_slot(store.file("integration_coordination/resource_slot.lock")):
        svc = CoreService.from_env()
        svc.history, svc.rotation_history = store.history_frame, store.rotation_history_frame
        end = date.fromisoformat(a.end)
        days = [end - timedelta(days=a.stride * i) for i in range(a.days)]
        for i, d in enumerate(days):
            for hour in (6, 12):
                cutoff = utc_start(d) + timedelta(hours=hour)
                snap = store.snapshot(d, cutoff, include_context=True)
                t0 = time.perf_counter()
                svc.forecast(ForecastRequest(request_id=f"f{i}{hour}", snapshot=snap))
                tf = time.perf_counter() - t0
                for seed in range(a.seeds if hour == 6 else 1):
                    t0 = time.perf_counter()
                    r = svc.recommend_recovery(RecoveryRequest(request_id=f"r{i}{hour}{seed}", snapshot=snap, seed=seed))
                    tr = time.perf_counter() - t0
                    gc.collect()
                    stats = svc.cache_stats() if hasattr(svc, "cache_stats") else {
                        "contexts": len(svc._ctx), "history_days": len(svc._hist), "prior_days": len(svc._priors),
                        "derived_entries": sum(len(c.cache) for c in svc._ctx.values())}
                    rows.append({"i": len(rows), "day": d.isoformat(), "cutoff_h_ist": hour, "seed": seed,
                                 "rss_mib": round(proc.memory_info().rss / 2 ** 20, 1), "forecast_s": round(tf, 3),
                                 "recovery_s": round(tr, 3), "recovery_status": r.status.value, **stats})
                    print(json.dumps(rows[-1]), flush=True)
    rss = [r["rss_mib"] for r in rows]
    third = max(1, len(rss) // 3)
    out = {"created_utc": datetime.now(UTC).isoformat(), "args": vars(a), "n_requests": len(rows),
           "wall_s": round(time.perf_counter() - t_start, 1), "rss_first_third_max": max(rss[:third]),
           "rss_last_third_max": max(rss[-third:]), "rss_final": rss[-1], "rss_peak": max(rss),
           "recovery_s_median": sorted(r["recovery_s"] for r in rows)[len(rows) // 2],
           "forecast_s_median": sorted(r["forecast_s"] for r in rows)[len(rows) // 2], "rows": rows}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print({k: v for k, v in out.items() if k != "rows"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
