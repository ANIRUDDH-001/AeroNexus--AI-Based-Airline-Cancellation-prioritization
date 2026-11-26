"""Diagnose UNVERIFIED_PLAN from CLAUDE-COST-EVAL-2: which allocation_consistent condition fails. Prints no flight ids."""
import uuid
from datetime import date, datetime, timedelta, timezone
from math import isclose, isfinite
from types import SimpleNamespace
from fastapi.testclient import TestClient
from aeronexus_api import operations as ops
from aeronexus_api.operations_schemas import AllocationInput
from aeronexus_core.contracts.types import CutAllocationRequest, CutAllocationResponse

IST = timezone(timedelta(hours=5, minutes=30))
CASES = [("2024-08-21", 12, "TRV"), ("2024-07-19", 12, "IXC"), ("2025-01-15", 12, "VNS"), ("2025-05-09", 6, "IXR")]
with TestClient(ops.app, base_url="http://127.0.0.1:8000"):
    for ds, h, st in CASES:
        r = SimpleNamespace(app=ops.app, state=SimpleNamespace(request_id=uuid.uuid4().hex))
        d = date.fromisoformat(ds); cut = datetime(d.year, d.month, d.day, h, tzinfo=IST)
        body = AllocationInput(day=ds, as_of_utc=cut.isoformat(), start_minute=h * 60, end_minute=1440, station=st,
                               cut_target=3, unit_type="LEG")
        snapshot, start, end = ops.window(r, body)
        fields = body.model_dump(exclude={"day", "as_of_utc", "start_minute", "end_minute"})
        res = ops.compute(r, "allocate_cuts", CutAllocationResponse, CutAllocationRequest(
            request_id=r.state.request_id, snapshot=snapshot, window_start_utc=start, window_end_utc=end,
            n_alternatives=3, **fields))
        print(f"== {ds} {st} status={res.status.value} plans={len(res.plans)} mode={res.validation.get('alternatives_mode')}"
              f" recompute_ok={res.validation.get('recompute_ok')}")
        units = {u.unit_id: u.leg_ids for u in res.units}
        last = float("-inf"); costs = {}
        for rank, p in enumerate(res.plans, 1):
            picked = set(p.unit_ids); legs = [x for u in picked for x in units[u]]
            c, rc = p.objective.value, p.objective.recomputed_value
            print(f"  rank={p.rank}/{rank} n_units={len(p.unit_ids)} uniq={len(picked)} in_units={picked <= units.keys()}"
                  f" dup_legs={len(legs) != len(set(legs))} legs_match={sorted(legs) == sorted(p.leg_ids)}"
                  f" cost={c:.4f} recomputed={rc} close={rc is not None and isclose(c, rc, abs_tol=1e-6, rel_tol=1e-6)}"
                  f" order_ok={c >= last} tie_with={p.tie_with_rank} tie_ok={(p.tie_with_rank is None or costs.get(p.tie_with_rank) == c)}"
                  f" eq_last_untied={c == last and p.tie_with_rank is None}")
            last = c; costs[rank] = c
