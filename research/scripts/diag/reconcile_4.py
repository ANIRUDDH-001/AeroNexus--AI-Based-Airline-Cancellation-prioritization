"""Targeted rerun of the 4 CLAUDE-COST-EVAL-2 UNVERIFIED_PLAN cases after the E-071 gate fix (same protocol fields)."""
import json, uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from fastapi.testclient import TestClient
from aeronexus_api import operations as ops
from aeronexus_api.operations_schemas import AllocationInput
IST = timezone(timedelta(hours=5, minutes=30))
CASES = [("2024-08-21", 12, "TRV"), ("2024-07-19", 12, "IXC"), ("2025-01-15", 12, "VNS"), ("2025-05-09", 6, "IXR")]
out = []
with TestClient(ops.app, base_url="http://127.0.0.1:8000"):
    for ds, h, st in CASES:
        r = SimpleNamespace(app=ops.app, state=SimpleNamespace(request_id=uuid.uuid4().hex))
        d = date.fromisoformat(ds); cut = datetime(d.year, d.month, d.day, h, tzinfo=IST)
        body = AllocationInput(day=ds, as_of_utc=cut.isoformat(), start_minute=h * 60, end_minute=1440, station=st,
                               cut_target=3, unit_type="LEG")
        _, res = ops.allocate(r, body)
        comp = res.comparator or {}
        o, f = res.plans[0].objective.value, comp.get("objective")
        out.append({"day": ds, "cutoff_h": h, "station": st, "unit_type": "LEG", "K": 3, "status": res.status.value,
                    "optimum": o, "freq": f, "gap": f - o, "rel_gap": (f - o) / f if f else 0.0,
                    "recompute_ok": res.validation.get("recompute_ok")})
json.dump(out, open(str(__import__("pathlib").Path(__import__("os").environ.get("AERONEXUS_CONFIDENTIAL_ROOT") or __import__("pathlib").Path.home() / "AeroNexus-Confidential") / "submission/student_track/evidence/cost_eval_reconcile_4.json"), "w"), indent=1)
for x in out: print(x["day"], x["station"], x["status"], "rel_gap", round(x["rel_gap"], 4), "recompute", x["recompute_ok"])
