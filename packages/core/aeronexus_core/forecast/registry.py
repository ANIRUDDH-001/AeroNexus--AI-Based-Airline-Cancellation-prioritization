"""Versioned local model registry.

Artifacts live OUTSIDE the repo (confidential root):
    <root>/models/serving/<model_id>/<version>/model.txt   LightGBM text model
    <root>/models/serving/<model_id>/<version>/meta.json   training metadata (see REQUIRED_META)
    <root>/models/serving/calibration/<table_id>.json        residual calibration tables
    <root>/models/serving/CURRENT.json                       {model_id: version, "calibration": {...}}
Models are loaded once and cached; every artifact is fingerprinted (sha256 of the file) and the fingerprint is
checked against meta.json so that a silently replaced file is detected.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aeronexus_core.forecast.calibration import ResidualTable
from aeronexus_core.forecast.features import FEATURE_SETS, feature_schema_hash

DEFAULT_ROOT = Path(r"C:\Users\ANIRUDDH\AeroNexus-Confidential")
REQUIRED_META = ["model_id", "version", "task", "objective", "features_num", "features_cat", "categories",
                 "train_window", "feature_schema_hash", "lightgbm_version", "fingerprint"]


def confidential_root() -> Path:
    return Path(os.environ.get("AERONEXUS_CONFIDENTIAL_ROOT", str(DEFAULT_ROOT)))


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


class ModelUnavailable(RuntimeError):
    pass


@dataclass
class LoadedModel:
    model_id: str
    version: str
    meta: dict[str, Any]
    booster: Any  # lightgbm.Booster
    path: Path

    @property
    def fingerprint(self) -> str:
        return self.meta["fingerprint"]

    @property
    def categories(self) -> dict[str, list]:
        return self.meta["categories"]

    def predict(self, X, threads: int = 4):
        return self.booster.predict(X, num_threads=threads)


@dataclass
class ModelRegistry:
    root: Path = field(default_factory=confidential_root)
    _cache: dict[str, LoadedModel] = field(default_factory=dict)
    _cal: dict[str, ResidualTable] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _bundle: Any = None

    @property
    def serving_dir(self) -> Path:
        return self.root / "models" / "serving"

    def bundle_report(self):
        """ST-04: verify the pinned serving-bundle manifest once per registry instance (fail closed)."""
        with self._lock:
            if self._bundle is None:
                from aeronexus_core.forecast.bundle import verify_bundle

                self._bundle = verify_bundle(self.serving_dir)
            return self._bundle

    def require_bundle(self) -> None:
        r = self.bundle_report()
        if not r.ok:
            raise ModelUnavailable(r.summary())

    def current(self) -> dict[str, Any]:
        p = self.serving_dir / "CURRENT.json"
        if not p.exists():
            return {}
        return json.loads(p.read_text(encoding="utf-8"))

    def load(self, model_id: str, version: str | None = None) -> LoadedModel:
        version = version or self.current().get(model_id)
        if version is None:
            raise ModelUnavailable(f"no current version for {model_id}")
        self.require_bundle()
        key = f"{model_id}@{version}"
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            d = self.serving_dir / model_id / version
            mp, metap = d / "model.txt", d / "meta.json"
            if not mp.exists() or not metap.exists():
                raise ModelUnavailable(f"artifact missing: {d}")
            meta = json.loads(metap.read_text(encoding="utf-8"))
            miss = [k for k in REQUIRED_META if k not in meta]
            if miss:
                raise ModelUnavailable(f"{key}: meta missing {miss}")
            fp = sha256_file(mp)
            if fp != meta["fingerprint"]:
                raise ModelUnavailable(f"{key}: fingerprint mismatch {fp} != {meta['fingerprint']}")
            if model_id in FEATURE_SETS and meta["feature_schema_hash"] != feature_schema_hash(model_id):
                raise ModelUnavailable(f"{key}: feature schema mismatch")
            import lightgbm as lgb

            want = meta.get("lightgbm_version")
            if want and lgb.__version__ != want:  # parity (E-049) was verified only with the training version
                raise ModelUnavailable(f"{key}: lightgbm {lgb.__version__} installed, model trained and parity-verified "
                                       f"with {want}; install aeronexus-core[serving]")
            b = lgb.Booster(model_file=str(mp))
            m = LoadedModel(model_id, version, meta, b, mp)
            self._cache[key] = m
            return m

    def try_load(self, model_id: str) -> tuple[LoadedModel | None, str | None]:
        try:
            return self.load(model_id), None
        except (ModelUnavailable, ImportError, OSError) as e:
            return None, str(e)

    def calibration(self, table_id: str | None = None, model_id: str = "d3c_hybrid") -> ResidualTable | None:
        table_id = table_id or self.current().get("calibration", {}).get(model_id)
        if table_id is None:
            return None
        self.require_bundle()
        with self._lock:
            if table_id not in self._cal:
                p = self.serving_dir / "calibration" / f"{table_id}.json"
                if not p.exists():
                    return None
                t = ResidualTable.from_json(p.read_text(encoding="utf-8"))
                rel = self.serving_dir / "calibration" / f"{table_id}.reliability.json"
                if rel.exists():  # measured reliability evidence (E-CORE-09) kept beside, never inside, the table
                    t.meta["reliability"] = json.loads(rel.read_text(encoding="utf-8"))
                self._cal[table_id] = t
            return self._cal[table_id]
