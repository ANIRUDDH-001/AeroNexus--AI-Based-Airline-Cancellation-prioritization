"""AeroNexus core <-> product integration contract (executable).

This module is the single source of truth for every structure that crosses the boundary between the core
(forecasting, simulation, constraints, optimisation, verification) and the product layers (data access, API, UI).
`aeronexus_core.contracts.export` renders it to JSON Schema (`acceptance_contract.json`).

Conventions (normative, see CONTRACT.md):
* Every timestamp is a timezone-aware UTC datetime; JSON form is ISO-8601 with a `Z` suffix.
* `ops_date` is the IndiGo operating day = calendar date of the scheduled departure in IST (Asia/Kolkata).
* Every delay is a SIGNED float in minutes (negative = early). Never clipped at 0 inside the core.
* `leg_id` is opaque, unique inside a snapshot, and stable for a given `data_version` (canonical `record_id`).
* No value in this module is IndiGo data. Cost parameters, fitted constants and model files are loaded at run
  time from the confidential root; they never appear in code.
"""
from __future__ import annotations

from datetime import UTC, date, datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CONTRACT_VERSION = "1.0.7"


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _utc(v: datetime | None) -> datetime | None:
    if v is None:
        return v
    if v.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware (UTC)")
    return v.astimezone(UTC)


# ============================================================================ enums


class LegStatus(str, Enum):
    SCHEDULED = "SCHEDULED"  # not departed as of snapshot
    DEPARTED = "DEPARTED"  # actual off-block known, arrival not yet known
    ARRIVED = "ARRIVED"  # actual arrival known
    CANCELLED = "CANCELLED"  # cancelled before snapshot


class TailProvenance(str, Enum):
    ACTUAL_KNOWN = "ACTUAL_KNOWN"  # aircraft observed / assigned by operations at or before as_of
    PLANNED_PUBLISHED = "PLANNED_PUBLISHED"  # from an IndiGo planned-rotation feed (J#1, not yet available)
    INFERRED = "INFERRED"  # reconstructed by the core (R2); carries confidence and candidates
    UNASSIGNED = "UNASSIGNED"  # unknown; no tail-chain features may be used


class Horizon(str, Enum):
    H0 = "H0"  # schedule-only: published schedule + strictly earlier history (day-shifted 28 d windows)
    H1 = "H1"  # incoming aircraft's ACTUAL arrival known (previous leg ATA <= as_of) and same tail known
    H1R = "H1R"  # incoming arrival PREDICTED by recursion from the last observed anchor (depth >= 1)
    H2 = "H2"  # own actual departure known; arrival forecast only


class Confidence(str, Enum):
    """Configured evidence-availability label (which model/history/tail evidence the value rests on). It is NOT a
    calibrated probability and NOT conditional on the current disruption state; see LegForecast.limitations."""
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    ABSTAIN = "ABSTAIN"


class FeatureAvailability(str, Enum):
    OBSERVED = "OBSERVED"  # realised and timestamped <= as_of
    SCHEDULED = "SCHEDULED"  # from the published schedule
    HISTORICAL = "HISTORICAL"  # trailing statistics computed strictly before ops_date
    PREDICTED = "PREDICTED"  # produced by a core forecast (recursion)
    INFERRED = "INFERRED"  # depends on an inferred tail assignment
    MISSING = "MISSING"


class ConstraintStatus(str, Enum):
    SATISFIED = "SATISFIED"
    VIOLATED = "VIOLATED"
    UNKNOWN = "UNKNOWN"  # data needed to decide is not available -> never counted as satisfied
    NOT_APPLICABLE = "NOT_APPLICABLE"


class ConstraintBasis(str, Enum):
    CONFIRMED_RULE = "CONFIRMED_RULE"  # confirmed by IndiGo as an operational / regulatory rule
    CONFIGURED_POLICY = "CONFIGURED_POLICY"  # a controller/config policy; not a confirmed hard rule
    EMPIRICAL = "EMPIRICAL"  # statistical regularity in historical data; never a hard constraint
    STRUCTURAL = "STRUCTURAL"  # logical integrity (aircraft continuity, no duplicate action)
    NONE = "NONE"


class CapabilityStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    PARTIAL = "PARTIAL"
    UNAVAILABLE = "UNAVAILABLE"


class SemanticStatus(str, Enum):
    CONFIRMED = "CONFIRMED"
    CONFIGURED_INTERPRETATION = "CONFIGURED_INTERPRETATION"
    EMPIRICAL_ESTIMATE = "EMPIRICAL_ESTIMATE"
    UNSUPPORTED = "UNSUPPORTED"
    MISSING_DEPENDENCY = "MISSING_DEPENDENCY"


class ResponseStatus(str, Enum):
    OK = "OK"  # verified result within supported constraints
    ABSTAIN = "ABSTAIN"  # structured, justified non-recommendation
    INFEASIBLE = "INFEASIBLE"  # the request cannot be satisfied (e.g. cut target > eligible units)
    INVALID_REQUEST = "INVALID_REQUEST"
    FAILED_VERIFICATION = "FAILED_VERIFICATION"  # never returned as a valid recommendation
    ERROR = "ERROR"


class ErrorCode(str, Enum):
    INVALID_INPUT = "INVALID_INPUT"
    LEAKAGE_DETECTED = "LEAKAGE_DETECTED"  # an actual time later than as_of was supplied
    UNKNOWN_ENTITY = "UNKNOWN_ENTITY"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    CONTRADICTORY_RESTRICTIONS = "CONTRADICTORY_RESTRICTIONS"
    INFEASIBLE_TARGET = "INFEASIBLE_TARGET"
    EMPTY_CANDIDATES = "EMPTY_CANDIDATES"
    UNSUPPORTED_ACTION = "UNSUPPORTED_ACTION"
    TIMEOUT = "TIMEOUT"
    INTERNAL = "INTERNAL"


class ActionType(str, Enum):
    CANCEL_LEG = "CANCEL_LEG"
    CANCEL_CYCLE = "CANCEL_CYCLE"  # out-and-back pair (pairing is an approximation, see CycleUnit.pairing)
    HOLD = "HOLD"  # controller-imposed departure delay (minutes) on a leg
    SWAP_TAILS = "SWAP_TAILS"  # exchange downstream rotations of two tails at a station


# ============================================================================ provenance / audit


class Provenance(_M):
    core_version: str
    contract_version: str = CONTRACT_VERSION
    data_version: str | None = None
    snapshot_id: str | None = None
    snapshot_hash: str | None = None
    model_versions: dict[str, str] = Field(default_factory=dict)  # model_id -> fingerprint (sha256[:16])
    feature_schema_versions: dict[str, str] = Field(default_factory=dict)
    calibration_version: str | None = None
    cost_interpretation_id: str | None = None
    cost_registry_hash: str | None = None
    config_hash: str | None = None
    seed: int | None = None
    generated_at_utc: datetime

    _v = field_validator("generated_at_utc")(_utc)


class AuditRecord(_M):
    request_id: str
    operation: str
    provenance: Provenance
    inputs_digest: str  # sha256 of the canonical JSON of the request
    outputs_digest: str | None = None
    wall_ms: float
    notes: list[str] = Field(default_factory=list)


class CoreError(_M):
    code: ErrorCode
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class Abstention(_M):
    reason_code: str  # MISSING_CAPABILITY | UNCERTAIN_RECONSTRUCTION | COST_SEMANTICS_UNCONFIRMED | NO_IMPROVEMENT | ...
    message: str
    missing_capabilities: list[str] = Field(default_factory=list)
    details: dict[str, Any] = Field(default_factory=dict)


# ============================================================================ snapshot (input)


class LegState(_M):
    """One scheduled leg as known at the snapshot's `as_of_utc` (decision-time view)."""

    leg_id: str
    flight_number: str
    ops_date: date
    origin: str = Field(min_length=3, max_length=4)
    destination: str = Field(min_length=3, max_length=4)
    std_utc: datetime
    sta_utc: datetime
    is_international: bool = False
    wet_lease: bool | None = None  # aircraft owner != operating carrier (model feature); None = unknown
    service_type: str | None = None
    aircraft_type: str | None = None  # assigned type as known at as_of
    status: LegStatus = LegStatus.SCHEDULED
    atd_utc: datetime | None = None  # only if <= as_of
    ata_utc: datetime | None = None  # only if <= as_of
    tail_id: str | None = None
    tail_provenance: TailProvenance = TailProvenance.UNASSIGNED
    tail_confidence: float | None = Field(default=None, ge=0, le=1)
    tail_candidates: list[str] = Field(default_factory=list)
    seats: int | None = Field(default=None, ge=0)
    pax_booked: int | None = Field(default=None, ge=0)  # snapshot timing of bookings is undocumented
    timestamp_quality: str | None = None  # chain-consistency class (QA only, never a feature)
    attributes: dict[str, Any] = Field(default_factory=dict)

    _v = field_validator("std_utc", "sta_utc", "atd_utc", "ata_utc")(_utc)

    @model_validator(mode="after")
    def _check(self) -> LegState:
        # origin == destination is ALLOWED (v1.0.4): real operated same-station movements occupy the tail and must stay
        # in rotations; they are never cancellation candidates (allocation.units).
        if self.sta_utc <= self.std_utc:
            raise ValueError(f"{self.leg_id}: sta_utc must be after std_utc")
        if self.status == LegStatus.ARRIVED and (self.ata_utc is None or self.atd_utc is None):
            raise ValueError(f"{self.leg_id}: ARRIVED requires atd_utc and ata_utc")
        if self.status == LegStatus.DEPARTED and (self.atd_utc is None or self.ata_utc is not None):
            raise ValueError(f"{self.leg_id}: DEPARTED requires atd_utc and no ata_utc")
        if self.status in (LegStatus.SCHEDULED, LegStatus.CANCELLED) and (self.atd_utc or self.ata_utc):
            raise ValueError(f"{self.leg_id}: {self.status.value} leg cannot carry actual times")
        if self.tail_provenance == TailProvenance.UNASSIGNED and self.tail_id is not None:
            raise ValueError(f"{self.leg_id}: tail_id given with provenance UNASSIGNED")
        if self.tail_provenance != TailProvenance.UNASSIGNED and self.tail_id is None:
            raise ValueError(f"{self.leg_id}: provenance {self.tail_provenance.value} requires tail_id")
        return self


class HistoryStatsRef(_M):
    """Identifies the trailing-history statistics used for H0 features (computed strictly before ops_date)."""

    window_days: int = 28
    end_exclusive: date  # = ops_date (day-shifted)
    stats_hash: str | None = None


class NetworkSnapshot(_M):
    snapshot_id: str
    as_of_utc: datetime
    ops_date: date
    data_version: str
    legs: list[LegState]
    history: HistoryStatsRef | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)

    _v = field_validator("as_of_utc")(_utc)

    @model_validator(mode="after")
    def _no_leakage(self) -> NetworkSnapshot:
        ids: set[str] = set()
        for leg in self.legs:
            if leg.leg_id in ids:
                raise ValueError(f"duplicate leg_id {leg.leg_id}")
            ids.add(leg.leg_id)
            for t in (leg.atd_utc, leg.ata_utc):
                if t is not None and t > self.as_of_utc:
                    raise ValueError(f"LEAKAGE_DETECTED: {leg.leg_id} actual time {t} > as_of {self.as_of_utc}")
        return self


# ============================================================================ forecasting


class Interval(_M):
    level: float = Field(gt=0, lt=1)  # nominal coverage, e.g. 0.8
    lower: float
    upper: float
    method: str  # e.g. "split_conformal_mondrian(depth,pred_bin)"
    calibration_version: str | None = None
    validated_coverage: float | None = None  # measured on a disjoint period (see calibration report)
    validated_period: str | None = None
    marginal_only: bool = True  # coverage is marginal per leg, NOT a joint/network guarantee
    valid: bool = True  # False -> do not use for decisions (e.g. group without enough calibration data)


class DelayDecomposition(_M):
    """Additive decomposition of a hybrid/physical departure-delay forecast (signed minutes).

    Identity (enforced by tests): total = inherited + baseline_offset + residual_correction.
    * inherited           = a * max(0, incoming_arrival_delay - (scheduled_turn - m))  (carried by the aircraft)
    * buffer_absorbed     = max(0, incoming_arrival_delay) - inherited / a   (absorbed by scheduled ground time; info)
    * baseline_offset     = c   (systematic offset of the physical rule)
    * residual_correction = ML correction (LightGBM residual) on top of the physical rule
    * primary             = total - inherited (the NEW, non-propagated part; it is never added again downstream)
    """

    total: float
    inherited: float
    buffer_absorbed: float
    baseline_offset: float
    residual_correction: float
    primary: float
    incoming_arrival_delay: float | None = None
    incoming_provenance: FeatureAvailability | None = None
    scheduled_turn_min: float | None = None


class FallbackInfo(_M):
    used: bool = False
    from_model: str | None = None
    to_model: str | None = None
    reason: str | None = None


class LegForecast(_M):
    leg_id: str
    as_of_utc: datetime
    horizon: Horizon
    recursion_depth: int = 0  # 0 = direct; k = predicted legs between the last observed anchor and this leg
    model_id: str
    model_version: str
    expected_dep_delay: float | None
    expected_arr_delay: float | None
    p_dep_delay_gt15: float | None = Field(default=None, ge=0, le=1)
    p_method: str | None = None
    # severe-delay probability P(dep delay > 60 min) from the calibrated residual distribution (1.0.6). Shown with its
    # measured reliability: p_gt60_valid False => NOT reliable for decisions (miscalibrated or not evaluated, E-CORE-09)
    p_dep_delay_gt60: float | None = Field(default=None, ge=0, le=1)
    p_gt60_valid: bool | None = None
    dep_interval: Interval | None = None
    arr_interval: Interval | None = None
    decomposition: DelayDecomposition | None = None
    feature_availability: dict[str, FeatureAvailability] = Field(default_factory=dict)
    fallback: FallbackInfo = Field(default_factory=FallbackInfo)
    confidence: Confidence
    valid: bool = True
    limitations: list[str] = Field(default_factory=list)

    _v = field_validator("as_of_utc")(_utc)


class ForecastRequest(_M):
    request_id: str
    snapshot: NetworkSnapshot
    leg_ids: list[str] | None = None  # None = every non-cancelled, not-yet-arrived leg
    max_recursion_depth: int = Field(default=6, ge=0, le=30)
    interval_level: float = Field(default=0.8, gt=0, lt=1)


class ForecastResponse(_M):
    status: ResponseStatus
    forecasts: list[LegForecast] = Field(default_factory=list)
    abstained: list[Abstention] = Field(default_factory=list)
    error: CoreError | None = None
    audit: AuditRecord | None = None


# ============================================================================ constraints / capabilities


class Capability(_M):
    capability_id: str  # crew_legality, pax_connections, maintenance, slots, curfew, min_turn_confirmed, ...
    status: CapabilityStatus
    reason: str
    data_dependency: str | None = None  # J-register id / data request


class ConstraintEvaluation(_M):
    constraint_id: str
    status: ConstraintStatus
    basis: ConstraintBasis
    detail: str = ""
    leg_ids: list[str] = Field(default_factory=list)


class FeasibilityScope(str, Enum):
    SUPPORTED_CONSTRAINTS_ONLY = "SUPPORTED_CONSTRAINTS_ONLY"  # never "operationally certified"
    INFEASIBLE_SUPPORTED = "INFEASIBLE_SUPPORTED"
    NOT_EVALUATED = "NOT_EVALUATED"


# ============================================================================ costs


class CostComponent(_M):
    term_id: str  # registry id (e.g. P21) or derived term name
    label: str
    value: float  # objective units (see Objective.units)
    semantic_status: SemanticStatus
    detail: dict[str, Any] = Field(default_factory=dict)


class Objective(_M):
    value: float
    units: Literal["solver_units_unverified"] = "solver_units_unverified"  # NEVER INR or realised savings
    interpretation_id: str
    components: list[CostComponent] = Field(default_factory=list)
    recomputed_value: float | None = None  # independent recomputation (verification layer)
    explanation: str = ""


# ============================================================================ cut-target allocation


class AllocationUnitType(str, Enum):
    CYCLE = "CYCLE"
    LEG = "LEG"


class CycleUnit(_M):
    unit_id: str
    leg_ids: list[str]  # [leg] for LEG units, [out, back] for CYCLE units
    anchor_station: str
    outstation: str
    direction: Literal["OUT", "BACK", "CYCLE"] = "CYCLE"
    is_international: bool
    load_factor_sum: float | None
    load_factor_filled: bool = False  # True if any load factor was imputed
    pairing: str | None = None  # e.g. "earliest_return_min_gap" (approximation, ~0.81 same-tail on operated pairs)


class CutAllocationRequest(_M):
    request_id: str
    snapshot: NetworkSnapshot
    station: str
    window_start_utc: datetime
    window_end_utc: datetime
    cut_target: int = Field(ge=0)  # K = number of ADDITIONAL units to cancel (already-cancelled legs excluded)
    unit_type: AllocationUnitType = AllocationUnitType.CYCLE
    eligible_unit_ids: list[str] | None = None  # None = all units built from the snapshot in the window
    mandatory_unit_ids: list[str] = Field(default_factory=list)
    excluded_unit_ids: list[str] = Field(default_factory=list)
    cost_interpretation_id: str = "o1_cancel_family_v1"
    n_alternatives: int = Field(default=3, ge=1, le=10)
    # "plans" (default, original requirement): exact k best DISTINCT PLANS with deterministic tie-break;
    # "values": k best distinct objective values; "allocations": k best distinct cut-count-per-group vectors.
    alternatives_mode: Literal["plans", "values", "allocations"] = "plans"
    # Tie-break among EQUAL-objective plans only (never overrides the objective). "unit_id": preference-free,
    # deterministic. "latest_departure_first": among ties prefer cancelling later departures (more notice) --
    # a configured policy preference, not a data-derived cost.
    tie_break: Literal["unit_id", "latest_departure_first"] = "unit_id"

    _v = field_validator("window_start_utc", "window_end_utc")(_utc)


class MarginalCost(_M):
    group: str  # outstation
    cut_count: int
    next_marginal_cost: float | None  # cost of cutting one more unit in this group (None = exhausted)
    last_marginal_cost: float | None  # cost saved by restoring the last cut unit of this group (None = none cut)


class AllocationPlan(_M):
    rank: int
    unit_ids: list[str]
    leg_ids: list[str]
    objective: Objective
    cuts_by_group: dict[str, int]
    ranking_scope: Literal["exact_k_best_restricted_formulation", "diverse_alternative_not_ranked"]
    tie_with_rank: int | None = None


class CutAllocationResponse(_M):
    status: ResponseStatus
    plans: list[AllocationPlan] = Field(default_factory=list)  # plans[0] = optimum of the stated formulation
    units: list[CycleUnit] = Field(default_factory=list)
    marginal_costs: list[MarginalCost] = Field(default_factory=list)
    comparator: dict[str, Any] = Field(default_factory=dict)  # heuristic baseline(s) and their objective
    constraints: list[ConstraintEvaluation] = Field(default_factory=list)
    capabilities: list[Capability] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    optimality_scope: str = ""
    validation: dict[str, Any] = Field(default_factory=dict)
    abstention: Abstention | None = None
    error: CoreError | None = None
    audit: AuditRecord | None = None


# ============================================================================ simulation / recovery


class Action(_M):
    action_type: ActionType
    leg_ids: list[str] = Field(default_factory=list)
    tail_ids: list[str] = Field(default_factory=list)
    station: str | None = None
    hold_minutes: float | None = None
    rationale: str = ""

    def key(self) -> str:
        legs = ",".join(sorted(self.leg_ids))
        tails = ",".join(sorted(self.tail_ids))
        return f"{self.action_type.value}|{legs}|{tails}|{self.hold_minutes}"


class LegOutcome(_M):
    leg_id: str
    tail_id: str | None
    operated: bool
    cancelled_by: Literal["ACTION", "SNAPSHOT", "NONE"] = "NONE"
    dep_delay: float | None
    arr_delay: float | None
    decomposition: DelayDecomposition | None = None
    warnings: list[str] = Field(default_factory=list)  # e.g. POLICY_MAX_DELAY_EXCEEDED (never an auto-cancel)


class ScenarioStats(_M):
    n_scenarios: int
    method: str
    total_delay_minutes: dict[str, float]  # mean, p10, p50, p90
    dependence_note: str = "per-leg residuals resampled independently; rotation coupling via propagation only"


class SimulationResult(_M):
    snapshot_id: str
    actions: list[Action]
    outcomes: list[LegOutcome]
    kpis: dict[str, float]
    scenario_stats: ScenarioStats | None = None
    warnings: list[str] = Field(default_factory=list)


class SearchStats(_M):
    depth_reached: int
    scenarios_per_evaluation: int
    candidates_generated: dict[str, int]
    candidates_rejected: dict[str, int]  # by reason
    evaluations_completed: int
    distinct_plans_evaluated: int
    wall_ms: float
    timed_out: bool
    budget_ms: float
    stage_ms: dict[str, float] = Field(default_factory=dict)  # 1.0.7 additive: wall time per search stage


class RecoveryRequest(_M):
    request_id: str
    snapshot: NetworkSnapshot
    stations: list[str] | None = None  # scope; None = whole network
    window_start_utc: datetime | None = None
    window_end_utc: datetime | None = None
    allowed_actions: list[ActionType] = Field(default_factory=lambda: [ActionType.CANCEL_CYCLE, ActionType.HOLD])
    mandatory_actions: list[Action] = Field(default_factory=list)
    excluded_leg_ids: list[str] = Field(default_factory=list)
    cost_interpretation_id: str = "experimental_delay_cancel_v1"
    n_scenarios: int = Field(default=4, ge=1, le=64)
    budget_ms: float = Field(default=5000, gt=0)
    max_plans: int = Field(default=3, ge=1, le=10)
    seed: int = 0

    _v = field_validator("window_start_utc", "window_end_utc")(_utc)


class VerificationCheck(_M):
    check_id: str
    passed: bool
    detail: str = ""


class VerificationReport(_M):
    passed: bool
    checks: list[VerificationCheck]
    feasibility_scope: FeasibilityScope
    unknown_constraints: list[str] = Field(default_factory=list)
    recomputed_objective: float | None = None


class RecoveryPlan(_M):
    rank: int
    actions: list[Action]
    objective: Objective
    baseline_objective: Objective  # "do nothing" under the same scenarios
    improvement: float
    scenario_stats: ScenarioStats | None = None
    constraints: list[ConstraintEvaluation] = Field(default_factory=list)
    verification: VerificationReport
    authoritative: bool = False  # True only when every cost term used is CONFIRMED
    explanation: str = ""


class RecoveryResponse(_M):
    status: ResponseStatus
    mode: Literal["EXPERIMENTAL_SUPPORTED_CONSTRAINTS"] = "EXPERIMENTAL_SUPPORTED_CONSTRAINTS"
    plans: list[RecoveryPlan] = Field(default_factory=list)
    capabilities: list[Capability] = Field(default_factory=list)
    search: SearchStats | None = None
    abstention: Abstention | None = None
    error: CoreError | None = None
    audit: AuditRecord | None = None


# ============================================================================ reconstruction


class TailAssignment(_M):
    leg_id: str
    provenance: TailProvenance
    tail_id: str | None
    confidence: float | None = Field(default=None, ge=0, le=1)
    candidates: list[tuple[str, float]] = Field(default_factory=list)  # (tail, posterior)
    abstained: bool = False
    method: str = ""


class ReconstructionResponse(_M):
    status: ResponseStatus
    assignments: list[TailAssignment] = Field(default_factory=list)
    confidence_threshold: float
    notes: list[str] = Field(default_factory=list)
    audit: AuditRecord | None = None


# ============================================================================ replay


class ReplayRequest(_M):
    request_id: str
    snapshot: NetworkSnapshot  # as_of defines what the forecast may use
    mode: Literal["DETERMINISTIC_PHYSICAL", "HYBRID_D3C"] = "HYBRID_D3C"


ALL_MODELS: list[type[BaseModel]] = [
    NetworkSnapshot, LegState, ForecastRequest, ForecastResponse, LegForecast, CutAllocationRequest,
    CutAllocationResponse, RecoveryRequest, RecoveryResponse, SimulationResult, ReconstructionResponse,
    ReplayRequest, CoreError, Abstention, Provenance, AuditRecord, Capability, ConstraintEvaluation,
]
