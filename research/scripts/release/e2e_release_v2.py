"""(v2: API URL / output tag from env AERONEXUS_E2E_API / AERONEXUS_E2E_TAG; earlier outputs kept)
Release E2E against the live local services (confidential: output contains operational data).

Usage: python e2e_release.py [phase]   phase = run (default) | persist
Writes JSON results next to this file. Uses only the documented /v1 API over loopback HTTP.
"""
import json
import sqlite3
import sys
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

import httpx
import os

HERE = Path(__file__).parent
ROOT = HERE.parent
API = os.environ.get("AERONEXUS_E2E_API", "http://127.0.0.1:8000")
TAG = os.environ.get("AERONEXUS_E2E_TAG", "v2")
HDR = {"Origin": "http://127.0.0.1:3000", "Content-Type": "application/json"}
IST = timezone(timedelta(hours=5, minutes=30))
CASES = [("primary", "GOI", "2025-12-05", "LEG", 5), ("backup", "COK", "2025-04-11", "CYCLE", 5)]


def body(station, day, unit, k):
    d = date.fromisoformat(day)
    as_of = datetime.combine(d, dtime.min, IST).astimezone(timezone.utc) + timedelta(hours=6)
    return {"day": day, "as_of_utc": as_of.isoformat(), "station": station, "start_minute": 360,
            "end_minute": 1440, "cut_target": k, "unit_type": unit}


def post(c, path, js, **params):
    t = time.perf_counter()
    r = c.post(path, json=js, params=params or None)
    return r, round((time.perf_counter() - t) * 1000, 1)


def decisions():
    db = ROOT / "integration_coordination" / "controller_review.sqlite3"
    with sqlite3.connect(db) as con:
        tables = [t for (t,) in con.execute("select name from sqlite_master where type='table'")]
        return {t: con.execute(f"select count(*) from {t}").fetchone()[0] for t in tables}


def run():
    out = {"started": datetime.now(timezone.utc).isoformat(), "cases": {}}
    with httpx.Client(base_url=API, headers=HDR, timeout=120) as c:
        out["health"] = c.get("/v1/health").json()
        out["ready_status"] = c.get("/v1/ready").status_code
        for name, st, day, unit, k in CASES:
            b = body(st, day, unit, k)
            res = {"request": b}
            cand, res["candidates_ms"] = post(c, "/v1/candidates", b)
            res["candidates_status"] = cand.status_code
            alloc, res["allocate_ms"] = post(c, "/v1/allocate", b)
            res["allocate_status"] = alloc.status_code
            j = alloc.json()
            d = j.get("data", j)
            p0 = d["plans"][0]
            res.update(status=d["status"], optimum=p0["objective"], comparator=d["comparator"],
                       n_plans=len(d["plans"]), validation_keys=sorted(d.get("validation", {})),
                       verification=p0.get("verification"), request_id=j.get("request_id"))
            imp, res["impact_ms"] = post(c, "/v1/allocation-impact", b, rank=1, result_request_id=j["request_id"])
            res["impact_status"] = imp.status_code
            res["impact"] = imp.json().get("data")
            unbound, _ = post(c, "/v1/allocation-impact", b)
            res["impact_unbound_status"] = unbound.status_code
            legs = [lid for u in d["units"] for lid in u["leg_ids"]][:5]
            fc, res["forecast_ms"] = post(c, "/v1/forecast", {"day": day, "as_of_utc": b["as_of_utc"], "leg_ids": legs})
            res["forecast_status"] = fc.status_code
            res["forecast_summary"] = fc.json().get("data")
            cut = {"day": day, "as_of_utc": b["as_of_utc"]}
            rc, res["reconstruct_ms"] = post(c, "/v1/reconstruct", cut)
            res["reconstruct_status"] = rc.status_code
            rd = rc.json().get("data") or {}
            res["reconstruct_head"] = {k2: rd.get(k2) for k2 in ("status", "reliability", "abstention", "error") if k2 in rd}
            rv, res["recovery_ms"] = post(c, "/v1/recovery", {kk: vv for kk, vv in b.items() if kk not in ("cut_target", "unit_type")})
            res["recovery_status"] = rv.status_code
            vd = rv.json().get("data") or {}
            res["recovery_head"] = {k2: vd.get(k2) for k2 in ("status", "abstention", "error") if k2 in vd}
            res["recovery_n_plans"] = len(vd.get("plans") or [])
            out["cases"][name] = res
        before = decisions()
        rid = out["cases"]["primary"]["request_id"]
        dec = c.post("/v1/controller-decision", json={"result_request_id": rid, "rank": 1, "note": f"Release E2E verification ({TAG})"})
        out["decision_status"], out["decision_reply"] = dec.status_code, dec.json()
        out["decisions_before"], out["decisions_after"] = before, decisions()
        # security probes (all must be rejected)
        probes = {
            "foreign_origin": c.get("/v1/health", headers={"Origin": "https://evil.example"}),
            "cross_site": c.post("/v1/allocate", json=body(*CASES[0][1:]), headers={"sec-fetch-site": "cross-site"}),
            "foreign_host": c.get("/v1/health", headers={"Host": "evil.example"}),
            "wrong_content_type": c.post("/v1/allocate", content=b"x", headers={"Content-Type": "text/plain"}),
            "oversize": c.post("/v1/allocate", content=b"{" + b" " * (300 * 1024) + b"}"),
        }
        out["security"] = {k3: v.status_code for k3, v in probes.items()}
    (HERE / f"e2e_{TAG}_run.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    return out


def persist():
    with httpx.Client(base_url=API, headers=HDR, timeout=60) as c:
        out = {"ready_status": c.get("/v1/ready").status_code, "decisions": decisions()}
    prev = json.loads((HERE / f"e2e_{TAG}_run.json").read_text(encoding="utf-8"))
    out["persisted"] = out["decisions"] == prev["decisions_after"]
    (HERE / f"e2e_{TAG}_persist.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


if __name__ == "__main__":
    r = persist() if (sys.argv[1:] or ["run"])[0] == "persist" else run()
    if "cases" in r:
        for n, cse in r["cases"].items():
            print(n, cse["status"], "optimum", cse["optimum"].get("total"), "| comparator",
                  json.dumps(cse["comparator"], default=str)[:300])
            print("  ms", {k: cse[k] for k in cse if k.endswith("_ms")})
            print("  http", {k: cse[k] for k in cse if k.endswith("_status")}, "recovery", cse["recovery_head"],
                  "plans", cse["recovery_n_plans"], "reconstruct", cse["reconstruct_head"])
        print("ready", r["ready_status"], "decision", r["decision_status"], r["decisions_before"], "->", r["decisions_after"])
        print("security", r["security"])
    else:
        print(r)
