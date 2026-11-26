"""Cost-parameter registry and named cost interpretations.

Values are never hard-coded here. At runtime the registry is loaded from the confidential canonical cost file
(`<root>/data/canonical/costs_v1.json`, rows of {label, value_raw, scope, ...}). Code refers to parameters only through
NEUTRAL TERM KEYS (e.g. `cancel_dom`); the mapping from each key to the airline's source label lives in a separate,
confidential term map (`<root>/data/canonical/cost_terms_v1.json`, {"terms": {key: source label}}). Neither file is
part of this repository. A missing or incomplete term map makes the registry unavailable (fail closed).

Every parameter's semantics (unit, currency, conditionality) is UNVERIFIED in the source, so every objective built
from it is in "solver_units_unverified" and is never presented as currency or realised savings.

An *interpretation* is an explicit, versioned mapping from term keys to objective terms. Registry parameters not used
by an interpretation are reported as unused (never silently dropped). Interpretation choices that the source does not
fix (e.g. when the delay base cost triggers) are named variants so their effect can be measured.
"""
from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from aeronexus_core.contracts.types import SemanticStatus
from aeronexus_core.forecast.registry import confidential_root

# Neutral term keys -> generic meaning (documentation only; the source label is confidential configuration).
TERM_KEYS: dict[str, str] = {
    "cancel_dom": "base cancellation cost, domestic leg",
    "cancel_int": "base cancellation cost, international leg",
    "freq_on": "frequent-route cancellation reduction enabled (bool)",
    "freq_red_pct": "frequent-route reduction, percent per remaining alternative leg",
    "freq_max_pct": "frequent-route reduction, maximum percent",
    "full_booked": "cancellation cost for a fully booked leg (scaled by load factor)",
    "ccn_cost": "cancel-close-to-now cost",
    "ccn_period_min": "cancel-close-to-now period (minutes)",
    "delay_pm_dom": "delay cost per minute, domestic",
    "delay_pm_int": "delay cost per minute, international",
    "delay_base": "base cost for delaying a leg",
    "otp_break": "on-time-performance break cost",
    "otp_thr_min": "on-time-performance delay threshold (minutes)",
    "otp_svc": "service types counted for on-time performance",
    "otp_stations": "stations counted for on-time performance",
    "max_delay_min": "maximum allowed delay (minutes)",
}
TERM_MAP_NAME = "cost_terms_v1.json"


class CostConfigUnavailable(ValueError):
    """The confidential cost file or its term map is missing or incomplete."""


def norm_label(s: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", s).lower().split())


def parse_value(raw: str) -> float | bool | str:
    t = str(raw).strip()
    if t.upper() in ("TRUE", "FALSE"):
        return t.upper() == "TRUE"
    if ":" in t:  # H:MM or HH:MM:SS -> minutes
        try:
            parts = [float(p) for p in t.split(":")]
        except ValueError:
            return t
        return parts[0] * 60 + parts[1] + (parts[2] / 60 if len(parts) > 2 else 0.0)
    try:
        return float(t)
    except ValueError:
        return t


@dataclass(frozen=True)
class Param:
    term_id: str  # P01..Pnn in source-file order
    label: str
    value: float | bool | str
    raw: str
    scope: str
    semantics: str


def _params(rows: list[dict]) -> dict[str, Param]:
    return {norm_label(r["label"]): Param(f"P{i:02d}", r["label"], parse_value(r["value_raw"]), str(r["value_raw"]),
                                         r.get("scope", ""), r.get("semantics", "")) for i, r in enumerate(rows, 1)}


def _resolve_terms(params: dict[str, Param], term_map: dict[str, str]) -> dict[str, str]:
    """term key -> normalised source label; every TERM_KEY must resolve to a registry row."""
    missing = sorted(k for k in TERM_KEYS if k not in term_map)
    unresolved = sorted(k for k, lab in term_map.items() if k in TERM_KEYS and norm_label(lab) not in params)
    if missing or unresolved:
        raise CostConfigUnavailable(f"cost term map incomplete: missing={missing} unresolved={unresolved}")
    return {k: norm_label(term_map[k]) for k in TERM_KEYS}


@dataclass
class CostRegistry:
    params: dict[str, Param]  # normalised source label -> Param
    digest: str  # sha256 prefix of the cost file (unchanged by the term map)
    source: str
    terms: dict[str, str] = field(default_factory=dict)  # neutral term key -> normalised source label

    @classmethod
    def load(cls, path: str | Path | None = None, term_map_path: str | Path | None = None) -> CostRegistry:
        p = Path(path) if path else confidential_root() / "data" / "canonical" / "costs_v1.json"
        m = Path(term_map_path) if term_map_path else p.with_name(TERM_MAP_NAME)
        try:
            text = p.read_text(encoding="utf-8")
            term_map = json.loads(m.read_text(encoding="utf-8"))["terms"]
        except (OSError, KeyError, ValueError) as error:
            raise CostConfigUnavailable(f"cost configuration unavailable ({type(error).__name__})") from None
        params = _params(json.loads(text))
        return cls(params, hashlib.sha256(text.encode()).hexdigest()[:16], p.name, _resolve_terms(params, term_map))

    @classmethod
    def from_rows(cls, rows: list[dict], source: str = "inline",
                  term_map: dict[str, str] | None = None) -> CostRegistry:
        """Build from in-memory rows. Without a term map, row labels are the term keys themselves (test fixtures)."""
        text = json.dumps(rows, sort_keys=True)
        params = _params(rows)
        return cls(params, hashlib.sha256(text.encode()).hexdigest()[:16], source,
                   _resolve_terms(params, term_map if term_map is not None else {k: k for k in TERM_KEYS}))

    def get(self, key: str) -> Param:
        if key not in self.terms:
            raise KeyError(f"unknown cost term key: {key!r}")
        return self.params[self.terms[key]]

    def __len__(self) -> int:
        return len(self.params)


# ---------------------------------------------------------------------------------------------------- interpretations
@dataclass
class Interpretation:
    interpretation_id: str
    description: str
    values: dict[str, float | bool | str]  # term key -> value
    term_ids: dict[str, str]  # term key -> registry id (P..)
    variant: dict[str, object] = field(default_factory=dict)
    used_terms: list[str] = field(default_factory=list)
    status: SemanticStatus = SemanticStatus.CONFIGURED_INTERPRETATION

    def unused_terms(self, reg: CostRegistry) -> list[str]:
        used = {reg.terms[k] for k in self.used_terms}
        return sorted(p.term_id for k, p in reg.params.items() if k not in used)

    def digest(self) -> str:
        return hashlib.sha256(json.dumps([self.interpretation_id, self.values, self.variant], sort_keys=True,
                                         default=str).encode()).hexdigest()[:16]


O1_TERMS = ("cancel_dom", "cancel_int", "freq_on", "freq_red_pct", "freq_max_pct", "full_booked", "ccn_cost",
            "ccn_period_min")
DLY_TERMS = O1_TERMS + ("delay_pm_dom", "delay_pm_int", "delay_base", "otp_break", "otp_thr_min", "otp_svc",
                        "otp_stations", "max_delay_min")

INTERPRETATIONS = {
    "o1_cancel_family_v1": (
        "Cancellation family only: per route r with f scheduled legs of which n are cancelled, "
        "n*base*(1-min(MAX, RED*(f-n))) + FULL*sum(load factor of cancelled legs) [+ optional cancel-close-to-now]",
        O1_TERMS, {"cancel_close_to_now": False}),
    "experimental_delay_cancel_v1": (
        "Cancellation family + delay terms: per operated leg, base_if_triggered + per_minute*max(0,delay) "
        "+ OTP break if delay>threshold at an OTP station/service type. Delay-vs-cancel trade-off is NOT authoritative.",
        DLY_TERMS, {"cancel_close_to_now": False, "delay_base_trigger": "gt_otp_threshold"}),
}
DELAY_BASE_TRIGGERS = ("gt_otp_threshold", "gt0", "off")


def interpretation(reg: CostRegistry, iid: str, **variant) -> Interpretation:
    if iid not in INTERPRETATIONS:
        raise KeyError(f"unknown cost interpretation {iid!r}")
    desc, keys, default = INTERPRETATIONS[iid]
    unknown = set(variant) - set(default)
    if unknown:
        raise ValueError(f"unknown variant keys for {iid}: {sorted(unknown)}")
    v = {**default, **variant}
    if "delay_base_trigger" in v and v["delay_base_trigger"] not in DELAY_BASE_TRIGGERS:
        raise ValueError(f"delay_base_trigger must be one of {DELAY_BASE_TRIGGERS}")
    vals, ids = {}, {}
    for k in keys:
        p = reg.get(k)
        vals[k], ids[k] = p.value, p.term_id
    return Interpretation(iid, desc, vals, ids, v, list(keys))
