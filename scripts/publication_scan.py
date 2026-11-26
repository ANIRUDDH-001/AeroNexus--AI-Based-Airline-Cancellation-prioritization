"""Publication gate: scan files bound for the repository for confidential material, without printing it.

    python scripts/publication_scan.py <paths...>          # files or directories
    python scripts/publication_scan.py --staged            # every file in `git diff --cached`

Restricted terms are loaded at run time from the local confidential root (AERONEXUS_CONFIDENTIAL_ROOT), never stored
in the repository:
  cost         partner cost-parameter labels and distinctive values   data/canonical/costs_v1.json
  cost_term    confidential cost-term map labels                      data/canonical/cost_terms_v1.json
  raw_schema   raw source column headers and code tokens              config/ingest_schema_v1.json
  partner      partner-parameter values from the redaction register   review_package/local_unredacted/*.json (C2)
plus pattern checks that need no confidential input:
  flight_id    operator flight numbers / dataset leg ids / aircraft registrations
  secret       credential-looking assignments, private keys, tokens
  user_path    machine-specific user / Downloads / synced-folder paths
Output: path:line:category only. Exit 1 when anything is found. Aggregate metrics are allowed (team decision
2026-11-26); per-flight records, cost parameters and raw headers are not.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "packages" / "core"))

from aeronexus_core.paths import confidential_root  # noqa: E402

TEXT = {".py", ".md", ".json", ".jsonl", ".csv", ".txt", ".yaml", ".yml", ".toml", ".ts", ".tsx", ".mjs", ".js",
        ".html", ".ipynb", ".cfg", ".ini", ".sql", ""}
PATTERNS = {
    "flight_id": re.compile(r"\b6E[ -]?\d{2,4}\b|\bVT-[A-Z]{3}\b|\bQ\d{4,6} \d:\d{3,7}\b"),
    "secret": re.compile(r"(?i)(api[_-]?key|secret|token|password|passwd)\s*[:=]\s*['\"][^'\"\s]{12,}['\"]"
                         r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bsk-[A-Za-z0-9]{20,}\b"),
    "user_path": re.compile(r"(?i)[a-z]:[\\/]+users[\\/]+[^\\/\s'\"]+|/home/[a-z][^/\s]*/|[\\/]downloads[\\/]"
                            r"|onedrive_\d|google ?drive"),
}
MIN_TERM = 6  # shorter literal terms produce noise (e.g. single tokens such as "DEP")


def _strings(obj):
    """String VALUES (dict keys are our own canonical names, not source material)."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


def _number_variants(raw: str) -> set[str]:
    try:
        x = float(str(raw).replace(",", ""))
    except ValueError:
        return set()
    if x < 10000 or x != int(x):  # small or fractional values are not distinctive enough to scan for
        return set()
    n = int(x)
    return {str(n), f"{n:,}"}


def load_terms(root: Path) -> dict[str, set[str]]:
    terms: dict[str, set[str]] = {"cost": set(), "cost_term": set(), "raw_schema": set(), "partner": set()}

    def read(rel):
        p = root / rel
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None

    costs = read("data/canonical/costs_v1.json") or []
    for row in costs:
        if isinstance(row, dict):
            if len(str(row.get("label", ""))) >= MIN_TERM:
                terms["cost"].add(str(row["label"]))
            terms["cost"] |= _number_variants(row.get("value_raw", ""))
    ct = read("data/canonical/cost_terms_v1.json") or {}
    for s in _strings(ct.get("terms", {}) if isinstance(ct, dict) else ct):
        if len(s) >= MIN_TERM and " " in s:
            terms["cost_term"].add(s)
    sch = read("config/ingest_schema_v1.json") or {}
    for key in ("legs", "delay_slots", "crew", "curfew", "tokens"):
        for s in _strings(sch.get(key, {}) if isinstance(sch, dict) else {}):
            # distinctive raw headers only: generic single words (e.g. a plain "Airport") are not evidence of a leak
            if len(s) >= MIN_TERM and (any(c in s for c in " 0123456789/-._") or (s.isupper() and s.isalpha())):
                terms["raw_schema"].add(s)
    for p in (root / "review_package" / "local_unredacted").glob("redaction_values*.json"):
        for v in json.loads(p.read_text(encoding="utf-8")).values():
            if isinstance(v, dict) and v.get("cls") == "C2":
                val = str(v.get("value", ""))
                terms["partner"] |= _number_variants(val) or ({val} if len(val) >= MIN_TERM else set())
    return terms


def files_from(args) -> list[Path]:
    if args.staged:
        out = subprocess.run(["git", "-C", str(REPO), "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
                             capture_output=True, text=True, check=True).stdout.split()
        return [REPO / f for f in out]
    found = []
    for a in args.paths:
        p = Path(a)
        found += [q for q in p.rglob("*") if q.is_file()] if p.is_dir() else [p]
    return found


COST_CONTEXT = re.compile(r"(?i)cost|penalt|weight|param|base|value|charge|fee|=")


def scan(paths: list[Path], terms: dict[str, set[str]]) -> list[tuple[str, int, str]]:
    """Literal terms: raw headers match case-sensitively on word boundaries (our canonical snake_case names differ);
    labels case-insensitively; numbers only on a line that also talks about costs/parameters (bare numbers such as
    10000 are too common to be evidence on their own). A line containing `publication-scan: ignore` is skipped."""
    hits = []
    compiled = {}
    for cat, ts in terms.items():
        rx = []
        for t in sorted(ts):
            if t.replace(",", "").isdigit():
                rx.append((re.compile(rf"(?<![\d,.]){re.escape(t)}(?![\d,]|\.\d)"), True))
            elif cat == "raw_schema":
                rx.append((re.compile(rf"(?<![A-Za-z0-9_]){re.escape(t)}(?![A-Za-z0-9_])"), False))
            else:
                rx.append((re.compile(re.escape(t), re.I), False))
        compiled[cat] = rx
    for p in paths:
        if p.suffix.lower() not in TEXT or not p.is_file() or "node_modules" in p.parts or p.name == "desktop.ini":
            continue
        if p.resolve() == Path(__file__).resolve():
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if "publication-scan: ignore" in line:
                continue
            for cat, rx in PATTERNS.items():
                if rx.search(line):
                    hits.append((str(p), n, cat))
            for cat, rxs in compiled.items():
                for rx, numeric in rxs:
                    if rx.search(line) and (not numeric or COST_CONTEXT.search(line)):
                        hits.append((str(p), n, cat))
                        break
    return hits


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--staged", action="store_true")
    ap.add_argument("--allow", action="append", default=[], help="category to report but not fail on")
    a = ap.parse_args(argv)
    try:
        root = confidential_root()
        terms = load_terms(root)
    except (OSError, ValueError) as e:
        print(f"confidential root unavailable ({type(e).__name__}): pattern checks only", file=sys.stderr)
        terms = {}
    paths = files_from(a)
    hits = scan(paths, terms)
    for f, n, cat in hits:
        print(f"{f}:{n}:{cat}")
    fail = [h for h in hits if h[2] not in a.allow]
    print(f"scanned {len(paths)} file(s); {len(hits)} finding(s); terms loaded: "
          + ", ".join(f"{k}={len(v)}" for k, v in terms.items()), file=sys.stderr)
    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
