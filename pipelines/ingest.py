"""Data foundation: raw operator extracts -> typed canonical parquet tables with provenance (confidential, local).

Run (repo root as cwd, PYTHONPATH="packages/core;packages/data;apps/api;.", under the watchdog):
    python -m pipelines.ingest <RAW_DIR> [--out-dir DIR] [--version v1] [--legs-glob PATTERN] [--legs-only]

Every source-specific name (file names, raw column headers, raw status tokens, the operator code, the cost-line
pattern) comes from the confidential schema map `<root>/config/ingest_schema_v1.json`; none is in this file. The
schema maps a logical key to the raw header (a list means "first alias present"). Missing keys fail closed.

Writes <out>/{legs,delays,crew_quals,curfews}_<version>.parquet, costs_<version>.json and manifest_<version>.json,
and appends a data-ledger record. The default output is <root>/data/canonical.

Time policy:
  * the date field is the UTC date of STD; std_utc = date + STD; sta_utc = std_utc + scheduled block.
  * The departure-delay field is modulo 1440. Numeric d < 720 -> late by d; d >= 720 -> early by 1440-d; the
    early token -> early by (STD-ATD) mod 1440; invalid/missing -> nearest-day fallback, flagged.
  * ata_utc = atd_utc + block when block exists, else nearest to sta, flagged.
Pax policy: 'a/b/c' -> components summed. Days where >90 % of the operator's own operated legs of the gap service
type report 0 booked are a reporting gap: pax set to NaN with pax_status='missing_period'.
Duplicates: no row is dropped. Several movement records can share a flight key (returns, re-operations);
movement_seq orders them and is_final_movement marks the last non-return record.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import time

import numpy as np
import pandas as pd

from pipelines import ledger
from pipelines._root import ROOT_DIR

SCHEMA_NAME = "ingest_schema_v1.json"

LEG_KEYS = ("date", "std", "atd", "ata", "sta", "sched_block", "delay", "block", "leg_status", "pax_booked",
            "pax_checked", "seat_config", "flt", "suff", "svc_type", "ac_owner", "reg", "ac", "ac_type_planned",
            "ac_type_assigned", "dep", "arr", "orig_arr", "dep_icao", "arr_icao", "flight_time", "taxi_out",
            "taxi_in", "sch_turn", "avail_turn", "int_dom", "base_flight", "cancel_reason", "cargo", "bags")
CREW_KEYS = ("crew_id", "base", "ac_type", "code", "valid_from", "valid_to")
CURFEW_KEYS = ("airport", "start_date", "end_date", "weekdays", "start_time", "end_time", "applies_dep",
               "applies_arr", "remark")
TOKEN_KEYS = ("early", "cancelled_prefix", "diverted", "return_codes", "int", "dom", "base", "own_operator",
              "gap_svc_type")
FILE_KEYS = ("legs_glob", "crew", "curfew", "costs", "csv_encoding", "date_format", "cost_line_regex",
             "cost_source_note")


class SchemaUnavailable(ValueError):
    """The confidential ingestion schema map is missing or incomplete."""


def schema_path() -> pathlib.Path:
    return ROOT_DIR / "config" / SCHEMA_NAME


def load_schema(path: pathlib.Path | None = None) -> dict:
    p = path or schema_path()
    try:
        s = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SchemaUnavailable(f"ingestion schema unavailable ({type(error).__name__})") from None
    need = {"legs": LEG_KEYS, "crew": CREW_KEYS, "curfew": CURFEW_KEYS, "tokens": TOKEN_KEYS, "files": FILE_KEYS}
    missing = {sec: sorted(set(keys) - set(s.get(sec, {}))) for sec, keys in need.items()}
    missing = {k: v for k, v in missing.items() if v}
    slots = s.get("delay_slots")
    if not isinstance(slots, list) or not slots or any(set(x) != {"code", "minutes", "sub", "remark"} for x in slots):
        missing["delay_slots"] = ["list of {code, minutes, sub, remark}"]
    if missing:
        raise SchemaUnavailable(f"ingestion schema incomplete: {missing}")
    return s


def rename_to_keys(df: pd.DataFrame, mapping: dict[str, str | list[str]], what: str) -> tuple[pd.DataFrame, dict]:
    """Rename raw headers to logical keys (column order kept); returns the frame and {key: raw header used}."""
    ren, used = {}, {}
    for key, raw in mapping.items():
        aliases = raw if isinstance(raw, list) else [raw]
        hit = next((a for a in aliases if a in df.columns), None)
        if hit is None:
            raise SchemaUnavailable(f"{what}: no column for logical key {key!r}")
        ren[hit], used[key] = key, hit
    clash = (set(ren.values()) & set(df.columns)) - set(ren)
    if clash:
        raise SchemaUnavailable(f"{what}: logical keys collide with unmapped raw columns: {sorted(clash)}")
    return df.rename(columns=ren), used


def sha256(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def hm(s: pd.Series) -> pd.Series:
    """'H:MM' / '-H:MM' -> float minutes; anything else -> NaN."""
    p = s.fillna("").astype(str).str.extract(r"^(-?)(\d+):(\d{2})$")
    v = p[1].astype(float) * 60 + p[2].astype(float)
    return v.where(p[0] != "-", -v)


def load_raw(raw: pathlib.Path, schema: dict, manifest: dict, legs_glob: str | None = None) -> pd.DataFrame:
    F, frames = schema["files"], []
    slot_map = {f"{k}{i}": v for i, x in enumerate(schema["delay_slots"], 1) for k, v in x.items()}
    files = sorted(raw.glob(legs_glob or F["legs_glob"]))
    if not files:
        raise SchemaUnavailable("no leg files matched")
    for f in files:
        t0 = time.perf_counter()
        d = pd.read_csv(f, dtype=str, encoding=F["csv_encoding"], encoding_errors="strict", keep_default_na=False,
                        na_values=[""])
        el = time.perf_counter() - t0
        n_cols = d.shape[1]
        d, used = rename_to_keys(d, {**schema["legs"], **slot_map}, f"leg file {f.name}")
        d["source_file"] = f.name
        d["source_row"] = np.arange(len(d), dtype=np.int64) + 2  # 1-based incl. header line
        manifest["raw_files"].append({"name": f.name, "bytes": f.stat().st_size, "sha256": sha256(f),
                                      "rows": len(d), "n_cols": n_cols, "read_s": round(el, 2),
                                      "delay_header_alias": used["delay"]})
        frames.append(d)
    base = set(frames[0].columns)
    for fr in frames[1:]:
        if set(fr.columns) != base:
            raise ValueError(f"schema differs after normalisation: {len(set(fr.columns) ^ base)} columns")
    return pd.concat(frames, ignore_index=True)


def canonical_legs(r: pd.DataFrame, schema: dict, manifest: dict) -> pd.DataFrame:
    T, q = schema["tokens"], {}
    date = pd.to_datetime(r["date"], format=schema["files"]["date_format"], errors="raise")
    std_c, atd_c, ata_c = hm(r["std"]), hm(r["atd"]), hm(r["ata"])
    sched_blk = hm(r["sched_block"])
    std = (date + pd.to_timedelta(std_c, unit="m")).dt.tz_localize("UTC")
    sta = std + pd.to_timedelta(sched_blk, unit="m")
    q["sta_clock_mismatch"] = int(((std_c + sched_blk) % 1440 != hm(r["sta"]) % 1440).sum())

    dfield = r["delay"].fillna("")
    dnum = hm(dfield)
    early_by = (std_c - atd_c) % 1440
    dep_delay = np.select(
        [dnum.notna() & (dnum < 720), dnum.notna() & (dnum >= 720), dfield.eq(T["early"]) & atd_c.notna()],
        [dnum, dnum - 1440, -early_by], default=np.nan)
    tres = np.select([dnum.notna() & (dnum < 720), dnum.notna() & (dnum >= 720), dfield.eq(T["early"])],
                     ["delay_field", "delay_field_mod1440_early", "early_field"], default="none")
    near = ((atd_c - std_c + 720) % 1440) - 720
    fb = np.isnan(dep_delay) & atd_c.notna()
    dep_delay = np.where(fb, near, dep_delay)
    tres = np.where(fb, "nearest_fallback", tres)
    atd = std + pd.to_timedelta(dep_delay, unit="m")
    blk = hm(r["block"])
    ata = atd + pd.to_timedelta(blk, unit="m")
    ata_near = sta + pd.to_timedelta(((ata_c - (sta.dt.hour * 60 + sta.dt.minute) + 720) % 1440) - 720, unit="m")
    ata = ata.where(blk.notna(), ata_near)
    q["time_resolution"] = pd.Series(tres).value_counts().to_dict()
    q["ata_from_block"] = int(blk.notna().sum())

    status = r["leg_status"].fillna("")
    rc = T["return_codes"]  # raw token -> canonical movement class
    conds = [status.str.startswith(T["cancelled_prefix"]), status.eq(T["diverted"])] + [status.eq(k) for k in rc]
    mclass = np.select(conds, ["cancelled", "diverted"] + list(rc.values()), default="operated")
    mclass = np.where((mclass == "operated") & status.ne(""), "other_status", mclass)

    pax = r["pax_booked"].str.split("/", expand=True).apply(pd.to_numeric, errors="coerce")
    chk = r["pax_checked"].str.split("/", expand=True).apply(pd.to_numeric, errors="coerce")
    q["pax_ab_nonzero"] = int(((pax[0] > 0) | (pax[1] > 0)).sum())
    booked, checked = pax.sum(axis=1, min_count=1), chk.sum(axis=1, min_count=1)
    seats = (r["seat_config"].fillna("").str.split(" ", expand=True).apply(pd.to_numeric, errors="coerce")
             .sum(axis=1, min_count=1))

    out = pd.DataFrame({
        "record_id": r.source_file.str.replace(".csv", "", regex=False) + ":" + r.source_row.astype(str),
        "source_file": r.source_file, "source_row": r.source_row,
        "date": date.dt.date, "flt": r["flt"].str.strip(), "suff": r["suff"].fillna("").str.strip(),
        "svc_type": r["svc_type"].fillna("").str.strip(), "leg_status_raw": status, "movement_class": mclass,
        "ac_owner": r["ac_owner"].fillna(""), "reg": r["reg"], "ac": r["ac"], "ac_type_planned": r["ac_type_planned"],
        "ac_type_assigned": r["ac_type_assigned"],
        "dep": r["dep"].str[:3], "dep_terminal": r["dep"].str.extract(r"-(\w+)$")[0],
        "arr": r["arr"].str[:3], "arr_terminal": r["arr"].str.extract(r"-(\w+)$")[0],
        "orig_arr": r["orig_arr"].fillna("").str[:3], "dep_icao": r["dep_icao"], "arr_icao": r["arr_icao"],
        "std_utc": std, "sta_utc": sta, "atd_utc": atd.where(atd_c.notna()), "ata_utc": ata.where(ata_c.notna()),
        "sched_block_min": sched_blk, "dep_delay_min": pd.Series(dep_delay).where(atd_c.notna()),
        "arr_delay_min": ((ata - sta).dt.total_seconds() / 60).where(ata_c.notna()), "time_resolution": tres,
        "block_min": blk, "flight_min": hm(r["flight_time"]), "taxi_out_min": hm(r["taxi_out"]),
        "taxi_in_min": hm(r["taxi_in"]),
        "sch_turn_min": pd.to_numeric(r["sch_turn"], errors="coerce"),
        "avail_turn_min": pd.to_numeric(r["avail_turn"], errors="coerce"),
        "pax_booked": booked, "pax_checked": checked, "seats": seats,
        "is_int": r["int_dom"].map({T["int"]: True, T["dom"]: False}), "is_base_flight": r["base_flight"].eq(T["base"]),
        "cancel_reason": r["cancel_reason"].fillna(""), "reason_family": r["cancel_reason"].fillna("").str[:1],
        "cargo": pd.to_numeric(r["cargo"], errors="coerce"), "bags": pd.to_numeric(r["bags"], errors="coerce"),
    })
    for c in ("sch_turn_min", "avail_turn_min"):
        bad = ~out[c].between(-1440, 2880)
        q[f"{c}_implausible_to_nan"] = int((bad & out[c].notna()).sum())
        out.loc[bad, c] = np.nan

    # pax reporting gap: daily share of zero booked among the operator's own operated legs of the gap service type
    m = (out.movement_class == "operated") & (out.ac_owner == T["own_operator"]) & (out.svc_type == T["gap_svc_type"])
    zshare = out[m].assign(z=out.pax_booked.eq(0)).groupby("date").z.mean()
    gap_days = sorted(zshare[zshare > 0.9].index)
    q["pax_gap_days"] = [str(gap_days[0]), str(gap_days[-1]), len(gap_days)] if gap_days else []
    in_gap = out.date.isin(set(gap_days))
    out["pax_status"] = np.select([in_gap, out.pax_booked.isna(), out.pax_booked.eq(0)],
                                  ["missing_period", "missing", "zero"], default="reported")
    out.loc[in_gap, ["pax_booked", "pax_checked"]] = np.nan
    out["load_factor"] = out.pax_booked / out.seats
    q["booked_gt_seats"] = int((out.pax_booked > out.seats).sum())

    # movement ordering within a flight key
    key = ["date", "flt", "suff", "dep"]
    out["flight_key"] = out.date.astype(str) + "|" + out.flt + "|" + out.suff + "|" + out.dep
    out = out.sort_values(key + ["atd_utc"], na_position="last").reset_index(drop=True)
    out["movement_seq"] = out.groupby("flight_key").cumcount()
    out["n_movements"] = out.groupby("flight_key").flight_key.transform("size")
    nonret = ~out.movement_class.str.startswith("return")
    last_nonret = out[nonret].groupby("flight_key").movement_seq.transform("max")
    out["is_final_movement"] = False
    out.loc[last_nonret.index, "is_final_movement"] = out.loc[last_nonret.index, "movement_seq"] == last_nonret
    q["flight_keys_multi_record"] = int((out.groupby("flight_key").size() > 1).sum())
    q["identical_raw_rows_across_files"] = int(r.drop(columns=["source_file", "source_row"]).duplicated().sum())
    manifest["legs_quality"] = q
    return out


def delays_long(r: pd.DataFrame, n_slots: int) -> pd.DataFrame:
    rid = r.source_file.str.replace(".csv", "", regex=False) + ":" + r.source_row.astype(str)
    parts = []
    for i in range(1, n_slots + 1):
        x = pd.DataFrame({"record_id": rid, "slot": i, "code": r[f"code{i}"], "sub": r[f"sub{i}"],
                          "minutes": hm(r[f"minutes{i}"]), "remark": r[f"remark{i}"]})
        parts.append(x[x.code.notna()])
    return pd.concat(parts, ignore_index=True)


def crew_quals(path: pathlib.Path, schema: dict, manifest: dict) -> pd.DataFrame:
    c, _ = rename_to_keys(pd.read_excel(path), schema["crew"], "crew file")
    for col in ("base", "code", "ac_type"):
        c[col] = c[col].astype(str).str.strip()
    n0 = len(c)
    c = c.drop_duplicates()
    manifest["crew_quality"] = {"rows": n0, "exact_duplicates_removed": n0 - len(c), "crew_ids": int(c.crew_id.nunique()),
                                "types": c.ac_type.value_counts().to_dict(), "codes": c.code.value_counts().to_dict()}
    return c


def curfews(path: pathlib.Path, schema: dict, manifest: dict) -> pd.DataFrame:
    cf, _ = rename_to_keys(pd.read_excel(path), schema["curfew"], "curfew file")

    def parse(v, swap):
        if isinstance(v, str):
            return pd.to_datetime(v.strip(), format="%d/%m/%Y")
        t = pd.Timestamp(v)
        return pd.Timestamp(t.year, t.day, t.month) if swap and t.day <= 12 else t

    rows = []
    for _, r in cf.iterrows():
        good = {}
        for sw in (False, True):
            if sw and isinstance(r.start_date, str) and isinstance(r.end_date, str):
                continue
            try:
                s, e = parse(r.start_date, sw), parse(r.end_date, sw)
            except Exception:
                continue
            if s <= e and (s != e or str(s.isoweekday()) in str(r.weekdays)):
                good.setdefault((s, e), sw)
        if len(good) == 1:
            (s, e), sw = next(iter(good.items()))
            res = "swapped" if sw else "as_is"
        else:
            s = e = pd.NaT
            res = "ambiguous" if good else "infeasible"
        rows.append({"airport": str(r.airport).strip(), "start_date": s, "end_date": e,
                     "weekdays": "".join(sorted(str(r.weekdays))), "start_time": str(r.start_time),
                     "end_time": str(r.end_time), "applies_dep": bool(r.applies_dep), "applies_arr": bool(r.applies_arr),
                     "remark": str(r.remark).strip(), "date_resolution": res,
                     "raw_start": str(r.start_date), "raw_end": str(r.end_date)})
    out = pd.DataFrame(rows)
    manifest["curfew_quality"] = {"rows": len(out), "resolution": out.date_resolution.value_counts().to_dict(),
                                  "time_zone": "UNCONFIRMED (assumed local airport time)"}
    return out


def costs(pdf: pathlib.Path, schema: dict, manifest: dict) -> list[dict]:
    import pypdf
    F = schema["files"]
    pat = re.compile(F["cost_line_regex"])  # groups: scope, label, value
    txt = "\n".join(p.extract_text() for p in pypdf.PdfReader(str(pdf)).pages)
    rows = []
    for line in txt.splitlines():
        m = pat.match(line.strip())
        if m:
            rows.append({"scope": m.group(1), "label": m.group(2).strip(), "value_raw": m.group(3),
                         "source": F["cost_source_note"], "category": "officially_specified",
                         "semantics": "UNVERIFIED: unit/currency/conditionality not stated in source"})
    manifest["costs"] = {"rows_parsed": len(rows)}
    return rows


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Build canonical tables from raw operator extracts.")
    ap.add_argument("raw_dir")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--version", default="v1")
    ap.add_argument("--legs-glob", default=None, help="override the leg-file pattern (e.g. one file for a parity check)")
    ap.add_argument("--legs-only", action="store_true", help="skip crew, curfew and cost sources")
    ap.add_argument("--schema", default=None)
    a = ap.parse_args(argv)
    raw, ver = pathlib.Path(a.raw_dir), a.version
    out = pathlib.Path(a.out_dir) if a.out_dir else ROOT_DIR / "data" / "canonical"
    sp = pathlib.Path(a.schema) if a.schema else schema_path()
    schema = load_schema(sp)
    F = schema["files"]
    out.mkdir(parents=True, exist_ok=True)
    manifest = {"version": ver, "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "raw_dir": str(raw),
                "code_version": ledger.code_version(), "schema_sha256": sha256(sp), "raw_files": []}
    t0 = time.perf_counter()
    r = load_raw(raw, schema, manifest, a.legs_glob)
    legs = canonical_legs(r, schema, manifest)
    dl = delays_long(r, len(schema["delay_slots"]))
    legs.to_parquet(out / f"legs_{ver}.parquet", index=False)
    dl.to_parquet(out / f"delays_{ver}.parquet", index=False)
    if not a.legs_only:
        crew_quals(raw / F["crew"], schema, manifest).to_parquet(out / f"crew_quals_{ver}.parquet", index=False)
        curfews(raw / F["curfew"], schema, manifest).to_parquet(out / f"curfews_{ver}.parquet", index=False)
        c = costs(raw / F["costs"], schema, manifest)
        (out / f"costs_{ver}.json").write_text(json.dumps(c, indent=1), encoding="utf-8")
        for extra in (F["crew"], F["curfew"], F["costs"]):
            p = raw / extra
            manifest["raw_files"].append({"name": extra, "bytes": p.stat().st_size, "sha256": sha256(p)})
    manifest["rows"] = {"raw": len(r), "legs": len(legs), "delays": len(dl)}
    manifest["build_s"] = round(time.perf_counter() - t0, 1)
    (out / f"manifest_{ver}.json").write_text(json.dumps(manifest, indent=1, default=str), encoding="utf-8")
    ledger.append("data", {"title": f"Data foundation {ver} built", "status": "built", "category": "directly_observed",
                           "dataset_version": ver, "code_version": manifest["code_version"], "artifacts": [str(out)],
                           "manifest": str(out / f"manifest_{ver}.json"),
                           "reproduce": f"python -m pipelines.ingest <RAW_DIR> --version {ver}"})
    print(json.dumps({k: v for k, v in manifest.items() if k != "raw_files"}, indent=1, default=str))


if __name__ == "__main__":
    main()
