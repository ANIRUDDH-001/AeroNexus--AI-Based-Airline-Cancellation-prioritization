"""Real-data product tests. No operational fixture is used."""

import asyncio
import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

pytest.importorskip("pyarrow")

from fastapi.testclient import TestClient  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

from aeronexus_api.operations import allocation_consistent, app  # noqa: E402
from aeronexus_api.operations_schemas import AllocationInput  # noqa: E402
from aeronexus_core.contracts.types import CutAllocationResponse  # noqa: E402
from aeronexus_data.resources import ResourceUnavailable, compute_slot  # noqa: E402
from aeronexus_data.store import (  # noqa: E402
    CanonicalRevisionChanged,
    CanonicalStore,
    confidential_root,
    utc_start,
)


@pytest.fixture(scope="module")
def client():
    if not (confidential_root() / "data/canonical/legs_v1_1.parquet").is_file():
        if os.environ.get("AERONEXUS_FULL_ACCEPTANCE") == "1":
            pytest.fail("Full acceptance requires the official local canonical data.")
        pytest.skip("Local official data unavailable")
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        assert client.get("/v1/ready").status_code == 200
        yield client


@pytest.fixture(scope="module")
def event(client):
    payload = client.get("/v1/events").json()["data"]
    assert payload
    return payload[0]


def request_body(event, target=2):
    day = date.fromisoformat(event["peak"])
    return {"day": day.isoformat(), "as_of_utc": (utc_start(day) + timedelta(hours=6)).isoformat(),
            "station": next(iter(event["stations"])), "start_minute": 360, "end_minute": 1440, "cut_target": target}


def test_network_and_research_workflow(client, event):
    day = event["peak"]
    overview = client.get("/v1/overview", params={"day": day}).json()
    assert overview["provenance"]["basis"] == "historical_observed"
    metrics = overview["data"]
    assert metrics["scheduled"] >= metrics["operated"] + metrics["cancelled"] > 0
    assert sum(bucket["count"] for bucket in metrics["delay_distribution"]) == metrics["timed_departures"]

    first = client.get("/v1/flights", params={"day": day, "limit": 10})
    second = client.get("/v1/flights", params={"day": day, "limit": 10, "offset": 10})
    assert first.headers["cache-control"] == "no-store"
    assert first.headers["x-request-id"] == first.json()["request_id"]
    assert {row["leg_id"] for row in first.json()["data"]["items"]}.isdisjoint(
        row["leg_id"] for row in second.json()["data"]["items"]
    )
    fleet = client.get("/v1/aircraft", params={"day": day, "limit": 1}).json()["data"]["items"]
    legs = client.get("/v1/aircraft", params={"day": day, "tail": fleet[0]["tail"]}).json()["data"]["items"]
    assert legs and all(row["tail_id"] == fleet[0]["tail"] for row in legs)
    assert client.get("/v1/stations/" + next(iter(event["stations"])), params={"day": day}).status_code == 200
    assert client.get("/v1/research", params={"topic": "optimization"}).status_code == 200
    assert client.get("/v1/research", params={"topic": "../../secrets"}).status_code == 404
    evidence = client.get("/v1/reliability")
    assert evidence.status_code == 200
    supporting = evidence.json()["data"]
    coverage = supporting["coverage"]
    assert coverage["coverage"] > coverage["coverage_y_ge60"] > coverage["coverage_y_ge180"]
    assert 0 < supporting["p60_valid_cells"] < supporting["p60_evaluated_cells"]
    assert supporting["recovery_plans"] == supporting["recovery_exante_positive_both"] == 0
    assert sum(supporting["recovery_abstentions"].values()) == supporting["recovery_calls"]


@pytest.fixture(scope="module")
def methods(client):
    return client.get("/v1/health").json()["data"]["methods"]


def require_core(methods, *required):
    missing = [key for key in required if not methods.get(key)]
    if missing:
        message = f"Required core methods unavailable: {', '.join(missing)}"
        if os.environ.get("AERONEXUS_FULL_ACCEPTANCE") == "1":
            pytest.fail(message)
        pytest.skip(message)


def test_real_forecast_day_open_and_after_departure(client, event, methods):
    require_core(methods, "forecast")
    models = client.get("/v1/models").json()["data"]
    assert models["serving_connected"]
    artifacts = {row["model_id"]: row["status"] for row in models["models"]}
    assert artifacts["d1_lgb_l1"] == artifacts["d3c_hybrid"] == "ARTIFACT_VERIFIED"

    body = request_body(event)
    day_open = utc_start(date.fromisoformat(body["day"])).isoformat()
    state = client.get("/v1/replay", params={"day": body["day"], "as_of_utc": day_open}).json()["data"]
    flight = next(leg for leg in state["items"] if leg["status"] == "SCHEDULED")
    forecast = client.post("/v1/forecast", json={"day": body["day"], "as_of_utc": day_open, "leg_ids": [flight["leg_id"]]})
    assert forecast.status_code == 200
    answer = forecast.json()["data"]
    assert answer["status"] == "OK" and answer["audit"]
    assert any(item["valid"] and item["horizon"] == "H0" and item["model_id"] == "d1_lgb_l1" for item in answer["forecasts"])
    for item in answer["forecasts"]:
        assert item["p_gt60_valid"] is True or item["p_dep_delay_gt60"] is None
        if item["dep_interval"]:
            assert item["dep_interval"]["marginal_only"]
            assert any("SEASONAL_SHIFT" in reason for reason in item["limitations"])
            assert any("fresh-data" in reason for reason in item["limitations"])

    day = date.fromisoformat(body["day"])
    opening = utc_start(day)
    observed = next(row for row in app.state.store.day(day)
                    if row["movement_class"] == "operated" and row["atd_utc"] and row["ata_utc"]
                    and opening < row["atd_utc"] < row["ata_utc"]
                    and row["timestamp_quality"] not in {"unresolved", "alt_plus1440_high"})
    decision = {"day": body["day"], "as_of_utc": observed["atd_utc"].isoformat(), "leg_ids": [observed["record_id"]]}
    en_route = client.post("/v1/forecast", json=decision)
    assert en_route.status_code == 200
    assert any(item["valid"] and item["horizon"] == "H2" for item in en_route.json()["data"]["forecasts"])


def test_real_network_impact_uses_verified_receipt(client, event, methods):
    require_core(methods, "simulate", "allocate_cuts")
    body = request_body(event)
    unbound = client.post("/v1/allocation-impact", json=body)
    assert unbound.status_code == 422
    assert {"field": "query.result_request_id", "code": "missing"} in unbound.json()["data"]["details"]
    allocation_reply = client.post("/v1/allocate", json=body).json()
    result = allocation_reply["data"]
    assert result["status"] == "OK" and result["validation"]["recompute_ok"]
    impact = client.post("/v1/allocation-impact", params={"rank": 1, "result_request_id": allocation_reply["request_id"]}, json=body)
    assert impact.status_code == 200
    assert impact.json()["provenance"]["basis"] == "historical_counterfactual_simulation"
    assert impact.json()["data"]["plan_unit_ids"] == result["plans"][0]["unit_ids"]
    assert impact.json()["data"]["result_request_id"] == allocation_reply["request_id"]
    assert impact.json()["data"]["baseline"] and impact.json()["data"]["scenario"]
    changed = impact.json()["data"]["affected_legs"]
    assert {row["leg_id"] for row in changed if row["cancelled_by_action"]} == set(result["plans"][0]["leg_ids"])


def test_real_reconstruction_requested_at_cutoff(client, event, methods):
    require_core(methods, "reconstruct", "forecast")
    body = request_body(event)
    cutoff = {"day": body["day"], "as_of_utc": body["as_of_utc"]}
    reconstruction = client.post("/v1/reconstruct", json=cutoff)
    assert reconstruction.status_code == 200 and reconstruction.json()["data"]["audit"]
    readout = reconstruction.json()
    assigned = [item["leg_id"] for item in readout["data"]["assignments"]
                if item["provenance"] == "INFERRED" and item["tail_id"] and not item["abstained"]]
    assert assigned
    forecast = client.post("/v1/forecast", json={**cutoff, "leg_ids": assigned[:20], "use_inferred_tails": True})
    assert forecast.status_code == 200
    forecast_data = forecast.json()
    assert forecast_data["provenance"]["snapshot_id"] != readout["provenance"]["snapshot_id"]
    assert any(item["valid"] and item["horizon"] in {"H1", "H1R"} for item in forecast_data["data"]["forecasts"])


def test_real_experimental_recovery_checks_or_abstains(client, event, methods):
    require_core(methods, "recommend_recovery")
    body = request_body(event)
    recovery = client.post("/v1/recovery", json={key: value for key, value in body.items() if key != "cut_target"})
    assert recovery.status_code == 200
    response = recovery.json()["data"]
    assert response["status"] in {"OK", "ABSTAIN"}
    if response["status"] == "ABSTAIN":
        assert response["abstention"]["reason_code"]
    else:
        assert response["plans"]
        assert all(plan["verification"]["passed"] for plan in response["plans"])


def test_snapshots_mask_future_outcomes_and_expose_cancellation_proxy(client, event):
    day = date.fromisoformat(event["peak"])
    clock = utc_start(day) + timedelta(hours=6)
    snapshot = app.state.store.snapshot(day, clock)
    observed = {row["record_id"]: row for row in app.state.store.day(day)}
    assert snapshot.legs
    for leg in snapshot.legs:
        if leg.atd_utc:
            assert leg.atd_utc <= clock
        else:
            assert leg.aircraft_type is None
            assert leg.tail_id is None
            assert leg.wet_lease is None
            assert leg.timestamp_quality is None
        if leg.ata_utc:
            assert leg.atd_utc <= leg.ata_utc <= clock
        if leg.status.value == "CANCELLED":
            assert leg.std_utc <= clock
        if observed[leg.leg_id]["movement_class"] == "cancelled" and leg.std_utc > clock:
            assert leg.status.value == "SCHEDULED"
            assert leg.service_type is None
        assert leg.pax_booked is None
    response = client.get("/v1/replay", params={"day": day, "as_of_utc": clock.isoformat()})
    assert response.json()["provenance"]["snapshot_id"] == snapshot.snapshot_id
    assert "scheduled departure" in " ".join(response.json()["limitations"])
    history = app.state.store.history_frame(day)
    assert not history.empty
    assert history["date"].max() < day
    assert history["atd_utc"].max() <= utc_start(day)
    with_context = app.state.store.snapshot(day, clock, include_context=True)
    assert with_context.snapshot_id != snapshot.snapshot_id
    observed_context = [leg for leg in with_context.legs if leg.ops_date < day]
    assert observed_context and len(observed_context) == with_context.attributes["preceding_observed_legs"]
    assert all(leg.atd_utc and leg.atd_utc <= clock and leg.std_utc >= utc_start(day) - timedelta(hours=12)
               for leg in observed_context)
    assert {leg.leg_id for leg in with_context.legs if leg.ops_date == day} == {leg.leg_id for leg in snapshot.legs}


def test_real_allocation_verification_restrictions_and_selection(client, event, tmp_path, monkeypatch):
    require_core(client.get("/v1/health").json()["data"]["methods"], "allocate_cuts")
    body = request_body(event)
    response = client.post("/v1/allocate", json=body)
    assert response.status_code == 200, response.json()["data"].get("code")
    result = CutAllocationResponse.model_validate(response.json()["data"])
    assert result.status.value == "OK"
    assert result.validation["recompute_ok"] is True
    assert result.audit and result.audit.provenance.cost_registry_hash
    assert result.plans and len(result.plans) <= 3
    assert len({tuple(plan.unit_ids) for plan in result.plans}) == len(result.plans)
    assert result.validation["alternatives_mode"] == "plans"
    quantisation = result.validation["quantisation"]
    assert quantisation["optimality_gap_bound"] >= quantisation["plan_error_bound"] >= 0
    assert int(result.validation["optimal_class_size"]) >= 1
    assert any(plan.tie_with_rank == 1 for plan in result.plans)
    for mode in ("values", "allocations"):
        reply = client.post("/v1/allocate", json={**body, "alternatives_mode": mode})
        assert reply.status_code == 200
        ranked = CutAllocationResponse.model_validate(reply.json()["data"])
        assert ranked.status.value == "OK"
        assert ranked.validation["alternatives_mode"] == mode
        assert ranked.plans[0].objective.value == result.plans[0].objective.value
        if mode == "values":
            assert len({plan.objective.value for plan in ranked.plans}) == len(ranked.plans)
        else:
            assert len({tuple(sorted(plan.cuts_by_group.items())) for plan in ranked.plans}) == len(ranked.plans)
    assert all(plan.objective.units == "solver_units_unverified" for plan in result.plans)
    assert any(check.status.value == "UNKNOWN" for check in result.constraints)
    first = result.plans[0]
    matched = AllocationInput.model_validate(body)
    assert allocation_consistent(result, matched)
    mismatched = first.model_copy(update={"leg_ids": []})
    assert not allocation_consistent(result.model_copy(update={"plans": [mismatched]}), matched)
    assert not allocation_consistent(result, matched.model_copy(update={"cut_target": matched.cut_target + 1}))
    # Tied plans may differ in the last float bits (ranked on the quantised objective, reported as a float sum):
    # observed on 4/1600 real cases in CLAUDE-COST-EVAL-2. A 1-ulp difference must pass; a material inversion must not.
    tied = next(plan for plan in result.plans if plan.tie_with_rank == 1)
    gap = result.validation["quantisation"]["optimality_gap_bound"]

    def with_value(plan, value):
        return plan.model_copy(update={"objective": plan.objective.model_copy(
            update={"value": value, "recomputed_value": value})})

    for nudged in (math.nextafter(first.objective.value, -math.inf), math.nextafter(first.objective.value, math.inf)):
        plans = [with_value(p, nudged) if p.rank == tied.rank else p for p in result.plans]
        assert allocation_consistent(result.model_copy(update={"plans": plans}), matched)
    inverted = [with_value(p, first.objective.value - 10 * gap - 1.0) if p.rank == tied.rank else p for p in result.plans]
    assert not allocation_consistent(result.model_copy(update={"plans": inverted}), matched)
    assert not allocation_consistent(result.model_copy(update={"validation": {
        **result.validation, "quantisation": {**result.validation["quantisation"], "optimality_gap_bound": None}}}), matched)
    exempt = first.unit_ids[0]
    restricted = client.post("/v1/allocate", json={**body, "excluded_unit_ids": [exempt]}).json()["data"]
    assert restricted["status"] == "OK"
    assert all(exempt not in plan["unit_ids"] for plan in restricted["plans"])
    infeasible = client.post("/v1/allocate", json={**body, "cut_target": len(result.units) + 1}).json()["data"]
    assert infeasible["status"] == "INFEASIBLE"
    assert infeasible["error"]["code"] == "INFEASIBLE_TARGET"
    contradicted = client.post("/v1/allocate", json={
        **body, "excluded_unit_ids": [exempt], "mandatory_unit_ids": [exempt],
    }).json()["data"]
    assert contradicted["status"] == "INVALID_REQUEST"
    assert contradicted["error"]["code"] == "CONTRADICTORY_RESTRICTIONS"
    past = client.post("/v1/allocate", json={**body, "start_minute": body["start_minute"] - 1})
    assert past.status_code == 422

    # The actual solver result is used, with the review database isolated from the user's ledger.
    file = app.state.store.file

    def isolated_file(relative: str) -> Path:
        return tmp_path / "review.sqlite3" if relative.endswith("controller_review.sqlite3") else file(relative)

    monkeypatch.setattr(app.state.store, "file", isolated_file)
    choice = {"result_request_id": response.json()["request_id"], "rank": first.rank, "note": "Integration verification"}
    unknown = client.post("/v1/controller-decision", json={**choice, "result_request_id": "f" * 32})
    assert unknown.status_code == 409
    assert not (tmp_path / "review.sqlite3").exists()
    with ThreadPoolExecutor(max_workers=2) as workers:
        first_save, second_save = (future.result() for future in [
            workers.submit(client.post, "/v1/controller-decision", json=choice),
            workers.submit(client.post, "/v1/controller-decision", json=choice),
        ])
    assert first_save.status_code == second_save.status_code == 200
    assert first_save.json()["data"] == second_save.json()["data"]
    assert client.post("/v1/controller-decision", json={**choice, "rank": True}).status_code == 422
    assert client.post("/v1/controller-decision", json={**choice, "note": "Changed"}).status_code == 409
    ledger = client.get("/v1/controller-decisions").json()["data"]
    assert [row["decision_id"] for row in ledger] == [first_save.json()["data"]["decision_id"]]
    assert ledger[0]["note"] == "Integration verification" and ledger[0]["rank"] == first.rank
    assert ledger[0]["objective"] == first.objective.value and ledger[0]["station"] == body["station"]
    stale = client.post("/v1/allocation-impact", params={"result_request_id": "f" * 32}, json=body)
    assert stale.status_code == 409 and stale.json()["data"]["code"] == "RESULT_EXPIRED"
    wrong = client.post("/v1/allocation-impact", params={"result_request_id": choice["result_request_id"]},
                        json={**body, "cut_target": body["cut_target"] + 1})
    assert wrong.status_code == 409 and wrong.json()["data"]["code"] == "RESULT_MISMATCH"


def test_local_boundary_and_errors(client, event):
    for host in ("untrusted.invalid", "127.0.0.1:9999", "127.0.0.1:8000/"):
        denied = client.get("/v1/health", headers={"Host": host})
        assert denied.status_code == 403
        assert denied.headers["cache-control"] == "no-store"
        assert denied.headers["x-request-id"] == denied.json()["request_id"]
        assert denied.headers["x-frame-options"] == "DENY"
    assert client.post("/v1/allocate", headers={"Origin": "https://untrusted.invalid"}, json={}).status_code == 403
    assert client.get("/v1/health", headers={"Origin": "http://127.0.0.1:9999"}).status_code == 403
    assert client.get("/v1/health", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/v1/health", headers={"Origin": "http://127.0.0.1:3000"}).status_code == 200
    assert client.post("/v1/allocate", content="{}").status_code == 415
    assert client.post("/v1/allocate", content=b"{}", headers={
        "Content-Type": "application/json", "Content-Encoding": "gzip",
    }).status_code == 415
    assert client.post("/v1/allocate", content=b"{}", headers={
        "Content-Type": "application/json", "Content-Length": "invalid",
    }).status_code == 400
    assert client.post("/v1/allocate", json={"input": "a" * (257 * 1024)}).status_code == 413
    chunked = client.post("/v1/allocate", headers={"Content-Type": "application/json"},
                          content=(b"x" * 65536 for _ in range(5)))
    assert chunked.status_code == 413
    body = request_body(event)
    cutoff = datetime.fromisoformat(body["as_of_utc"]).astimezone(UTC).replace(tzinfo=None).isoformat()
    invalid = client.get("/v1/replay", params={"day": body["day"], "as_of_utc": cutoff})
    assert invalid.status_code == 422
    assert cutoff not in invalid.text
    assert client.get("/v1/overview", params={"day": "2020-01-01"}).status_code == 404
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 200


def test_revision_refuses_replaced_canonical_input(tmp_path):
    source = CanonicalStore.__new__(CanonicalStore)
    source.root = tmp_path
    source._canonical_paths = ("movements.parquet", "timestamps.parquet")
    for filename in source._canonical_paths:
        (tmp_path / filename).write_bytes(b"test input")
    source._pinned_revision = source._fingerprint()
    source.assert_revision()
    (tmp_path / "timestamps.parquet").write_bytes(b"replacement")
    with pytest.raises(CanonicalRevisionChanged):
        source.assert_revision()


def test_incomplete_upload_expires_before_body_parsing(client, monkeypatch):
    monkeypatch.setattr("aeronexus_api.operations.BODY_DEADLINE_SECONDS", 0.025)

    async def request():
        async def stalled_body():
            yield b"{"
            await asyncio.sleep(1)
            yield b"}"

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000") as local:
            return await local.post("/v1/allocate", content=stalled_body(),
                                    headers={"Content-Type": "application/json"})

    result = asyncio.run(request())
    assert result.status_code == 408
    assert result.json()["data"]["code"] == "BODY_TIMEOUT"
    assert client.get("/v1/health").status_code == 200


def test_slot_is_exclusive_and_recovers_after_failure(tmp_path, monkeypatch):
    monkeypatch.setattr("aeronexus_data.resources.require_host_headroom", lambda: None)
    slot = tmp_path / "resource_slot.lock"
    with pytest.raises(RuntimeError), compute_slot(slot):
        with pytest.raises(ResourceUnavailable), compute_slot(slot):
            pytest.fail("A second workload held the machine-wide compute slot")
        raise RuntimeError("interrupted workload")
    with compute_slot(slot):
        assert slot.is_file()


def test_shared_slot_denial_keeps_observed_views_available(client, event, methods, tmp_path, monkeypatch):
    require_core(methods, "allocate_cuts")
    slot = tmp_path / "resource_slot.lock"
    monkeypatch.setattr(app.state.core, "_shared_slot", slot)
    body = request_body(event, target=1)
    with compute_slot(slot):
        unavailable = client.post("/v1/allocate", json=body)
        assert unavailable.status_code == 503
        assert unavailable.json()["data"]["code"] == "CORE_BUSY"
        assert client.get("/v1/overview", params={"day": body["day"]}).status_code == 200
    assert client.post("/v1/allocate", json=body).json()["data"]["status"] == "OK"


def test_missing_data_is_explicit(monkeypatch, tmp_path):
    monkeypatch.setenv("AERONEXUS_CONFIDENTIAL_ROOT", str(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        assert client.get("/v1/health").json()["data"]["canonical"] == "UNAVAILABLE"
        response = client.get("/v1/ready")
        assert response.status_code == 503
        assert response.json()["data"]["code"] == "CANONICAL_UNAVAILABLE"
