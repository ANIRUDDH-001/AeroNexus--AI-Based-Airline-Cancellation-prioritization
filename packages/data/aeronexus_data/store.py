"""Read the Phase II canonical artifacts without copying them into the code workspace."""

from __future__ import annotations

import csv
import json
import math
import os
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds

from aeronexus_core.contracts.types import (
    HistoryStatsRef,
    LegState,
    LegStatus,
    NetworkSnapshot,
    TailProvenance,
)

IST = timezone(timedelta(hours=5, minutes=30))
DATA_VERSION = "v1.1"
CANCELLATION_RULE = "Historical cancellations appear at scheduled departure. Actual decision times are absent."
SCHEDULE_LIMIT = "The schedule is reconstructed from the final extract. Published schedule revisions are unavailable."
TIMESTAMP_LIMIT = "Suspect or inconsistent actual times are withheld from reconstructed state."
BAD_TIMES = {"unresolved", "alt_plus1440_high"}
OPERATED = {"operated", "diverted"}
COLUMNS = [
    "record_id", "date", "flt", "suff", "dep", "arr", "orig_arr", "svc_type", "is_int", "reg",
    "ac_owner", "ac_type_assigned", "std_utc", "sta_utc", "atd_utc", "ata_utc",
    "sched_block_min", "dep_delay_min", "arr_delay_min", "movement_class", "pax_booked",
    "pax_checked", "pax_status", "seats", "reason_family",
]
REPORTS = {
    "benchmark": "C_model_benchmark.md",
    "reconstruction": "B_research_report.md",
    "optimization": "D_optimization_report.md",
    "simulator": "E_simulator_report.md",
    "performance": "F_performance_report.md",
    "readiness": "K_readiness_matrix.md",
    "requirements": "J_data_requirements_v2.md",
}

class CanonicalRevisionChanged(RuntimeError):
    pass


def utc_start(day: date) -> datetime:
    return datetime.combine(day, time.min, IST).astimezone(UTC)


def confidential_root() -> Path:
    root = Path(os.environ.get("AERONEXUS_CONFIDENTIAL_ROOT", Path.home() / "AeroNexus-Confidential")).resolve()
    checkout = Path(__file__).resolve().parents[3]
    excluded = [checkout, *[Path(p).resolve() for k, p in os.environ.items() if k.lower().startswith("onedrive")]]
    # The folder holding the checkout is treated as the code workspace (it may be cloud-synced) unless it is the
    # home directory or one of its ancestors, so a clone placed directly under home can still use the default root.
    home = Path.home().resolve()
    if checkout.parent != home and not home.is_relative_to(checkout.parent):
        excluded.append(checkout.parent)
    if any(root.is_relative_to(p) for p in excluded):
        raise ValueError("Configure a confidential root outside the code workspace and synced folders.")
    return root


def finite_int(value: float | None) -> int | None:
    return int(value) if value is not None and math.isfinite(value) and value >= 0 and value.is_integer() else None


class CanonicalStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self._canonical_paths = ("data/canonical/legs_v1_1.parquet", "data/features/ts_confidence_v1.parquet")
        self._files = tuple(self.file(relative) for relative in self._canonical_paths)
        self._pinned_revision = self._fingerprint()
        self.legs = ds.dataset(self._files[0], format="parquet")
        missing = set(COLUMNS + ["is_final_movement"]) - set(self.legs.schema.names)
        if missing:
            raise ValueError("Canonical leg columns are missing.")
        self.quality = ds.dataset(self._files[1], format="parquet")
        if not {"record_id", "ts_conf"} <= set(self.quality.schema.names):
            raise ValueError("Timestamp confidence columns are missing.")
        starts, ends = [], []
        for fragment in self.legs.get_fragments():
            metadata = fragment.metadata
            index = fragment.physical_schema.get_field_index("date")
            for i in range(metadata.num_row_groups):
                bounds = metadata.row_group(i).column(index).statistics
                starts.append(bounds.min)
                ends.append(bounds.max)
        self.first_day, self.last_day = min(starts), max(ends)
        self.version = DATA_VERSION
        self.assert_revision()
        self.revision = sha256(repr(self._pinned_revision).encode()).hexdigest()[:16]
        self.quality_table = lru_cache(maxsize=1)(self.quality_table)
        # The workbench needs the active and preceding days plus room to switch cases.
        # Retain both plain and overnight-context snapshots for two recent cutoffs.
        self.day = lru_cache(maxsize=4)(self.day)
        self.snapshot = lru_cache(maxsize=4)(self.snapshot)
        self.history_frame = lru_cache(maxsize=1)(self.history_frame)
        self.events = lru_cache(maxsize=1)(self.events)
        self.station_reference = lru_cache(maxsize=8)(self.station_reference)

    def _fingerprint(self) -> tuple[tuple[int, int, int, int], ...]:
        stats = (self.file(relative).stat() for relative in self._canonical_paths)
        return tuple((entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns) for entry in stats)

    def assert_revision(self) -> None:
        try:
            unchanged = self._fingerprint() == self._pinned_revision
        except (ValueError, OSError):
            unchanged = False
        if not unchanged:
            raise CanonicalRevisionChanged("Canonical inputs changed during the local service session.")

    def file(self, relative: str) -> Path:
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("Canonical artifacts must resolve inside the confidential root.")
        return path

    def scan(self, lo: date, hi: date, columns: list[str], *, operated: bool = False) -> pa.Table:
        self.assert_revision()
        final = ds.field("is_final_movement") | (ds.field("movement_class") == "cancelled")
        filters = final & (ds.field("date") >= lo) & (ds.field("date") < hi)
        if operated:
            filters &= ds.field("movement_class").isin(sorted(OPERATED))
        result = self.legs.to_table(columns=columns, filter=filters, use_threads=False)
        self.assert_revision()
        return result

    def quality_table(self) -> pa.Table:
        self.assert_revision()
        result = self.quality.to_table(columns=["record_id", "ts_conf"], use_threads=False)
        self.assert_revision()
        return result

    def timestamp_quality(self, ids: pa.ChunkedArray) -> pa.ChunkedArray:
        quality = self.quality_table()
        # The hash table contains only the requested IDs. Sort just those matches back into request order.
        indices = pc.index_in(quality["record_id"], value_set=ids)
        matches = pa.table({"index": indices, "quality": quality["ts_conf"]}).filter(pc.is_valid(indices))
        result = [None] * len(ids)
        for row in matches.to_pylist():
            result[row["index"]] = row["quality"]
        return pa.chunked_array([pa.array(result, type=pa.string())])

    def day(self, day: date) -> tuple[dict[str, Any], ...]:
        table = self.scan(day, day + timedelta(days=1), COLUMNS)
        table = table.append_column("timestamp_quality", self.timestamp_quality(table["record_id"]))
        return tuple(sorted(table.to_pylist(), key=lambda row: (row["std_utc"] or utc_start(day), row["record_id"])))

    def snapshot(self, day: date, cutoff: datetime, include_context: bool = False) -> NetworkSnapshot:
        legs: list[LegState] = []
        omitted = 0
        rows = self.day(day)
        if include_context and day > self.first_day:
            preceding = utc_start(day) - timedelta(hours=12)
            context = tuple(row for row in self.day(day - timedelta(days=1))
                            if row["std_utc"] and row["std_utc"] >= preceding
                            and row["movement_class"] in OPERATED and row["timestamp_quality"] not in BAD_TIMES
                            and row["atd_utc"] and row["atd_utc"] <= cutoff)
            rows = context + rows
        for row in rows:
            std, sta = row["std_utc"], row["sta_utc"]
            dest = row["orig_arr"] if row["movement_class"] == "diverted" else row["arr"]
            if not std or not sta or sta <= std or not row["dep"] or not dest or not (
                3 <= len(row["dep"]) <= 4 and 3 <= len(dest) <= 4
            ):
                omitted += 1
                continue
            atd, ata = row["atd_utc"], row["ata_utc"]
            cancelled = row["movement_class"] == "cancelled" and std <= cutoff
            if (
                cancelled or row["movement_class"] not in OPERATED
                or row["timestamp_quality"] in BAD_TIMES or not atd or atd > cutoff
            ):
                atd, ata = None, None
            if not atd or not ata or not atd <= ata <= cutoff or dest != row["arr"]:
                ata = None
            tail = row["reg"] if atd else None
            # Actual registration, owner and assigned equipment become visible with the departure.
            # Planned equipment and raw service codes can encode eventual cancellation.
            owner = row["ac_owner"] if atd else None
            status = LegStatus.CANCELLED if cancelled else LegStatus.ARRIVED if ata else (
                LegStatus.DEPARTED if atd else LegStatus.SCHEDULED
            )
            legs.append(LegState(
                leg_id=row["record_id"], flight_number=row["flt"], ops_date=row["date"], origin=row["dep"],
                destination=dest, std_utc=std, sta_utc=sta,
                service_type=row["svc_type"] if atd or cancelled else None,
                is_international=bool(row["is_int"]), wet_lease=(owner != "6E") if owner else None,
                aircraft_type=row["ac_type_assigned"] if atd else None,
                status=status, atd_utc=atd, ata_utc=ata, tail_id=tail,
                tail_provenance=TailProvenance.ACTUAL_KNOWN if tail else TailProvenance.UNASSIGNED,
                timestamp_quality=row["timestamp_quality"] if atd else None,
            ))
        snapshot_id = sha256(f"{self.revision}/{day}/{cutoff.isoformat()}/{include_context}".encode()).hexdigest()[:24]
        return NetworkSnapshot(
            snapshot_id=snapshot_id, as_of_utc=cutoff, ops_date=day, data_version=self.version, legs=legs,
            history=HistoryStatsRef(end_exclusive=day),
            attributes={"source": "Phase II canonical movements", "source_revision": self.revision,
                        "cancellation_reveal_rule": CANCELLATION_RULE, "omitted_schedule_rows": omitted,
                        "preceding_observed_legs": sum(leg.ops_date < day for leg in legs),
                        "schedule_basis": "reconstructed_final_extract"},
        )

    def history_frame(self, day: date):
        import pandas as pd

        columns = [
            "record_id", "date", "flt", "dep", "arr", "std_utc", "atd_utc", "ata_utc",
            "dep_delay_min", "arr_delay_min", "sched_block_min",
        ]
        rows = self.scan(day - timedelta(days=28), day, columns, operated=True)
        frame = rows.append_column("quality", self.timestamp_quality(rows["record_id"])).to_pandas()
        # At day-open, an earlier ops date may still have an overnight movement pending.
        start = pd.Timestamp(utc_start(day))
        frame = frame.loc[frame.std_utc.notna() & (frame.atd_utc <= start)].copy()
        known_arrival = frame.ata_utc.between(frame.atd_utc, start)
        frame["arr_delay_min"] = frame.arr_delay_min.where(known_arrival)
        frame["blk_dev"] = (
            (frame.ata_utc - frame.atd_utc).dt.total_seconds() / 60 - frame.sched_block_min
        ).where(known_arrival)
        frame["ts_bad"] = frame.quality.isin(BAD_TIMES)
        return frame

    def rotation_history_frame(self, day: date):
        import pandas as pd

        rows = self.scan(day - timedelta(days=28), day,
                         ["date", "flt", "dep", "reg", "std_utc", "atd_utc"], operated=True).to_pandas()
        rows = rows.loc[rows.reg.notna() & rows.std_utc.notna() & (rows.atd_utc <= utc_start(day))]
        return rows.assign(date=pd.to_datetime(rows.date)).drop(columns="atd_utc").reset_index(drop=True)

    def events(self) -> tuple[dict[str, Any], ...]:
        with self.file("reports/eda/events_v2.csv").open(encoding="utf-8", newline="") as source:
            return tuple({
                "id": row["event_id"], "start": row["start"], "end": row["end"], "peak": row["peak_day"],
                "cancellations": int(row["cancellations"]), "stations": json.loads(row["top_dep_stations"]),
            } for row in csv.DictReader(source))

    def station_reference(self, station: str, day: date) -> dict[str, Any]:
        curfew = ds.dataset(self.file("data/canonical/curfews_v1.parquet"), format="parquet")
        crew = ds.dataset(self.file("data/canonical/crew_quals_v1.parquet"), format="parquet")
        curfews = curfew.to_table(
            columns=["start_date", "end_date", "weekdays", "start_time", "end_time", "applies_dep", "applies_arr", "date_resolution"],
            filter=ds.field("airport") == station, use_threads=False,
        ).to_pylist()
        stamp = datetime.combine(day, time.min)
        qualifications = crew.to_table(
            columns=["crew_id", "ac_type", "code"],
            filter=(ds.field("base") == station) & (ds.field("valid_from") <= stamp) & (ds.field("valid_to") >= stamp),
            use_threads=False,
        ).to_pylist()
        groups: dict[tuple[str, str], set[int]] = defaultdict(set)
        for row in qualifications:
            groups[(row["ac_type"] or "Unknown", row["code"] or "Unknown")].add(row["crew_id"])
        return {
            "curfew_records": curfews,
            "crew_qualification_counts": [
                {"aircraft_type": ac, "code": code, "distinct_crew": len(ids)}
                for (ac, code), ids in sorted(groups.items())
            ],
            "limitations": [
                "Curfew records require interpretation and exemption review.",
                "Qualification counts describe records valid on the selected date. Crew availability and legality are unknown.",
            ],
        }

    def evidence(self, topic: str) -> str:
        return self.file(f"handoff/phase2/{REPORTS[topic]}").read_text(encoding="utf-8")

    def reliability_evidence(self) -> dict[str, Any]:
        def read(relative: str):
            return json.loads(self.file(relative).read_text(encoding="utf-8"))

        calibration = read("experiments/CORE_03_tail/summary.json")["F4_baseline_V0_F1F3"]
        groups = read("experiments/CORE_09_p60/summary.json")["class_counts"]["F3_primary"]
        p60 = read("models/serving/calibration/d3c_hybrid__cal-v1-f1f3.reliability.json")["p_gt60"]
        investigation = read("experiments/CORE_10_recovery_rootcause/summary.json")["runs"]
        benchmark = read("experiments/CORE_07_facade_bench/summary_20261126T093719.json")["runs"]
        outcomes = [run["recovery_network"] for run in benchmark]
        reasons = [output["abstention"] for output in outcomes if output["abstention"]]
        return {
            "coverage": {key: calibration[key] for key in ("coverage", "coverage_y_ge60", "coverage_y_ge180")},
            "p60_condition_groups": sum(groups.values()), "p60_miscalibrated_groups": groups["MISCALIBRATED"],
            "p60_evaluated_cells": len(p60["evaluated_cells"]), "p60_valid_cells": len(p60["valid_cells"]),
            "recovery_calls": len(outcomes), "recovery_plans": sum(output["plans"] for output in outcomes),
            "recovery_abstentions": {reason: reasons.count(reason) for reason in sorted(set(reasons))},
            "recovery_exante_candidates": sum(run["n_single_cycles"] + run["n_multi_cycle_subsets"] for run in investigation),
            "recovery_single_cycles": sum(run["n_single_cycles"] for run in investigation),
            "recovery_multi_cycle_subsets": sum(run["n_multi_cycle_subsets"] for run in investigation),
            "recovery_exante_positive_both": sum(run["n_positive_net_on_both_draw_sets"] for run in investigation),
            "recovery_hindsight_positive_snapshots": sum(bool(run["hindsight_positive_singles"]) for run in investigation),
        }
