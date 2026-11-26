"""CoreService façade tests (the surface Codex's API loads): degraded construction, gating and pass-through."""
from __future__ import annotations

from aeronexus_core.contracts.types import (
    Action,
    ActionType,
    CutAllocationRequest,
    ErrorCode,
    ForecastRequest,
    RecoveryRequest,
    ResponseStatus,
    TailProvenance,
)
from aeronexus_core.service import RECON_UNCALIBRATED_NOTE, CoreService

from .core_fixtures import models, registry, rotation
from .fixtures import leg, snapshot


def _svc(card=None, costs=True):
    return CoreService(None, models(), registry() if costs else None, card=card)


def test_from_env_with_empty_root_degrades_without_crashing(tmp_path, monkeypatch):
    monkeypatch.setenv("AERONEXUS_CONFIDENTIAL_ROOT", str(tmp_path))
    svc = CoreService.from_env()
    assert svc.costs is None and svc.models.unavailable
    assert any(n.startswith("COST_REGISTRY_UNAVAILABLE") for n in svc.notes)
    s = rotation()
    r = svc.recommend_recovery(RecoveryRequest(request_id="r", snapshot=s))
    assert r.status == ResponseStatus.ERROR and r.error.code == ErrorCode.MODEL_UNAVAILABLE
    f = svc.forecast(ForecastRequest(request_id="f", snapshot=s))
    assert f.forecasts and f.audit is not None  # documented fallbacks still answer


def test_allocate_cuts_without_costs_is_model_unavailable():
    s = rotation()
    r = _svc(costs=False).allocate_cuts(CutAllocationRequest(request_id="c", snapshot=s, station="AAA",
                                                                window_start_utc=s.as_of_utc,
                                                                window_end_utc=s.legs[-1].std_utc, cut_target=1))
    assert r.status == ResponseStatus.ERROR and r.error.code == ErrorCode.MODEL_UNAVAILABLE


def test_recon_threshold_gating():
    assert _svc().recon_threshold == 0.9
    assert _svc(card={"capability": "AVAILABLE_ESTIMATE", "threshold": 0.55}).recon_threshold == 0.55
    assert _svc(card={"capability": "UNAVAILABLE", "threshold": 0.55}).recon_threshold > 1.0


def _gap():
    return snapshot([leg("A", "AAA", "BBB", 10, tail="T"), leg("X", "BBB", "AAA", 120)], sid="gap")


def test_reconstruct_single_candidate_and_uncalibrated_note():
    r = _svc().reconstruct(_gap())
    a = {x.leg_id: x for x in r.assignments}["X"]
    assert a.tail_id == "T" and not a.abstained and a.provenance == TailProvenance.INFERRED
    assert RECON_UNCALIBRATED_NOTE in r.notes and r.audit is not None


def test_reconstruct_abstention_keeps_confidence_when_capability_unavailable():
    svc = _svc(card={"capability": "UNAVAILABLE", "threshold": 0.55})
    a = {x.leg_id: x for x in svc.reconstruct(_gap()).assignments}["X"]
    assert a.abstained and a.confidence is not None
    s2, n = svc.with_inferred_tails(_gap())
    assert n == 0 and s2 == _gap()  # nothing inferred is acted on


def test_with_inferred_tails_idempotent_and_keeps_snapshot_id():
    svc = _svc()
    s1, n1 = svc.with_inferred_tails(_gap())
    s2, n2 = svc.with_inferred_tails(s1)
    assert n1 == 1 and n2 == 0 and s1 == s2 and s1.snapshot_id == "gap"
    x = {g.leg_id: g for g in s1.legs}["X"]
    assert x.tail_provenance == TailProvenance.INFERRED and x.tail_confidence is not None


def test_simulate_and_recovery_pass_through_with_audit():
    svc = _svc()
    s = rotation()
    sim = svc.simulate(s, [Action(action_type=ActionType.CANCEL_CYCLE, leg_ids=["B", "C"])], "HYBRID_D3C")
    assert sim.snapshot_id == "rot" and sim.kpis["cancelled_by_action"] == 2
    r = svc.recommend_recovery(RecoveryRequest(request_id="r", snapshot=s))
    assert r.status == ResponseStatus.OK and len(r.plans) == 3 and r.audit is not None
    assert all(p.verification.passed for p in r.plans)
    assert svc.context(s) is svc.context(s)  # context cache by snapshot digest
