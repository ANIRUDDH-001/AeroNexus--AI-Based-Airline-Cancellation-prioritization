"""Recompute the cost-evaluation summary from the per-case records (reproducible, independent of the run script).

Run:  python -m pipelines.eval_summary <cases.json> [--check <stored_summary.json>] [--out <summary.json>]

Reads the case list written by pipelines.cost_eval (optionally reconciled). Every objective is configured
cancellation cost in solver units (solver_units_unverified): reported as counts and relative differences only,
never as money.

Paired impact comparisons name their direction explicitly. For every metric below a LOWER value is the better
outcome, so "optimizer_better" means the optimizer's value is strictly lower than frequency-first's:
  total_delta_positive_dep_delay    change in summed positive departure delay vs do-nothing (more negative = more removed)
  delta_continuing                  change in delay on flights that still operate (propagation effect)
  routes_left_without_service       routes whose remaining same-day frequency is zero
  share_of_route_frequency_removed  share of an affected route's same-day frequency that is cancelled
  new_continuity_warnings           rotation continuity warnings added by the plan
delay_removed_with_cancelled is the delay of flights that no longer operate (removal effect). It is reported as a
decomposition term next to delta_continuing, never as a benefit comparison.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

LOWER_IS_BETTER = ("total_delta_positive_dep_delay", "delta_continuing", "routes_left_without_service",
                   "share_of_route_frequency_removed", "new_continuity_warnings")
DECOMPOSITION = ("delay_removed_with_cancelled", "delta_continuing", "total_delta_positive_dep_delay")
TOL = 6e-4  # stored summaries round to 3-4 decimals


def q(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def lower(a: float, b: float) -> bool:
    return a < b - 1e-9 * max(1.0, abs(b))


def pooled(cases: list[dict]) -> float | None:
    if not cases:
        return None
    return sum(c["freq"] - c["optimum"] for c in cases) / sum(c["freq"] for c in cases)


def share_lower(cases: list[dict]) -> float:
    return round(sum(lower(c["optimum"], c["freq"]) for c in cases) / len(cases), 3)


def summarise(cases: list[dict]) -> dict:
    ok = [c for c in cases if c["status"] == "OK"]
    lo = [c for c in ok if lower(c["optimum"], c["freq"])]
    hi = [c for c in ok if lower(c["freq"], c["optimum"])]
    rel = [(c["freq"] - c["optimum"]) / c["freq"] for c in lo]
    strata: dict[str, list[dict]] = {}
    kinds: dict[str, list[dict]] = {}
    for c in ok:
        strata.setdefault(f"{c['unit_type']} K={c['K']}", []).append(c)
        kinds.setdefault(c["kind"], []).append(c)
    ms = [c["ms"] for c in ok if c.get("ms") is not None]  # reconciled re-runs may lack a timing
    ms_all = [c["ms"] for c in cases if c.get("ms") is not None]
    out = {
        "units": "solver_units_unverified (configured cancellation cost; not money)",
        "population": len(cases),
        "status": dict(Counter(c["status"] for c in cases)),
        "reasons": dict(Counter(c.get("reason") for c in cases if c["status"] != "OK")),
        "ok": len(ok), "optimizer_lower_cost": len(lo), "equal_cost": len(ok) - len(lo) - len(hi),
        "optimizer_higher_cost": len(hi), "share_lower": round(len(lo) / len(ok), 4),
        "pooled_reduction_all_ok": round(pooled(ok), 4), "pooled_reduction_when_lower": round(pooled(lo), 4),
        "rel_gap_when_lower": {k: round(q(rel, p), 3) for k, p in (("p25", .25), ("median", .5), ("p75", .75), ("max", 1))},
        "recompute_ok_all": all(c.get("recompute_ok") for c in ok),
        "allocation_ms_all_timed": {"n": len(ms_all), "median": round(q(ms_all, .5), 1), "p95": round(q(ms_all, .95), 1)},
        "allocation_ms_ok": {"n": len(ms), "median": round(q(ms, .5), 1), "p95": round(q(ms, .95), 1)},
        "by_unit_K": {k: {"n": len(v), "share_lower": share_lower(v), "pooled_reduction": round(pooled(v), 3)}
                      for k, v in sorted(strata.items())},
        "by_day_kind": {k: {"n": len(v), "share_lower": share_lower(v)} for k, v in sorted(kinds.items())},
    }
    imp = [c for c in ok if c.get("impact") and c["impact"].get("optimizer") and c["impact"].get("freq")]
    distinct = [c for c in imp if lower(c["optimum"], c["freq"])]
    paired = {}
    for m in LOWER_IS_BETTER:
        pairs = [(c["impact"]["optimizer"][m], c["impact"]["freq"][m]) for c in distinct]
        paired[m] = {"optimizer_better": sum(lower(a, b) for a, b in pairs),
                     "freq_better": sum(lower(b, a) for a, b in pairs),
                     "equal": sum(not lower(a, b) and not lower(b, a) for a, b in pairs)}
    sides = ("optimizer", "freq")
    out["impact"] = {
        "cases_distinct_cost": len(distinct), "cases_equal_cost": len(imp) - len(distinct),
        "direction": "lower is better for every paired metric; optimizer_better = optimizer value strictly lower",
        "paired_distinct_cost": paired,
        "decomposition_median": {s: {m: round(q([c["impact"][s][m] for c in distinct], .5), 2) for m in DECOMPOSITION}
                                 for s in sides},
        "median_share_of_route_frequency_removed": {
            s: round(q([c["impact"][s]["share_of_route_frequency_removed"] for c in distinct], .5), 3) for s in sides},
        "note": "Modelled expectations on a reconstructed network, not observed outcomes.",
    }
    return out


def _same(a, b) -> bool:
    if isinstance(b, float):
        return isinstance(a, int | float) and abs(a - b) <= TOL
    if isinstance(b, dict):
        return isinstance(a, dict) and all(_same(a.get(k), v) for k, v in b.items())
    return a == b


def check(new: dict, stored: dict) -> list[str]:
    """Differences against a stored summary on the headline fields (reported, never silently accepted)."""
    keymap = {"optimizer_lower": "optimizer_lower_cost", "equal": "equal_cost", "optimizer_higher": "optimizer_higher_cost"}
    fields = ("population", "status", "ok", "optimizer_lower", "equal", "optimizer_higher", "share_lower",
              "pooled_reduction_all_ok", "pooled_reduction_when_lower", "rel_gap_when_lower", "recompute_ok_all",
              "by_unit_K", "by_day_kind")
    return [f"{k}: recomputed={new.get(keymap.get(k, k))} stored={stored[k]}"
            for k in fields if k in stored and not _same(new.get(keymap.get(k, k)), stored[k])]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Recompute the cost-evaluation summary from per-case records.")
    ap.add_argument("cases")
    ap.add_argument("--check", default=None)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    s = summarise(json.loads(Path(a.cases).read_text(encoding="utf-8")))
    text = json.dumps(s, indent=1)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    print(text)
    if a.check:
        diffs = check(s, json.loads(Path(a.check).read_text(encoding="utf-8")))
        print("CHECK:", "matches stored summary" if not diffs else "\n  ".join(["DIFFERS", *diffs]))
        return 1 if diffs else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
