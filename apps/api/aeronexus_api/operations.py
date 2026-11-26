"""Loopback-only, versioned API for the historical real-data OCC."""

from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter, OrderedDict
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from math import isclose, isfinite
from re import fullmatch
from threading import Lock
from typing import Annotated, Any
from urllib.parse import urlsplit
from uuid import uuid4

from anyio import fail_after
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter
from starlette.requests import ClientDisconnect

from aeronexus_core.contracts.types import (
    CONTRACT_VERSION,
    Action,
    ActionType,
    Capability,
    CutAllocationRequest,
    CutAllocationResponse,
    ForecastRequest,
    ForecastResponse,
    LegStatus,
    NetworkSnapshot,
    ReconstructionResponse,
    RecoveryRequest,
    RecoveryResponse,
    SimulationResult,
    TailProvenance,
)
from aeronexus_core.network.simulate import CoreInputError
from aeronexus_data.store import (
    CANCELLATION_RULE,
    REPORTS,
    SCHEDULE_LIMIT,
    TIMESTAMP_LIMIT,
    CanonicalRevisionChanged,
    CanonicalStore,
    confidential_root,
    utc_start,
)
from aeronexus_data.views import KPI_LIMITS, minutes_between, observed_flight, overview, rotations

from .operations_core import CoreAdapter, CoreBusy, CoreUnavailable
from .operations_schemas import AllocationInput, DecisionInput, ForecastInput, RecoveryInput, Station

API = "/v1"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
MAX_BODY = 256 * 1024
BODY_DEADLINE_SECONDS = 5
SNAPSHOT_LIMITS = [SCHEDULE_LIMIT, CANCELLATION_RULE, TIMESTAMP_LIMIT,
                   "As-operated tails appear after visible departure. Published assignments and booking snapshots are unavailable."]
METHODS = ("forecast", "allocate_cuts", "reconstruct", "simulate", "recommend_recovery")
FEATURES = {
    "crew_legality": "Crew pairings and duty history are unavailable.",
    "crew_recovery": "Published crew pairings, duty histories and reserves are unavailable.",
    "pax_connections": "Passenger itineraries and reaccommodation inventory are unavailable.",
    "maintenance": "Maintenance plans and tail eligibility rules are unavailable.",
    "slots": "Slot, stand and airport capacity data are unavailable.",
    "weather_costs": "Weather advisories and verified recovery costs are unavailable.",
    "constraint_driven_recovery": "Required operating rules and feeds are unavailable.",
}

ReceiptId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


@dataclass(frozen=True)
class AllocationReceipt:
    snapshot_id: str
    inputs: str
    result: str
    ranks: frozenset[int]


def receipt(request: Request, request_id: str) -> AllocationReceipt | None:
    with request.app.state.allocations_lock:
        return request.app.state.allocations.get(request_id)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.core = CoreAdapter()
    app.state.store = None
    app.state.allocations = OrderedDict()
    app.state.allocations_lock = Lock()
    app.state.local_ports = {
        local_port("AERONEXUS_LOCAL_API_PORT", "8000"),
        local_port("AERONEXUS_LOCAL_CONSOLE_PORT", "3000"),
    }
    app.state.extra_origins = configured_origins()
    try:
        root = confidential_root()
        app.state.store = CanonicalStore(root)
    except (ValueError, OSError, CanonicalRevisionChanged):
        pass
    else:
        os.environ["AERONEXUS_CONFIDENTIAL_ROOT"] = str(root)
        app.state.core.load(app.state.store,
                            app.state.store.file("integration_coordination/resource_slot.lock"))
    yield


app = FastAPI(title="AeroNexus Operations", version="1.0.0", lifespan=lifespan, docs_url=None, redoc_url=None)


def emit(request: Request, data: Any, *, basis: str = "product_metadata", limitations=(),
         http_status: int = 200, status: str = "AVAILABLE", snapshot_id: str | None = None,
         context: dict[str, Any] | None = None):
    source = getattr(request.app.state, "store", None)
    return JSONResponse(jsonable_encoder({
        "request_id": request.state.request_id,
        "status": status,
        "provenance": {
            "basis": basis, "dataset_version": source.version if source else None,
            "dataset_revision": source.revision if source else None,
            "contract_version": CONTRACT_VERSION, "snapshot_id": snapshot_id,
        },
        "limitations": list(limitations),
        "context": context,
        "data": data,
    }), status_code=http_status)


def problem(request: Request, code: str, message: str, http_status: int, detail=None):
    return emit(request, {"code": code, "message": message, "details": detail}, http_status=http_status,
                status="UNAVAILABLE" if http_status in (502, 503) else "ERROR")


def local_port(name: str, default: str) -> int:
    value = os.environ.get(name, default)
    if not fullmatch(r"[0-9]{4,5}", value) or not 1024 <= int(value) <= 65535:
        raise ValueError(f"{name} must be a TCP port between 1024 and 65535.")
    return int(value)


def configured_origins(value: str | None = None) -> frozenset[str]:
    """Extra exact browser origins (AERONEXUS_ALLOWED_ORIGINS, comma-separated scheme://host[:port]).

    For a console served on another host name (e.g. behind an internal reverse proxy). The API itself stays bound
    to loopback and the Host check stays loopback-only; this only widens the accepted Origin header. Empty by default.
    """
    raw = os.environ.get("AERONEXUS_ALLOWED_ORIGINS", "") if value is None else value
    out = set()
    for item in filter(None, (x.strip() for x in raw.split(","))):
        parsed = urlsplit(item)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment or "*" in item):
            raise ValueError(f"AERONEXUS_ALLOWED_ORIGINS entry is not an exact origin: {item!r}")
        out.add(f"{parsed.scheme}://{parsed.netloc.lower()}")
    return frozenset(out)


def loopback(url: str, ports: set[int]) -> bool:
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "http" and parsed.hostname in LOCAL_HOSTS and parsed.port in ports
            and parsed.username is None and parsed.password is None
            and parsed.netloc.lower() in {f"{parsed.hostname}:{parsed.port}", f"[{parsed.hostname}]:{parsed.port}"}
            and not (parsed.path or parsed.query or parsed.fragment)
        )
    except ValueError:
        return False


class LocalRequestBoundary:
    """Validate the browser origin and bound even chunked request bodies before parsing."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        request.state.request_id = uuid4().hex

        async def response_headers(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), (b"cache-control", b"no-store"),
                                      (b"x-request-id", request.state.request_id.encode("ascii")),
                                      (b"x-content-type-options", b"nosniff"),
                                      (b"x-frame-options", b"DENY"),
                                      (b"referrer-policy", b"no-referrer")]
            await send(message)

        hosts, origins = request.headers.getlist("host"), request.headers.getlist("origin")
        ports = request.app.state.local_ports
        if (
            len(hosts) != 1 or not loopback(f"http://{hosts[0]}", ports)
            or len(origins) > 1
            or (origins and not loopback(origins[0], ports) and origins[0].lower() not in request.app.state.extra_origins)
            or request.headers.get("sec-fetch-site") == "cross-site"
        ):
            response = problem(request, "LOCAL_ONLY", "Use the console from this computer.", 403)
            await response(scope, receive, response_headers)
            return
        original_receive = receive
        if request.method == "POST":
            if (
                request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
                or request.headers.get("content-encoding", "identity").lower() != "identity"
            ):
                response = problem(request, "INVALID_MEDIA_TYPE", "Send an application/json body.", 415)
                await response(scope, receive, response_headers)
                return
            lengths = request.headers.getlist("content-length")
            if len(lengths) > 1 or (lengths and not fullmatch(r"[0-9]{1,10}", lengths[0])):
                response = problem(request, "INVALID_CONTENT_LENGTH", "Use a valid request length.", 400)
                await response(scope, receive, response_headers)
                return
            body = await self.read_body(request, lengths, response_headers)
            if body is None:
                return
            consumed = False

            async def receive():
                nonlocal consumed
                if consumed:
                    return await original_receive()
                consumed = True
                return {"type": "http.request", "body": body, "more_body": False}

        started = False

        async def tracked_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await response_headers(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception:
            if started:
                raise
            response = problem(request, "INTERNAL_ERROR", "A required local artifact or service could not be read.", 500)
            await response(scope, receive, response_headers)

    async def read_body(self, request: Request, lengths: list[str], send) -> bytes | None:
        body = bytearray()
        try:
            with fail_after(BODY_DEADLINE_SECONDS):
                if not lengths or int(lengths[0]) <= MAX_BODY:
                    async for chunk in request.stream():
                        if len(body) + len(chunk) > MAX_BODY:
                            break
                        body.extend(chunk)
                    else:
                        return bytes(body)
        except ClientDisconnect:
            return None
        except TimeoutError:
            response = problem(request, "BODY_TIMEOUT", "The request body did not arrive in time.", 408)
        else:
            response = problem(request, "REQUEST_TOO_LARGE", "Request exceeds 256 KiB.", 413)
        await response(request.scope, request.receive, send)
        return None


app.add_middleware(LocalRequestBoundary)


@app.exception_handler(RequestValidationError)
async def invalid(request: Request, exc: RequestValidationError):
    fields = [{"field": ".".join(map(str, error["loc"])), "code": error["type"]} for error in exc.errors()]
    return problem(request, "INVALID_REQUEST", "Check the request fields and operating window.", 422, fields)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    code, message = exc.detail if isinstance(exc.detail, tuple) else ("HTTP_ERROR", str(exc.detail))
    return problem(request, code, message, exc.status_code)


@app.exception_handler(CoreUnavailable)
async def core_unavailable(request: Request, exc: CoreUnavailable):
    return problem(request, "CORE_NOT_READY", f"The shared core has not exposed {exc.operation} in this session.", 503)


@app.exception_handler(CoreBusy)
async def core_busy(request: Request, exc: CoreBusy):
    message = str(exc) or "A core calculation is already running. Retry when it completes."
    return problem(request, "CORE_BUSY", message, 503)

@app.exception_handler(CanonicalRevisionChanged)
async def revision_changed(request: Request, _: CanonicalRevisionChanged):
    return problem(request, "CANONICAL_REVISION_CHANGED", "Canonical inputs changed. Restart the local services to reload them.", 503)


def store(request: Request) -> CanonicalStore:
    source = request.app.state.store
    if source is None:
        raise HTTPException(503, ("CANONICAL_UNAVAILABLE", "Configure the local canonical v1.1 and timestamp-confidence artifacts."))
    source.assert_revision()
    return source


def day_rows(request: Request, day: date):
    source = store(request)
    if not source.first_day <= day <= source.last_day:
        raise HTTPException(404, ("DAY_UNAVAILABLE", "The selected date is outside the canonical extract."))
    rows = source.day(day)
    if not rows:
        raise HTTPException(404, ("DAY_UNAVAILABLE", "No operations records are available on the selected day."))
    return rows


def decision_snapshot(request: Request, day: date, cutoff: datetime):
    day_rows(request, day)
    cutoff = cutoff.astimezone(UTC)
    end = utc_start(day) + timedelta(days=1)
    if not utc_start(day) <= cutoff <= end + timedelta(hours=24):
        raise HTTPException(422, ("CUTOFF_OUTSIDE_DAY", "Select a cutoff from day-open through the following IST day."))
    return store(request).snapshot(day, cutoff)


def compute(request: Request, operation: str, response_type: type[BaseModel], *args: Any):
    try:
        return request.app.state.core.call(operation, response_type, *args)
    except (CoreUnavailable, CoreBusy):
        raise
    except CoreInputError as exc:
        raise HTTPException(422, (exc.code.value, exc.message)) from None
    except Exception:
        raise HTTPException(502, ("CORE_FAILURE", "The shared core could not produce a validated result.")) from None


def core_response(request, snapshot, result, limitations=(), context=None):
    context_note = ["Observed movements from the preceding operating day can anchor aircraft continuity."]
    if not snapshot.attributes.get("preceding_observed_legs"):
        context_note = []
    return emit(request, result, basis="historical_decision_time_core", status=result.status.value,
                snapshot_id=snapshot.snapshot_id, limitations=[*SNAPSHOT_LIMITS, *context_note, *limitations], context=context)


def with_overnight_context(request: Request, snapshot: NetworkSnapshot) -> NetworkSnapshot:
    return store(request).snapshot(snapshot.ops_date, snapshot.as_of_utc, include_context=True)


def inferred_snapshot(request: Request, snapshot: NetworkSnapshot) -> tuple[NetworkSnapshot, list[str]]:
    core = request.app.state.core
    if core.connected("with_inferred_tails"):
        updated, count = core.execute("with_inferred_tails", snapshot)
        if count:
            detail = sha256(updated.model_dump_json().encode()).hexdigest()[:12]
            updated = updated.model_copy(update={"snapshot_id": f"{snapshot.snapshot_id}-{detail}"})
        return updated, [
            f"Core reconstruction inferred {count} eligible aircraft assignments above its method threshold.",
            "Inferred assignments are estimates and their confidence is uncalibrated.",
        ]
    result = compute(request, "reconstruct", ReconstructionResponse, snapshot)
    if result.status.value != "OK":
        return snapshot, ["Tail reconstruction abstained. Forecasts and scenarios use observed assignments."]
    candidates = {
        row.leg_id: row for row in result.assignments
        if row.provenance == TailProvenance.INFERRED and row.tail_id and not row.abstained
        and row.confidence is not None and row.confidence >= result.confidence_threshold
    }
    legs = []
    applied = []
    for leg in snapshot.legs:
        assignment = candidates.get(leg.leg_id)
        if assignment and leg.tail_provenance == TailProvenance.UNASSIGNED and leg.status == LegStatus.SCHEDULED:
            leg = leg.model_copy(update={
                "tail_id": assignment.tail_id,
                "tail_provenance": TailProvenance.INFERRED,
                "tail_confidence": assignment.confidence,
                "tail_candidates": [tail for tail, _ in assignment.candidates],
            })
            applied.append(assignment.model_dump_json())
        legs.append(leg)
    notes = ["Missing assignments may use above-threshold core estimates. Published rotations are unavailable.", *result.notes]
    inferred = snapshot.model_copy(update={
        "snapshot_id": f"{snapshot.snapshot_id}-{sha256(''.join(applied).encode()).hexdigest()[:12]}",
        "legs": legs,
        "attributes": {**snapshot.attributes, "tail_reconstruction_basis": "CORE_INFERRED",
                       "tail_reconstruction_threshold": result.confidence_threshold},
    })
    return inferred, notes


@app.get(API + "/health")
def health(request: Request):
    source = request.app.state.store
    core = request.app.state.core
    canonical = "UNAVAILABLE"
    if source is not None:
        try:
            source.assert_revision()
        except CanonicalRevisionChanged:
            canonical = "RESTART_REQUIRED"
        else:
            canonical = "READY"
    return emit(request, {"service": "AeroNexus Operations", "canonical": canonical,
                         "core": core.load_status, "methods": {method: core.connected(method) for method in METHODS},
                         "operations": {method: core.operation_status(method) for method in METHODS}})


@app.get(API + "/ready")
def ready(request: Request):
    source = store(request)
    core = request.app.state.core
    operations = {method: core.operation_status(method) for method in METHODS}
    return emit(request, {"first_day": source.first_day, "last_day": source.last_day,
                          "default_day": source.last_day, "readiness_scope": "canonical_data",
                          "core": core.load_status, "operations": operations,
                          "decision_ready": operations["allocate_cuts"] in ("CONNECTED", "DEGRADED")})


@app.get(API + "/capabilities")
def capabilities(request: Request):
    core = request.app.state.core
    values = []
    if core.connected("capabilities"):
        try:
            values = TypeAdapter(list[Capability]).validate_python(core.capabilities())
        except Exception:
            raise HTTPException(502, ("CORE_FAILURE", "The core capability registry could not be validated.")) from None
    registry = {item.capability_id: item for item in values}
    for key, reason in FEATURES.items():
        registry.setdefault(key, Capability(capability_id=key, status="UNAVAILABLE", reason=reason))
    return emit(request, {"features": list(registry.values()),
                          "operations": {method: core.operation_status(method) for method in METHODS}})


@app.get(API + "/overview")
def operations_overview(request: Request, day: date):
    return emit(request, overview(day_rows(request, day)), basis="historical_observed", limitations=KPI_LIMITS)


@app.get(API + "/flights")
def flights(request: Request, day: date, station: Station | None = None,
            search: Annotated[str, Query(max_length=30)] = "",
            cancelled: bool = False, offset: Annotated[int, Query(ge=0)] = 0,
            limit: Annotated[int, Query(ge=1, le=100)] = 25, sort: str = Query("schedule", pattern="^(schedule|delay)$")):
    needle = search.casefold().strip()
    rows = [
        row for row in day_rows(request, day)
        if (not station or station in (row["dep"], row["arr"], row["orig_arr"]))
        and (not cancelled or row["movement_class"] == "cancelled")
        and (not needle or any(needle in (row[k] or "").casefold() for k in ("flt", "reg", "dep", "arr")))
    ]
    if sort == "delay":
        from aeronexus_data.views import departure_delay

        rows.sort(key=lambda row: delay if (delay := departure_delay(row)) is not None else float("-inf"), reverse=True)
    return emit(request, {"items": [observed_flight(row) for row in rows[offset:offset + limit]],
                          "total": len(rows), "offset": offset, "limit": limit},
                basis="historical_observed", limitations=[TIMESTAMP_LIMIT, "Passenger counts are retrospective and limited to reported records."])


@app.get(API + "/aircraft")
def aircraft(request: Request, day: date, tail: Annotated[str | None, Query(max_length=24)] = None,
             search: Annotated[str, Query(max_length=24)] = "",
             offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=100)] = 30):
    groups = rotations(day_rows(request, day))
    if tail:
        if tail not in groups:
            raise HTTPException(404, ("TAIL_UNAVAILABLE", "No observed rotation was found for this registration."))
        previous = None
        items = []
        for row in groups[tail]:
            connected = bool(previous and previous["arr"] == row["dep"])
            items.append({**observed_flight(row), "connected_to_previous": connected,
                          "scheduled_ground_min": minutes_between(row["std_utc"], previous["sta_utc"]) if connected else None})
            previous = row
        return emit(request, {"rotation_id": f"{tail}|{day}", "items": items}, basis="historical_observed",
                    limitations=["Rotations use observed flight records. Scheduled ground time is not a certified turnaround requirement."])
    items = [{"tail": key, "legs": len(value), "aircraft_type": value[0]["ac_type_assigned"],
              "first_station": value[0]["dep"], "last_station": value[-1]["arr"]}
             for key, value in groups.items() if search.casefold() in key.casefold()]
    return emit(request, {"items": items[offset:offset + limit], "total": len(items), "offset": offset, "limit": limit},
                basis="historical_observed")


@app.get(API + "/stations/{station}")
def station_detail(request: Request, station: Station, day: date):
    by_station = tuple(row for row in day_rows(request, day) if row["dep"] == station)
    reference = store(request).station_reference(station, day)
    return emit(request, {"departures": overview(by_station), **reference},
                basis="historical_observed", limitations=reference["limitations"])


@app.get(API + "/events")
def events(request: Request):
    try:
        rows = store(request).events()
    except OSError:
        raise HTTPException(503, ("EVENTS_UNAVAILABLE", "The Phase II event catalogue is missing.")) from None
    return emit(request, rows, basis="historical_research_catalogue",
                limitations=["Events are retrospectively identified from cancellation anomalies. Cause attribution is unverified."])


@app.get(API + "/replay")
def replay(request: Request, day: date, as_of_utc: AwareDatetime,
           station: Station | None = None, offset: Annotated[int, Query(ge=0)] = 0,
           limit: Annotated[int, Query(ge=1, le=100)] = 25):
    snapshot = decision_snapshot(request, day, as_of_utc)
    legs = [leg for leg in snapshot.legs if station is None or station in (leg.origin, leg.destination)]
    statuses = Counter(leg.status.value for leg in legs)
    return emit(request, {"as_of_utc": snapshot.as_of_utc, "counts": statuses, "items": legs[offset:offset + limit],
                          "total": len(legs), "offset": offset, "limit": limit},
                basis="historical_reconstructed", snapshot_id=snapshot.snapshot_id, limitations=SNAPSHOT_LIMITS)


@app.post(API + "/reconstruct")
def reconstruct(request: Request, body: DecisionInput):
    snapshot = with_overnight_context(request, decision_snapshot(request, body.day, body.as_of_utc))
    result = compute(request, "reconstruct", ReconstructionResponse, snapshot)
    return core_response(request, snapshot, result,
                         context={"flights": flight_context(snapshot, {item.leg_id for item in result.assignments})})


@app.post(API + "/forecast")
def forecast(request: Request, body: ForecastInput):
    snapshot = decision_snapshot(request, body.day, body.as_of_utc)
    ids = set(body.leg_ids)
    if not ids.issubset({leg.leg_id for leg in snapshot.legs}):
        raise HTTPException(422, ("UNKNOWN_FLIGHT", "One or more selected flights are absent from the reconstructed snapshot."))
    snapshot = with_overnight_context(request, snapshot)
    notes = []
    if body.use_inferred_tails:
        snapshot, notes = inferred_snapshot(request, snapshot)
    result = compute(request, "forecast", ForecastResponse,
                     ForecastRequest(request_id=request.state.request_id, snapshot=snapshot, leg_ids=sorted(ids)))
    returned = {item.leg_id for item in result.forecasts}
    if (
        len(returned) != len(result.forecasts) or not returned <= ids
        or any(item.as_of_utc != snapshot.as_of_utc for item in result.forecasts)
    ):
        raise HTTPException(502, ("CORE_FORECAST_MISMATCH", "The forecast response used an unexpected flight or cutoff."))
    result = result.model_copy(update={"forecasts": [
        item if item.valid and item.p_gt60_valid is True else item.model_copy(update={"p_dep_delay_gt60": None})
        for item in result.forecasts
    ]})
    return core_response(request, snapshot, result, notes)


def window(request: Request, body: AllocationInput | RecoveryInput):
    snapshot = decision_snapshot(request, body.day, body.as_of_utc)
    start = utc_start(body.day) + timedelta(minutes=body.start_minute)
    end = utc_start(body.day) + timedelta(minutes=body.end_minute)
    if start < snapshot.as_of_utc:
        raise HTTPException(422, ("PAST_WINDOW", "The action window must start at or after the selected decision time."))
    if body.station not in {code for leg in snapshot.legs for code in (leg.origin, leg.destination)}:
        raise HTTPException(422, ("UNKNOWN_STATION", "Select a station in the reconstructed operating network."))
    return snapshot, start, end


def allocate(request: Request, body: AllocationInput):
    snapshot, start, end = window(request, body)
    fields = body.model_dump(exclude={"day", "as_of_utc", "start_minute", "end_minute"})
    result = compute(request, "allocate_cuts", CutAllocationResponse, CutAllocationRequest(
        request_id=request.state.request_id, snapshot=snapshot, window_start_utc=start,
        window_end_utc=end, n_alternatives=3, **fields,
    ))
    if not allocation_consistent(result, body):
        raise HTTPException(502, ("UNVERIFIED_PLAN", "The core response did not match the verified allocation request."))
    # The core DP can report an unreachable one-more-cut state as infinity.
    # The contract uses null when this group's marginal move is unavailable.
    result = result.model_copy(update={
        "marginal_costs": [
            marginal.model_copy(update={
                field: None for field in ("next_marginal_cost", "last_marginal_cost")
                if (value := getattr(marginal, field)) is not None and not isfinite(value)
            }) for marginal in result.marginal_costs
        ],
    })
    return snapshot, result


def allocation_consistent(result: CutAllocationResponse, body: AllocationInput) -> bool:
    if result.status.value != "OK":
        return not result.plans
    if result.validation.get("recompute_ok") is not True or not 1 <= len(result.plans) <= 3:
        return False
    if result.validation.get("alternatives_mode") != body.alternatives_mode:
        return False
    units = {unit.unit_id: unit.leg_ids for unit in result.units}
    mandatory = set(body.mandatory_unit_ids)
    excluded = set(body.excluded_unit_ids)
    allowed = set(body.eligible_unit_ids) if body.eligible_unit_ids is not None else units.keys()
    seen_plans = set()
    seen_vectors = set()
    costs = {}
    last_cost = float("-inf")
    # The core ranks and ties plans on the quantised objective but reports the float sum, so tied plans can differ in
    # the last bits. Compare ordering and ties within the solver's published bound, never with exact float equality.
    gap = (result.validation.get("quantisation") or {}).get("optimality_gap_bound")
    if not isinstance(gap, (int, float)) or not isfinite(gap) or gap < 0:
        return False
    for rank, plan in enumerate(result.plans, 1):
        picked = set(plan.unit_ids)
        identity = frozenset(picked)
        vector = tuple(sorted(plan.cuts_by_group.items()))
        if (
            plan.rank != rank or len(plan.unit_ids) != body.cut_target or len(picked) != body.cut_target
            or not (mandatory <= picked <= allowed and picked <= units.keys()) or picked & excluded
            or identity in seen_plans or (body.alternatives_mode == "allocations" and vector in seen_vectors)
        ):
            return False
        legs = [leg for unit in picked for leg in units[unit]]
        cost = plan.objective.value
        recomputed = plan.objective.recomputed_value
        if (
            len(legs) != len(set(legs)) or sorted(legs) != sorted(plan.leg_ids)
            or not isfinite(cost) or recomputed is None or not isfinite(recomputed)
            or not isclose(cost, recomputed, abs_tol=1e-6, rel_tol=1e-6)
            or cost < last_cost - gap or (body.alternatives_mode == "values" and cost == last_cost)
            or (plan.tie_with_rank is not None
                and (plan.tie_with_rank not in costs or abs(costs[plan.tie_with_rank] - cost) > gap))
            or (cost == last_cost and plan.tie_with_rank is None)
        ):
            return False
        last_cost = cost
        costs[rank] = cost
        seen_plans.add(identity)
        seen_vectors.add(vector)
    return True


@app.post(API + "/allocate")
def allocation(request: Request, body: AllocationInput):
    snapshot, result = allocate(request, body)
    if result.status.value == "OK" and result.validation.get("recompute_ok") is True:
        with request.app.state.allocations_lock:
            allocations = request.app.state.allocations
            allocations[request.state.request_id] = AllocationReceipt(
                snapshot.snapshot_id, body.model_dump_json(), result.model_dump_json(),
                frozenset(item.rank for item in result.plans if item.unit_ids),
            )
            if len(allocations) > 32:
                allocations.popitem(last=False)
    return core_response(request, snapshot, result,
                         ["Controller-directed allocation. Objective units are unverified solver units."],
                         context=allocation_context(snapshot, result))


def flight_context(snapshot, ids: set[str]) -> dict[str, Any]:
    return {
        leg.leg_id: {"flight_number": leg.flight_number, "origin": leg.origin, "destination": leg.destination,
                     "std_utc": leg.std_utc, "sta_utc": leg.sta_utc}
        for leg in snapshot.legs if leg.leg_id in ids
    }


def allocation_context(snapshot, result: CutAllocationResponse) -> dict[str, Any]:
    return {
        "flights": flight_context(snapshot, {leg_id for unit in result.units for leg_id in unit.leg_ids}),
        "load_factor_available": any(leg.pax_booked is not None and leg.seats for leg in snapshot.legs),
    }


@app.post(API + "/candidates")
def candidates(request: Request, body: AllocationInput):
    clean = body.model_copy(update={"cut_target": 0, "mandatory_unit_ids": [], "excluded_unit_ids": [],
                                    "eligible_unit_ids": None})
    snapshot, result = allocate(request, clean)
    return core_response(request, snapshot, result, ["Candidate preview has a zero cut target."],
                         context=allocation_context(snapshot, result))


class ControllerSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result_request_id: ReceiptId
    rank: Annotated[int, Field(ge=1, le=3, strict=True)]
    note: Annotated[str, Field(max_length=500)] = ""


@app.post(API + "/controller-decision")
def controller_decision(request: Request, body: ControllerSelection):
    source = store(request)
    db_path = source.file("integration_coordination/controller_review.sqlite3")
    solved = receipt(request, body.result_request_id)
    eligible = solved is not None and body.rank in solved.ranks
    if not eligible and not db_path.exists():
        raise HTTPException(409, ("RESULT_EXPIRED", "Re-run the verified allocation before recording a selection."))
    with closing(sqlite3.connect(db_path, timeout=2)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS controller_decisions ("
            "result_request_id TEXT PRIMARY KEY, decision_id TEXT NOT NULL, recorded_at_utc TEXT NOT NULL,"
            "rank INTEGER NOT NULL, snapshot_id TEXT NOT NULL, inputs TEXT NOT NULL, result TEXT NOT NULL, note TEXT NOT NULL)"
        )
        prior = db.execute(
            "SELECT decision_id, rank, snapshot_id, note FROM controller_decisions WHERE result_request_id = ?",
            (body.result_request_id,),
        ).fetchone()
        if prior:
            decision_id, rank, snapshot_id, note = prior
            if rank != body.rank or note != body.note:
                raise HTTPException(409, ("DECISION_EXISTS", "This result already has a recorded selection."))
        elif solved is None or not eligible:
            raise HTTPException(409, ("RESULT_EXPIRED", "Re-run the verified allocation before recording a selection."))
        else:
            snapshot_id = solved.snapshot_id
            decision_id = uuid4().hex
            db.execute(
                "INSERT INTO controller_decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (body.result_request_id, decision_id, datetime.now(UTC).isoformat(),
                 body.rank, snapshot_id, solved.inputs, solved.result, body.note),
            )
    return emit(request, {"decision_id": decision_id}, snapshot_id=snapshot_id, basis="historical_controller_review")


@app.get(API + "/controller-decisions")
def controller_decisions(request: Request, limit: Annotated[int, Query(ge=1, le=200)] = 50):
    """Read-only view of the local controller review ledger, newest first."""
    db_path = store(request).file("integration_coordination/controller_review.sqlite3")
    rows: list[dict[str, Any]] = []
    if db_path.exists():
        with closing(sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=2)) as db:
            has_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'controller_decisions'").fetchone()
            found = db.execute(
                "SELECT decision_id, recorded_at_utc, rank, snapshot_id, inputs, result, note FROM controller_decisions "
                "ORDER BY recorded_at_utc DESC LIMIT ?", (limit,)).fetchall() if has_table else []
        for decision_id, recorded_at, rank, snapshot_id, inputs, result, note in found:
            given, solved = json.loads(inputs), json.loads(result)
            plan = next((item for item in solved.get("plans", []) if item.get("rank") == rank), None)
            rows.append({
                "decision_id": decision_id, "recorded_at_utc": recorded_at, "rank": rank, "snapshot_id": snapshot_id,
                "note": note, "station": given.get("station"), "day": given.get("day"), "as_of_utc": given.get("as_of_utc"),
                "cut_target": given.get("cut_target"), "unit_type": given.get("unit_type"),
                "start_minute": given.get("start_minute"), "end_minute": given.get("end_minute"),
                "objective": plan["objective"]["value"] if plan else None,
                "leg_count": len(plan["leg_ids"]) if plan else None,
                "comparator_objective": (solved.get("comparator") or {}).get("objective"),
            })
    return emit(request, rows, basis="historical_controller_review",
                limitations=["Local review ledger. Selections are recorded for review, not dispatched."])


@app.post(API + "/allocation-impact")
def allocation_impact(request: Request, body: AllocationInput,
                      result_request_id: Annotated[str, Query(pattern=r"^[a-f0-9]{32}$")],
                      rank: Annotated[int, Query(ge=1, le=3)] = 1):
    verified = receipt(request, result_request_id)
    if verified is None:
        raise HTTPException(409, ("RESULT_EXPIRED", "Re-run the verified allocation before evaluating impact."))
    snapshot, _, _ = window(request, body)
    if verified.inputs != body.model_dump_json() or verified.snapshot_id != snapshot.snapshot_id:
        raise HTTPException(409, ("RESULT_MISMATCH", "Use the original verified allocation inputs."))
    result = CutAllocationResponse.model_validate_json(verified.result)
    plan = next((item for item in result.plans if item.rank == rank), None)
    if plan is None or result.status.value != "OK" or result.validation.get("recompute_ok") is not True:
        raise HTTPException(422, ("UNVERIFIED_PLAN", "Select an independently verified allocation before evaluating impact."))
    snapshot = with_overnight_context(request, snapshot)
    notes = ["Observed movements from the preceding operating day may anchor aircraft continuity."]
    if request.app.state.core.connected("reconstruct"):
        snapshot, inferred_notes = inferred_snapshot(request, snapshot)
        notes.extend(inferred_notes)
    baseline = compute(request, "simulate", SimulationResult, snapshot, [], "HYBRID_D3C")
    action_type = ActionType.CANCEL_CYCLE if body.unit_type.value == "CYCLE" else ActionType.CANCEL_LEG
    units = {item.unit_id: item for item in result.units}
    actions = [Action(action_type=action_type, leg_ids=units[unit_id].leg_ids) for unit_id in plan.unit_ids]
    scenario = compute(request, "simulate", SimulationResult, snapshot, actions, "HYBRID_D3C")
    if baseline.snapshot_id != snapshot.snapshot_id or scenario.snapshot_id != snapshot.snapshot_id:
        raise HTTPException(502, ("CORE_SNAPSHOT_MISMATCH", "Network impact used an unexpected simulation snapshot."))
    baseline_by_id = {item.leg_id: item for item in baseline.outcomes}
    scenario_by_id = {item.leg_id: item for item in scenario.outcomes}
    action_cancellations = {item.leg_id for item in scenario.outcomes if item.cancelled_by == "ACTION"}
    if (
        set(baseline_by_id) != set(scenario_by_id)
        or any(item.cancelled_by == "ACTION" for item in baseline.outcomes)
        or action_cancellations != set(plan.leg_ids)
    ):
        raise HTTPException(502, ("CORE_ACTION_MISMATCH", "Network impact did not reproduce the selected action set."))
    changes = []
    for leg in snapshot.legs:
        if leg.leg_id not in scenario_by_id:
            continue
        before, after = baseline_by_id[leg.leg_id], scenario_by_id[leg.leg_id]
        delta = after.dep_delay - before.dep_delay if before.dep_delay is not None and after.dep_delay is not None else None
        if before.operated != after.operated or (delta is not None and abs(delta) >= 0.1):
            changes.append({"leg_id": leg.leg_id, "flight_number": leg.flight_number, "origin": leg.origin,
                            "destination": leg.destination, "std_utc": leg.std_utc,
                            "cancelled_by_action": leg.leg_id in action_cancellations,
                            "baseline_dep_delay": before.dep_delay, "scenario_dep_delay": after.dep_delay, "delay_delta": delta})
    changes.sort(key=lambda item: (not item["cancelled_by_action"], -abs(item["delay_delta"] or 0), item["std_utc"]))
    return emit(request, {"rank": rank, "result_request_id": result_request_id,
                          "plan_unit_ids": plan.unit_ids, "baseline": baseline.kpis,
                          "scenario": scenario.kpis, "affected_leg_count": len(changes), "affected_legs": changes[:30],
                          "warnings": list(dict.fromkeys(baseline.warnings + scenario.warnings))},
                basis="historical_counterfactual_simulation", snapshot_id=snapshot.snapshot_id,
                limitations=[*SNAPSHOT_LIMITS, *notes, "Outcomes are modelled for the same reconstructed starting state."])


@app.post(API + "/recovery")
def recovery(request: Request, body: RecoveryInput):
    snapshot, start, end = window(request, body)
    snapshot = with_overnight_context(request, snapshot)
    result = compute(request, "recommend_recovery", RecoveryResponse, RecoveryRequest(
        request_id=request.state.request_id, snapshot=snapshot, stations=[body.station],
        window_start_utc=start, window_end_utc=end,
    ))
    if (
        any(not plan.verification.passed or plan.authoritative for plan in result.plans)
        or (result.status.value == "OK") != bool(result.plans)
        or (result.status.value == "ABSTAIN" and result.abstention is None)
    ):
        raise HTTPException(502, ("UNVERIFIED_PLAN", "The core response did not contain a verified recovery plan."))
    action_ids = {leg_id for plan in result.plans for action in plan.actions for leg_id in action.leg_ids}
    flights = {leg.leg_id: {"flight_number": leg.flight_number, "origin": leg.origin,
                            "destination": leg.destination, "std_utc": leg.std_utc}
               for leg in snapshot.legs if leg.leg_id in action_ids}
    return core_response(request, snapshot, result, [
        "Experimental network recovery within supported constraints.",
        "Reported plans use 32 fresh hold-out scenarios. Added actions must clear the paired noise threshold under both severe-tail stresses.",
    ], context={"flights": flights})


@app.get(API + "/reliability")
def reliability(request: Request):
    try:
        evidence = store(request).reliability_evidence()
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(503, ("EVIDENCE_UNAVAILABLE", "Local core reliability evidence is unavailable.")) from None
    return emit(request, evidence, basis="core_research_evidence",
                limitations=["Evaluation is retrospective. Fresh-data validation is required before operational use.",
                             "E-CORE-07j returned no real-day finalist for the two-sided stress stage. Its real-day timing remains unmeasured."])


@app.get(API + "/quality")
def quality(request: Request, day: date):
    rows = day_rows(request, day)
    ts = Counter(row["timestamp_quality"] or "unclassified" for row in rows)
    passenger = Counter(row["pax_status"] or "unclassified" for row in rows)
    return emit(request, {"timestamp_quality": ts, "passenger_status": passenger,
                          "schedule_rows_without_times": sum(not row["std_utc"] or not row["sta_utc"] for row in rows)},
                basis="historical_canonical_quality", limitations=SNAPSHOT_LIMITS)


@app.get(API + "/models")
def model_metadata(request: Request):
    from json import loads

    from aeronexus_core.forecast.features import FEATURE_SETS, feature_schema_hash
    from aeronexus_core.forecast.registry import sha256_file

    source = store(request)
    try:
        current = loads(source.file("models/serving/CURRENT.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(503, ("MODEL_MANIFEST_UNAVAILABLE", "Local serving registry metadata is unavailable.")) from None
    rows = []
    for model_id in FEATURE_SETS:
        version = current.get(model_id)
        row = {"model_id": model_id, "version": None, "fingerprint": None, "status": "UNAVAILABLE", "training_window": None}
        rows.append(row)
        if not isinstance(version, str) or not fullmatch(r"[A-Za-z0-9_-]{1,64}", version):
            continue
        row["version"] = version
        prefix = f"models/serving/{model_id}/{version}"
        try:
            meta = loads(source.file(f"{prefix}/meta.json").read_text(encoding="utf-8"))
            fingerprint = sha256_file(source.file(f"{prefix}/model.txt"))
            valid = (meta["fingerprint"] == fingerprint and meta["feature_schema_hash"] == feature_schema_hash(model_id)
                     and meta["model_id"] == model_id and meta["version"] == version)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        row["status"] = "ARTIFACT_VERIFIED" if valid else "ARTIFACT_INVALID"
        if valid:
            row["fingerprint"], row["training_window"] = fingerprint, meta.get("train_window")
    return emit(request, {"models": rows, "serving_connected": request.app.state.core.connected("forecast")},
                basis="local_model_registry", limitations=["Artifact verification checks file and feature fingerprints. Serving readiness is reported separately."])


@app.get(API + "/research")
def research(request: Request, topic: str = "readiness"):
    if topic not in REPORTS:
        raise HTTPException(404, ("EVIDENCE_UNAVAILABLE", "Choose an available research topic."))
    try:
        markdown = store(request).evidence(topic)
    except OSError:
        raise HTTPException(503, ("EVIDENCE_UNAVAILABLE", "The selected local research report is missing.")) from None
    return emit(request, {"topic": topic, "topics": list(REPORTS), "markdown": markdown},
                basis="phase_ii_retrospective_research", limitations=["Offline evidence from the inspected extract."])
