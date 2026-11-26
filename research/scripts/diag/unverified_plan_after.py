"""Re-run the 4 UNVERIFIED_PLAN cases from CLAUDE-COST-EVAL-2 through the product allocate() after the gate fix."""
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from fastapi.testclient import TestClient
from aeronexus_api import operations as ops
from aeronexus_api.operations_schemas import AllocationInput

IST = timezone(timedelta(hours=5, minutes=30))
CASES = [("2024-08-21", 12, "TRV"), ("2024-07-19", 12, "IXC"), ("2025-01-15", 12, "VNS"), ("2025-05-09", 6, "IXR")]
with TestClient(ops.app, base_url="http://127.0.0.1:8000"):
    for ds, h, st in CASES:
        r = SimpleNamespace(app=ops.app, state=SimpleNamespace(request_id=uuid.uuid4().hex))
        d = date.fromisoformat(ds); cut = datetime(d.year, d.month, d.day, h, tzinfo=IST)
        body = AllocationInput(day=ds, as_of_utc=cut.isoformat(), start_minute=h * 60, end_minute=1440, station=st,
                               cut_target=3, unit_type="LEG")
        _, res = ops.allocate(r, body)
        print(ds, st, res.status.value, "plans", len(res.plans), "ties", [p.tie_with_rank for p in res.plans])
