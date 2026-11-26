"""Product adapter for the shared core service. The legacy engine is never loaded here."""

from __future__ import annotations

from importlib import import_module
from logging import getLogger
from pathlib import Path
from threading import BoundedSemaphore
from typing import Any

from pydantic import BaseModel

from aeronexus_core.contracts.types import CutAllocationRequest, CutAllocationResponse
from aeronexus_data.resources import ResourceUnavailable, compute_slot
from aeronexus_data.store import CanonicalStore


class CoreUnavailable(Exception):
    def __init__(self, operation: str):
        super().__init__(operation)
        self.operation = operation


class CoreBusy(Exception):
    pass


class CoreAdapter:
    def __init__(self) -> None:
        self.service: Any = None
        self._allocator: Any = None
        self._slot = BoundedSemaphore(1)
        self._shared_slot: Path | None = None
        self.load_status = "NOT_READY"

    def load(self, source: CanonicalStore, shared_slot: Path) -> None:
        self._shared_slot = shared_slot
        try:
            with compute_slot(shared_slot):
                module = import_module("aeronexus_core.service")
                self.service = module.CoreService.from_env()
                # Supply bounded parquet projections and only outcomes observable before day-open.
                self.service.history = source.history_frame
                self.service.rotation_history = source.rotation_history_frame
        except Exception as error:
            # Artifact and path details stay off the HTTP surface and shared logs.
            getLogger(__name__).info("Core facade not available at startup (%s).", type(error).__name__)
        else:
            self.load_status = "LOADED"
        if not callable(getattr(self.service, "allocate_cuts", None)):
            self._load_allocator(source.file("data/canonical/costs_v1.json"))

    def _load_allocator(self, costs_path: Path) -> None:
        # Temporary integration of the completed core allocator while the shared façade is in progress.
        try:
            allocation = import_module("aeronexus_core.allocation.service")
            costs = import_module("aeronexus_core.costs.registry").CostRegistry.load(costs_path)
            capabilities = import_module("aeronexus_core.capability.registry")
        except (ImportError, OSError, ValueError):
            return

        class Allocator:
            def allocate_cuts(self, request: CutAllocationRequest) -> CutAllocationResponse:
                return allocation.allocate_cuts(request, costs)

            def capabilities(self):
                return capabilities.capabilities()

        self._allocator = Allocator()
        if self.service is None:
            self.load_status = "ALLOCATION_MODULE"

    def _method(self, operation: str):
        method = getattr(self.service, operation, None)
        return method if callable(method) else getattr(self._allocator, operation, None)

    def connected(self, operation: str) -> bool:
        return callable(self._method(operation))

    def capabilities(self):
        operation = self._method("capabilities")
        return operation() if operation else []

    def call(self, operation: str, model: type[BaseModel], *arguments: Any) -> BaseModel:
        return model.model_validate(self.execute(operation, *arguments))

    def execute(self, operation: str, *arguments: Any):
        method = self._method(operation)
        if not callable(method):
            raise CoreUnavailable(operation)
        if not self._slot.acquire(blocking=False):
            raise CoreBusy
        try:
            if self._shared_slot is None:
                raise CoreUnavailable(operation)
            with compute_slot(self._shared_slot):
                return method(*arguments)
        except ResourceUnavailable as error:
            raise CoreBusy(str(error)) from None
        except NotImplementedError:
            raise CoreUnavailable(operation) from None
        finally:
            self._slot.release()
