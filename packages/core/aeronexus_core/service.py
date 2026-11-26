"""CoreService: the single façade the product API loads (CONTRACT §1; apps/api operations_core.CoreAdapter).

    svc = CoreService.from_env()      # AERONEXUS_CONFIDENTIAL_ROOT (default: the local confidential workspace)
    svc.capabilities()                -> list[Capability]
    svc.reconstruct(snapshot)         -> ReconstructionResponse   (decision-time tail inference r2_sweep_v1)
    svc.forecast(ForecastRequest)     -> ForecastResponse         (H0/H1/H1R/H2, calibrated intervals, decomposition)
    svc.simulate(snapshot, actions, mode="HYBRID_D3C", n_scenarios=0, seed=0) -> SimulationResult
    svc.allocate_cuts(CutAllocationRequest)   -> CutAllocationResponse (exact allocator, top-3 plans)
    svc.recommend_recovery(RecoveryRequest)   -> RecoveryResponse      (experimental, verified plans only)

Loading never raises on a missing artifact: missing models are listed in `unavailable` and the documented fallback chain
is used (engine.ServingModels). A missing cost registry makes allocate_cuts / recommend_recovery answer a structured
MODEL_UNAVAILABLE error. Invalid input is never silent: structured errors where the response type carries one;
`simulate` (SimulationResult has no error field) raises CoreInputError (code, message, details) - a product adapter that
catches every exception generically will surface it as a core failure, not as a user refusal (INTEGRATION_ISSUES).
recommend_recovery applies gated tail inference (with_inferred_tails) before searching; forecast and simulate use the
snapshot exactly as given, so re-simulating a recovery plan on the raw snapshot can differ (documented in CONTRACT).
Thread safety: the per-snapshot context cache is guarded by a lock; contexts are read-only after construction.
Everything stays local: no network access, no telemetry.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from datetime import date
from pathlib import Path

from aeronexus_core.allocation.service import allocate_cuts as _allocate_cuts
from aeronexus_core.capability.registry import capabilities as _capabilities
from aeronexus_core.contracts.types import (
    Action,
    CoreError,
    CutAllocationRequest,
    CutAllocationResponse,
    ErrorCode,
    ForecastRequest,
    ForecastResponse,
    NetworkSnapshot,
    ReconstructionResponse,
    RecoveryRequest,
    RecoveryResponse,
    ResponseStatus,
    SimulationResult,
)
from aeronexus_core.costs.registry import CostRegistry
from aeronexus_core.engine import BoundedCache, ServingModels, SnapshotContext, build_context
from aeronexus_core.forecast.registry import ModelRegistry, confidential_root
from aeronexus_core.forecast.service import forecast as _forecast
from aeronexus_core.network import reconstruct as _rec
from aeronexus_core.network.simulate import CoreInputError
from aeronexus_core.network.simulate import simulate as _simulate
from aeronexus_core.provenance import audited, digest
from aeronexus_core.recovery.search import recommend_recovery as _recover

CTX_CACHE = 4       # snapshot contexts (each holds prepared arrays + the deterministic simulation)
DAY_CACHE = 8       # per-ops-date history statistics and rotation priors (a workbench session touches a few days)
RECON_UNCALIBRATED_NOTE = ("confidence is a softmax posterior compounded along the chain, NOT a calibrated probability "
                           "(E-CORE-06: underconfident, ECE about 0.23); the threshold was chosen on calibration days for "
                           ">= 0.90 conditional accuracy and checked on disjoint evaluation days")


class CoreService:
    def __init__(self, root: Path | None, models: ServingModels, costs: CostRegistry | None, history=None,
                 rotation_history=None, card: dict | None = None, threads: int = 4, notes: list[str] | None = None):
        self.root = root
        self.models = models
        self.costs = costs
        self.history = history
        self.rotation_history = rotation_history
        self.card = card
        self.threads = threads
        self.notes = list(notes or [])
        self._lock = threading.Lock()
        self._ctx: OrderedDict[str, SnapshotContext] = OrderedDict()
        # Bounded (finding C): the service runs for days and requests can name any date in the dataset.
        self._hist: BoundedCache = BoundedCache(DAY_CACHE)
        self._priors: BoundedCache = BoundedCache(DAY_CACHE)

    # ------------------------------------------------------------------ construction
    @classmethod
    def from_env(cls, threads: int = 4) -> CoreService:
        root = confidential_root()
        notes = []
        reg = ModelRegistry(root=root)
        try:
            models = ServingModels.load(reg)
        except (OSError, ValueError, KeyError) as e:  # no CURRENT.json at all -> every model unavailable
            models = ServingModels(unavailable={"serving_set": f"{type(e).__name__}"})
            notes.append("MODEL_UNAVAILABLE: serving set could not be read; H0/history fallbacks only")
        try:
            costs = CostRegistry.load()
        except (OSError, ValueError) as e:
            costs = None
            notes.append(f"COST_REGISTRY_UNAVAILABLE: {type(e).__name__}")
        try:
            card = _rec.load_method_card(root) if reg.bundle_report().ok else None
        except (OSError, ValueError):
            card = None
        if not reg.bundle_report().ok:
            notes.append(f"MODEL_UNAVAILABLE: {reg.bundle_report().summary()}")
        try:
            from aeronexus_core.adapters import canonical
        except ImportError as e:  # parquet engine missing in this interpreter -> no history, documented fallbacks
            canonical = None
            notes.append(f"NO_HISTORY_BACKEND: {type(e).__name__}")

        def history(d: date):
            if canonical is None:
                return None
            try:
                return canonical.history_for_day(d)
            except (OSError, ValueError, KeyError, ImportError):
                return None

        def rotation(d: date):
            if canonical is None:
                return None
            try:
                return canonical.rotation_history_for_day(d)
            except (OSError, ValueError, KeyError, ImportError):
                return None

        return cls(root, models, costs, history, rotation, card, threads, notes)

    # ------------------------------------------------------------------ helpers
    @property
    def recon_threshold(self) -> float:
        if self.card is None:
            return _rec.DEFAULT_THRESHOLD
        if self.card.get("capability") != "AVAILABLE_ESTIMATE":
            return 1.01  # capability unavailable: nothing inferred is ever acted on
        return float(self.card["threshold"])

    def context(self, s: NetworkSnapshot) -> SnapshotContext:
        key = digest(s)
        with self._lock:
            if key in self._ctx:
                self._ctx.move_to_end(key)
                return self._ctx[key]
            ctx = build_context(s, self.models, self.history, threads=self.threads, hist_cache=self._hist)
            ctx.notes.extend(n for n in self.notes if n not in ctx.notes)
            self._ctx[key] = ctx
            while len(self._ctx) > CTX_CACHE:
                self._ctx.popitem(last=False)
            return ctx

    def cache_stats(self) -> dict[str, int]:
        with self._lock:
            return {"contexts": len(self._ctx), "history_days": len(self._hist), "prior_days": len(self._priors),
                    "derived_entries": sum(len(c.cache) for c in self._ctx.values())}

    def _priors_for(self, d: date):
        with self._lock:
            if d not in self._priors:
                H = self.rotation_history(d) if self.rotation_history else None
                self._priors[d] = _rec.RotationPriors.from_history(H, d) if H is not None and len(H) else None
            return self._priors[d]

    def with_inferred_tails(self, s: NetworkSnapshot) -> tuple[NetworkSnapshot, int]:
        """Snapshot with decision-time tail inference applied to tail-less SCHEDULED legs, only where the assignment is
        not abstained at the validated threshold (provenance INFERRED, confidence kept). Idempotent; snapshot_id kept."""
        if not any(g.tail_id is None and g.status.value == "SCHEDULED" for g in s.legs):
            return s, 0
        rec = _rec.reconstruct(s, self._priors_for(s.ops_date), threshold=self.recon_threshold, card=self.card,
                               use_type=False)
        take = {a.leg_id: a for a in rec.assignments if not a.abstained and a.tail_id is not None}
        if not take:
            return s, 0
        from aeronexus_core.contracts.types import TailProvenance
        legs = [g.model_copy(update={"tail_id": take[g.leg_id].tail_id, "tail_provenance": TailProvenance.INFERRED,
                                     "tail_confidence": take[g.leg_id].confidence})
                if g.leg_id in take and g.tail_id is None else g for g in s.legs]
        return s.model_copy(update={"legs": legs}), len(take)

    # ------------------------------------------------------------------ operations
    def runtime_overrides(self) -> dict:
        """Capability status derived from what this instance actually loaded (finding B: never AVAILABLE when the
        advertised operation cannot execute). AVAILABLE = full method; PARTIAL = runs on a documented fallback or with
        a stated limitation; UNAVAILABLE = the operation refuses."""
        from aeronexus_core.contracts.types import CapabilityStatus as CS
        m, o = self.models, {}
        missing = sorted(k for k in m.unavailable if k != "serving_bundle")
        bundle = m.unavailable.get("serving_bundle")
        why = (f"serving bundle not verified ({bundle[:120]})" if bundle else
               ("missing: " + ", ".join(missing)) if missing else "")
        no_hist = self.history is None
        if m.hybrid and m.d1 is not None and m.cal_d3 is not None and m.cal_d1 is not None and not no_hist:
            o["delay_forecast"] = (CS.AVAILABLE, "D3c hybrid / D1 day-ahead models with grouped conformal intervals")
        else:
            chain = ("D3c hybrid" if m.hybrid else "physical rule only" if m.phys is not None
                     else "no tail-chain model: trailing-history H0 means only")
            o["delay_forecast"] = (CS.PARTIAL, f"FALLBACK: {chain}; {why or 'all models loaded'}"
                                   + ("; no history backend (H0 features missing, confidence LOW)" if no_hist else ""))
        if m.hybrid:
            o["network_simulation"] = (CS.AVAILABLE, "Tail-chain delay propagation (D3c hybrid residual on the physical rule)")
        elif m.phys is not None:
            o["network_simulation"] = (CS.PARTIAL, f"FALLBACK: physical rule without the D3c residual; {why}")
        else:
            o["network_simulation"] = (CS.UNAVAILABLE, f"No verified propagation parameters; {why or 'phys missing'}")
        if self.costs is None:
            o["cut_allocation"] = (CS.UNAVAILABLE, "Cost registry unavailable: the objective cannot be evaluated")
            o["cost_semantics"] = (CS.UNAVAILABLE, "Cost registry unavailable")
            o["network_recovery"] = (CS.UNAVAILABLE, "Cost registry unavailable")
        elif o["network_simulation"][0] == CS.UNAVAILABLE:
            o["network_recovery"] = (CS.UNAVAILABLE, "Network simulation unavailable: " + o["network_simulation"][1])
        if self.card is None:
            o["aircraft_rotation"] = (CS.PARTIAL, "Observed tails; R2 inference at the conservative default threshold "
                                                  f"{_rec.DEFAULT_THRESHOLD} (reliability method card missing)")
        elif self.card.get("capability") != "AVAILABLE_ESTIMATE":
            o["aircraft_rotation"] = (CS.PARTIAL, "Observed tails only: R2 inference disabled by its method card")
        return o

    def capabilities(self):
        return _capabilities(self.runtime_overrides())

    def reconstruct(self, snapshot: NetworkSnapshot) -> ReconstructionResponse:
        with audited("reconstruct", snapshot, {"snapshot_id": snapshot.snapshot_id, "data_version": snapshot.data_version}) as box:
            pri = self._priors_for(snapshot.ops_date)
            resp = _rec.reconstruct(snapshot, pri, threshold=self.recon_threshold, card=self.card, use_type=False)
            notes = list(resp.notes)
            if pri is None:
                notes.append("NO_ROTATION_HISTORY: line/weekly priors unavailable; base prior only")
            if self.card is None:
                notes.append("RELIABILITY_NOT_MEASURED: method card missing; conservative threshold "
                             f"{_rec.DEFAULT_THRESHOLD} applied")
            notes.append(RECON_UNCALIBRATED_NOTE)
            resp = resp.model_copy(update={"notes": notes})
            box["outputs"] = [(a.leg_id, a.tail_id, a.abstained) for a in resp.assignments]
        resp.audit = box["audit"]
        return resp

    def forecast(self, req: ForecastRequest) -> ForecastResponse:
        with audited("forecast", req, {"snapshot_id": req.snapshot.snapshot_id, "data_version": req.snapshot.data_version}) as box:
            ctx = self.context(req.snapshot)
            box["prov"].update(ctx.provenance_kw())
            resp = _forecast(req, ctx)
            box["notes"].extend(ctx.notes)
            if self.models.unavailable:
                box["notes"].append("MODEL_UNAVAILABLE: " + ", ".join(sorted(self.models.unavailable)))
            box["outputs"] = [(f.leg_id, f.expected_dep_delay) for f in resp.forecasts] if resp.forecasts else None
        resp.audit = box["audit"]
        return resp

    def simulate(self, snapshot: NetworkSnapshot, actions: list[Action] | None = None, mode: str = "HYBRID_D3C",
                 n_scenarios: int = 0, seed: int = 0) -> SimulationResult:
        ctx = self.context(snapshot)
        pmax = None
        if self.costs is not None:
            try:
                from aeronexus_core.costs.delay import DelayParams
                from aeronexus_core.costs.registry import interpretation
                pmax = DelayParams.from_interpretation(interpretation(self.costs, "experimental_delay_cancel_v1")).max_delay_min
            except (KeyError, ValueError):
                pmax = None
        return _simulate(ctx, list(actions or []), mode=mode, n_scenarios=n_scenarios, seed=seed, policy_max_delay=pmax)

    def allocate_cuts(self, req: CutAllocationRequest) -> CutAllocationResponse:
        if self.costs is None:
            return CutAllocationResponse(status=ResponseStatus.ERROR, capabilities=self.capabilities(),
                                         error=CoreError(code=ErrorCode.MODEL_UNAVAILABLE, message="cost registry unavailable"))
        resp = _allocate_cuts(req, self.costs)
        resp.capabilities = self.capabilities()
        return resp

    def recommend_recovery(self, req: RecoveryRequest) -> RecoveryResponse:
        if self.costs is None:
            return RecoveryResponse(status=ResponseStatus.ERROR, capabilities=self.capabilities(),
                                    error=CoreError(code=ErrorCode.MODEL_UNAVAILABLE, message="cost registry unavailable"))
        t0 = time.perf_counter()
        with audited("recommend_recovery", req, {"snapshot_id": req.snapshot.snapshot_id,
                                                 "data_version": req.snapshot.data_version,
                                                 "cost_interpretation_id": req.cost_interpretation_id,
                                                 "cost_registry_hash": self.costs.digest}) as box:
            snap, n_inf = self.with_inferred_tails(req.snapshot)
            if n_inf:
                box["notes"].append(f"INFERRED_TAILS: {n_inf} tail-less scheduled legs given r2_sweep_v1 tails at confidence "
                                    f">= {self.recon_threshold:g} (estimates; {RECON_UNCALIBRATED_NOTE})")
                req = req.model_copy(update={"snapshot": snap})
            ctx = self.context(req.snapshot)
            box["prov"].update(ctx.provenance_kw())
            resp = _recover(req, ctx, self.costs, self.recon_threshold,
                            pair_reliability=(self.card or {}).get("pair_reliability"), t_start=t0)
            box["notes"].extend(ctx.notes)
            box["outputs"] = [[a.key() for a in p.actions] for p in resp.plans]
        resp.audit = box["audit"]
        resp.capabilities = self.capabilities()
        return resp


__all__ = ["CoreService", "CoreInputError"]
