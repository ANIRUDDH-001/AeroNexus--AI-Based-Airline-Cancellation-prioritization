"""ST-04: serving-bundle manifest fails closed. Uses a throw-away bundle of placeholder files in tmp_path (no models)."""
from __future__ import annotations

import json

import pytest

from aeronexus_core.engine import ServingModels
from aeronexus_core.forecast.bundle import MANIFEST, required_files, verify_bundle, write_manifest
from aeronexus_core.forecast.registry import ModelRegistry, ModelUnavailable

CUR = {"m1": "v1", "calibration": {"m1": "m1__cal", "phys": "phys__cal"},
       "phys": {"m": 40, "a": 1.0, "c": -5.0}, "set_version": "fixture-set"}


@pytest.fixture()
def bundle(tmp_path):
    d = tmp_path / "models" / "serving"
    (d / "m1" / "v1").mkdir(parents=True)
    (d / "calibration").mkdir()
    (d / "reconstruction").mkdir()
    (d / "CURRENT.json").write_text(json.dumps(CUR), encoding="utf-8")
    (d / "m1" / "v1" / "model.txt").write_text("placeholder model", encoding="utf-8")
    (d / "m1" / "v1" / "meta.json").write_text("{}", encoding="utf-8")
    (d / "calibration" / "m1__cal.json").write_text("{}", encoding="utf-8")
    (d / "calibration" / "m1__cal.reliability.json").write_text('{"n": 1}', encoding="utf-8")
    (d / "calibration" / "phys__cal.json").write_text("{}", encoding="utf-8")
    (d / "reconstruction" / "r2_sweep_v1.json").write_text('{"threshold": 0.55}', encoding="utf-8")
    write_manifest(d)
    return d


def test_required_set_covers_every_serving_artifact(bundle):
    req = required_files(bundle, CUR)
    assert req == sorted(["CURRENT.json", "m1/v1/model.txt", "m1/v1/meta.json", "calibration/m1__cal.json",
                          "calibration/m1__cal.reliability.json", "calibration/phys__cal.json",
                          "reconstruction/r2_sweep_v1.json"])
    assert verify_bundle(bundle).ok


@pytest.mark.parametrize("rel", ["CURRENT.json", "m1/v1/model.txt", "m1/v1/meta.json", "calibration/m1__cal.json",
                                 "calibration/m1__cal.reliability.json", "reconstruction/r2_sweep_v1.json"])
def test_any_changed_byte_fails_closed(bundle, rel):
    p = bundle / rel
    p.write_bytes(p.read_bytes() + b" ")
    r = verify_bundle(bundle)
    assert not r.ok and any(rel in e for e in r.errors)


def test_physical_parameter_edit_fails(bundle):
    cur = dict(CUR, phys={"m": 41, "a": 1.0, "c": -5.0})
    (bundle / "CURRENT.json").write_text(json.dumps(cur), encoding="utf-8")
    assert not verify_bundle(bundle).ok


def test_missing_manifest_missing_file_and_omitted_coverage_fail(bundle):
    man = json.loads((bundle / MANIFEST).read_text(encoding="utf-8"))
    del man["files"]["calibration/m1__cal.reliability.json"]
    (bundle / MANIFEST).write_text(json.dumps(man), encoding="utf-8")
    assert "not covered" in " ".join(verify_bundle(bundle).errors)
    write_manifest(bundle)
    (bundle / "calibration" / "phys__cal.json").unlink()
    assert "missing" in " ".join(verify_bundle(bundle).errors)
    (bundle / MANIFEST).unlink()
    assert not verify_bundle(bundle).ok


def test_set_version_and_path_escape_fail(bundle):
    man = json.loads((bundle / MANIFEST).read_text(encoding="utf-8"))
    man["set_version"] = "other"
    man["files"]["../../outside.txt"] = "0" * 64
    (bundle / MANIFEST).write_text(json.dumps(man), encoding="utf-8")
    errs = " ".join(verify_bundle(bundle).errors)
    assert "set_version" in errs and "outside serving dir" in errs


def test_registry_and_serving_models_fail_closed(bundle):
    root = bundle.parent.parent
    (bundle / "calibration" / "m1__cal.reliability.json").write_text('{"n": 2}', encoding="utf-8")
    reg = ModelRegistry(root=root)
    with pytest.raises(ModelUnavailable):
        reg.load("m1")
    with pytest.raises(ModelUnavailable):
        reg.calibration("m1__cal")
    m = ServingModels.load(ModelRegistry(root=root))
    assert m.phys is None and m.cal_d3 is None and m.cal_phys is None and "serving_bundle" in m.unavailable
