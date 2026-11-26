"""Evaluation summary recomputation: counts, pooled reduction and explicit comparator direction (generic fixtures)."""
from pipelines.eval_summary import check, summarise


def case(opt, freq, unit="LEG", k=3, kind="event", impact=None, status="OK"):
    return {"status": status, "optimum": opt, "freq": freq, "unit_type": unit, "K": k, "kind": kind, "ms": 10.0,
            "recompute_ok": True, "impact": impact}


def side(total, cont, routes, share):
    return {"total_delta_positive_dep_delay": total, "delta_continuing": cont, "routes_left_without_service": routes,
            "share_of_route_frequency_removed": share, "new_continuity_warnings": 0, "delay_removed_with_cancelled": -total}


def test_counts_pooled_and_direction():
    imp = {"optimizer": side(-10, 0, 0, 0.25), "freq": side(-20, 0, 1, 0.5)}
    cases = [case(50, 100, impact=imp), case(100, 100), case(None, None, status="INFEASIBLE")]
    cases[2]["reason"] = "INFEASIBLE_TARGET"
    s = summarise(cases)
    assert (s["ok"], s["optimizer_lower_cost"], s["equal_cost"], s["optimizer_higher_cost"]) == (2, 1, 1, 0)
    assert s["pooled_reduction_all_ok"] == 0.25 and s["pooled_reduction_when_lower"] == 0.5
    p = s["impact"]["paired_distinct_cost"]
    # lower is better: freq removed more total delay (-20 < -10); optimizer left fewer routes without service
    assert p["total_delta_positive_dep_delay"] == {"optimizer_better": 0, "freq_better": 1, "equal": 0}
    assert p["routes_left_without_service"] == {"optimizer_better": 1, "freq_better": 0, "equal": 0}
    assert check(s, {"ok": 2, "optimizer_lower": 1, "share_lower": 0.5}) == []
    assert check(s, {"optimizer_lower": 2}) != []
