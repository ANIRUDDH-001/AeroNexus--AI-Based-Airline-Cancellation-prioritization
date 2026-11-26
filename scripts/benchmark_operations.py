"""Measure the running real-data product serially over loopback."""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta, timezone
from statistics import median, quantiles
from time import perf_counter
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from run_operations import port_number

METHODS = ("allocate_cuts", "forecast", "reconstruct", "simulate", "recommend_recovery")
IST = timezone(timedelta(hours=5, minutes=30))


class Probe:
    def __init__(self, port: int, samples: int):
        self.base = f"http://127.0.0.1:{port}/v1"
        self.samples = samples
        self.opener = build_opener(ProxyHandler({}))
        self.timings = {}

    def request(self, route, body=None, **parameters):
        opts = {} if body is None else {
            "data": json.dumps(body).encode("utf-8"), "headers": {"Content-Type": "application/json"},
        }
        start = perf_counter()
        try:
            with self.opener.open(Request(f"{self.base}/{route}?{urlencode(parameters)}", **opts), timeout=30) as reply:
                payload = json.load(reply)
        except HTTPError as error:
            try:
                code = json.load(error)["data"]["code"]
            except (ValueError, TypeError, KeyError):
                code = "HTTP_ERROR"
            raise RuntimeError(f"{route}: HTTP {error.code} ({code})") from None
        return payload, (perf_counter() - start) * 1000

    def measure(self, label, route, body=None, **parameters):
        series = []
        for _ in range(self.samples):
            result, elapsed = self.request(route, body, **parameters)
            if result["status"] not in ("AVAILABLE", "OK", "ABSTAIN"):
                raise RuntimeError(f"{route}: unexpected result {result['status']}")
            series.append(elapsed)
        self.timings[label] = {key: round(value, 1) for key, value in {
            "first_ms": series[0], "median_ms": median(series),
            "p95_ms": quantiles(series, n=20, method="inclusive")[18],
            "max_ms": max(series),
        }.items()}
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-port", default=8000, type=port_number)
    parser.add_argument("--samples", default=5, type=int)
    parser.add_argument("--require-full", action="store_true")
    args = parser.parse_args()
    if not 3 <= args.samples <= 20:
        parser.error("Use between 3 and 20 serial samples.")
    from aeronexus_data.resources import ResourceUnavailable, require_host_headroom

    probe = Probe(args.api_port, args.samples)
    outcomes = {}
    try:
        require_host_headroom()
        health = probe.request("health")[0]
        available = health["data"]["methods"]
        missing = [key for key in METHODS if not available.get(key)]
        if args.require_full and missing:
            raise RuntimeError(f"Required core methods unavailable: {', '.join(missing)}")
        event = max(probe.request("events")[0]["data"], key=lambda row: row["cancellations"])
        day = date.fromisoformat(event["peak"])
        midnight = datetime.combine(day, datetime.min.time(), tzinfo=IST)
        cutoff = (midnight + timedelta(hours=6)).isoformat()
        station, observed_cuts = max(event["stations"].items(), key=lambda item: item[1])
        scope = {"day": str(day), "as_of_utc": cutoff, "station": station, "start_minute": 360, "end_minute": 1440}
        probe.measure("overview", "overview", day=day)
        probe.measure("flights", "flights", day=day, limit=25)
        replay = probe.measure("replay", "replay", day=day, as_of_utc=cutoff, limit=100)["data"]
        if available.get("allocate_cuts"):
            action = {**scope, "cut_target": 0}
            preview = probe.measure("candidates", "candidates", action)["data"]
            target = min(observed_cuts, len(preview["units"]))
            if not target:
                raise RuntimeError("The selected operating window has no eligible cut candidates.")
            action["cut_target"] = target
            result = probe.measure("allocation", "allocate", action)
            if not result["data"]["validation"]["recompute_ok"]:
                raise RuntimeError("Allocation results failed independent recomputation.")
            if available.get("simulate"):
                probe.measure("simulation_comparison", "allocation-impact", action, rank=1,
                              result_request_id=result["request_id"])
        decision = {"day": str(day), "as_of_utc": cutoff}
        if available.get("forecast"):
            flight = next((leg for leg in replay["items"] if leg["status"] == "SCHEDULED"), None)
            if flight is None:
                day_open = midnight.isoformat()
                state = probe.request("replay", day=day, as_of_utc=day_open, limit=100)[0]["data"]
                flight = next(leg for leg in state["items"] if leg["status"] == "SCHEDULED")
                decision["as_of_utc"] = day_open
            forecast = probe.measure("forecast", "forecast", {**decision, "leg_ids": [flight["leg_id"]]})
            if args.require_full and not any(item["valid"] for item in forecast["data"]["forecasts"]):
                raise RuntimeError("The real-data forecast benchmark returned no valid forecast.")
            outcomes["forecast"] = forecast["status"]
        if available.get("reconstruct"):
            probe.measure("reconstruction", "reconstruct", {"day": str(day), "as_of_utc": cutoff})
        if available.get("recommend_recovery"):
            recovery = probe.measure("recovery", "recovery", scope)
            outcomes["recovery"] = recovery["status"]
            if recovery["data"].get("abstention"):
                outcomes["recovery_reason"] = recovery["data"]["abstention"]["reason_code"]
    except (ResourceUnavailable, RuntimeError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps({
        "contract_version": health["provenance"]["contract_version"], "samples": args.samples,
        "missing_core_methods": missing, "serial_loopback_timings": probe.timings, "outcomes": outcomes,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
