"""Profile one recovery call (CONFIDENTIAL, local; timing only)."""
from __future__ import annotations

import cProfile
import pstats
import sys
import time
from datetime import date, timedelta

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "packages" / "core"))
from aeronexus_core.adapters.canonical import snapshot_for_day  # noqa: E402
from aeronexus_core.contracts.types import RecoveryRequest  # noqa: E402
from aeronexus_core.network.simulate import resolve, run_plan, scenario_uniforms  # noqa: E402
from aeronexus_core.network.state import e0_utc  # noqa: E402
from aeronexus_core.service import CoreService  # noqa: E402

d = date(2026, 1, 14)
s = snapshot_for_day(d, e0_utc(d) + timedelta(hours=12), cancel_reveal="at_std", retrospective_tail=False)
svc = CoreService.from_env()
si, _ = svc.with_inferred_tails(s)
ctx = svc.context(si)
for S in (1, 4, 32):
    U = scenario_uniforms(ctx.st.n, S, 0)
    t0 = time.perf_counter()
    run_plan(ctx, resolve(ctx, []), U, ctx.mode, incremental=False)
    print("full re-sim S=", S, round(time.perf_counter() - t0, 3), "tails", len(ctx.st.chains), flush=True)
req = RecoveryRequest(request_id="p", snapshot=s, stations=None, window_start_utc=s.as_of_utc, n_scenarios=4, budget_ms=5000)
pr = cProfile.Profile()
pr.enable()
r = svc.recommend_recovery(req)
pr.disable()
print(r.status, r.search.model_dump() if r.search else None)
pstats.Stats(pr).sort_stats("cumulative").print_stats(25)
