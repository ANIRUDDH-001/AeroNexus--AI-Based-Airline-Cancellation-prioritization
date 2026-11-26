"""Observed historical views. The core never consumes these rows as decision-time inputs."""

from collections import Counter, defaultdict
from datetime import datetime
from statistics import median
from typing import Any

from .store import BAD_TIMES, IST, OPERATED, finite_int

Row = dict[str, Any]

KPI_LIMITS = [
    "Schedule count uses final scheduled legs and cancellation records in the canonical extract.",
    "Operated includes operated and diverted final records. OTP counts departures at most 15 minutes late.",
    "OTP and delay bins use departures with usable timestamps. The denominator is reported with the rate.",
    "Active aircraft counts observed registrations, a utilization proxy. Fleet availability is unknown.",
]


def departure_delay(row: Row) -> float | None:
    atd, std = row["atd_utc"], row["std_utc"]
    if atd and std and row["movement_class"] in OPERATED and row["timestamp_quality"] not in BAD_TIMES:
        return (atd - std).total_seconds() / 60
    return None


def observed_flight(row: Row) -> Row:
    return {
        "leg_id": row["record_id"], "flight_number": row["flt"], "suffix": row["suff"],
        "origin": row["dep"], "destination": row["arr"], "scheduled_destination": row["orig_arr"] or row["arr"],
        "std_utc": row["std_utc"], "sta_utc": row["sta_utc"], "atd_utc": row["atd_utc"], "ata_utc": row["ata_utc"],
        "status": row["movement_class"], "tail_id": row["reg"], "aircraft_type": row["ac_type_assigned"],
        "tail_provenance": "AS_OPERATED" if row["reg"] and row["movement_class"] in OPERATED else "UNVERIFIED",
        "departure_delay_min": departure_delay(row), "timestamp_quality": row["timestamp_quality"],
        "pax_booked": finite_int(row["pax_booked"]) if row["pax_status"] == "reported" else None,
        "pax_checked": finite_int(row["pax_checked"]) if row["pax_status"] == "reported" else None,
        "passenger_status": row["pax_status"],
        "cancellation_reason_family": row["reason_family"] if row["movement_class"] == "cancelled" else None,
    }


def overview(rows: tuple[Row, ...]) -> Row:
    delays = [delay for row in rows if (delay := departure_delay(row)) is not None]
    counts = Counter(row["movement_class"] for row in rows)
    routes = Counter((row["dep"], row["orig_arr"] or row["arr"]) for row in rows if row["dep"] and row["arr"])
    cancelled = Counter(row["dep"] for row in rows if row["movement_class"] == "cancelled" and row["dep"])
    tails = {row["reg"] for row in rows if row["reg"] and row["movement_class"] in OPERATED}
    hours: dict[int, Counter] = defaultdict(Counter)
    for row in rows:
        if row["std_utc"] is None:
            continue
        h = row["std_utc"].astimezone(IST).hour
        hours[h]["scheduled"] += 1
        if row["movement_class"] == "cancelled":
            hours[h]["cancelled"] += 1
        delay = departure_delay(row)
        if delay is not None:
            hours[h]["timed"] += 1
            hours[h]["late"] += delay > 15
    return {
        "scheduled": len(rows), "operated": sum(counts[k] for k in OPERATED), "cancelled": counts["cancelled"],
        "timed_departures": len(delays), "otp15_pct": 100 * sum(d <= 15 for d in delays) / len(delays) if delays else None,
        "median_delay_min": median(delays) if delays else None, "aircraft_observed": len(tails),
        "delay_distribution": [
            {"label": "≤15 min", "count": sum(d <= 15 for d in delays)},
            {"label": "16–60 min", "count": sum(15 < d <= 60 for d in delays)},
            {"label": ">60 min", "count": sum(d > 60 for d in delays)},
        ],
        "stations": sorted({row[k] for row in rows for k in ("dep", "arr", "orig_arr") if row[k]}),
        "station_cancellations": [{"station": code, "count": n} for code, n in cancelled.most_common(12)],
        "routes": [{"origin": a, "destination": b, "scheduled": n} for (a, b), n in routes.most_common(20)],
        "timeline": [
            {"hour": hour, "scheduled": hours[hour]["scheduled"], "cancelled": hours[hour]["cancelled"],
             "timed": hours[hour]["timed"], "late": hours[hour]["late"]}
            for hour in range(24)
        ],
    }


def rotations(rows: tuple[Row, ...]) -> dict[str, list[Row]]:
    groups: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        if row["reg"] and row["movement_class"] in OPERATED:
            groups[row["reg"]].append(row)
    return dict(sorted(groups.items()))


def minutes_between(later: datetime | None, earlier: datetime | None) -> float | None:
    return (later - earlier).total_seconds() / 60 if later and earlier else None
