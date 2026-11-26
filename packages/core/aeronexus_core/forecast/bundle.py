"""Serving-bundle integrity manifest (ST-04): fail closed unless every serving artifact matches a pinned digest.

<root>/models/serving/MANIFEST.json = {"set_version": str, "algorithm": "sha256", "files": {relpath: hexdigest}}

The REQUIRED set is derived from CURRENT.json, not from the manifest, so a manifest that silently omits a file fails:
  CURRENT.json (pins model versions, calibration table ids and the physical-rule parameters m/a/c),
  <model>/<version>/model.txt and meta.json (meta carries the feature-schema hash checked against code),
  calibration/<table>.json and, where present, calibration/<table>.reliability.json,
  reconstruction/r2_sweep_v1.json when present.
A missing manifest, a set_version mismatch, an uncovered required file, a missing file or any digest mismatch makes
the whole serving set unavailable. This protects against accidental replacement or partial copies, not against a
party able to rewrite both the artifacts and the manifest.

Operator CLI (after a deliberate promotion):
    python -m aeronexus_core.forecast.bundle --verify | --write
"""
from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

MANIFEST = "MANIFEST.json"
RECON_CARD = "reconstruction/r2_sweep_v1.json"


def sha256_full(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


_HEX64 = frozenset("0123456789abcdef")


def _plain(name) -> bool:
    return isinstance(name, str) and bool(name) and not any(x in name for x in ("/", "\\", ".."))


def current_errors(cur) -> list[str]:
    """Structural validation of CURRENT.json (types only; artifact existence is checked by the digest pass)."""
    if not isinstance(cur, dict):
        return [f"CURRENT.json is a {type(cur).__name__}, expected an object"]
    errs = []
    sv = cur.get("set_version")
    if not isinstance(sv, str) or not sv:
        errs.append("CURRENT.json set_version missing or not a string")
    for k, v in cur.items():
        if k in ("set_version", "calibration", "phys"):
            continue
        if not (_plain(k) and _plain(v)):
            errs.append(f"CURRENT.json entry {k!s:.40} is not a plain model-id -> version string")
    cal = cur.get("calibration", {})
    if not isinstance(cal, dict) or not all(_plain(k) and _plain(t) for k, t in cal.items()):
        errs.append("CURRENT.json calibration is not an object of table-id strings")
    ph = cur.get("phys")
    if ph is not None and not (isinstance(ph, dict) and all(
            isinstance(ph.get(x), (int, float)) and not isinstance(ph.get(x), bool) for x in ("m", "a", "c"))):
        errs.append("CURRENT.json phys must be an object with numeric m, a, c")
    return errs


def manifest_errors(man) -> list[str]:
    if not isinstance(man, dict):
        return [f"{MANIFEST} is a {type(man).__name__}, expected an object"]
    files = man.get("files")
    if not isinstance(files, dict):
        return [f"{MANIFEST} files is not an object"]
    bad = [str(k)[:40] for k, v in files.items()
           if not (isinstance(k, str) and isinstance(v, str) and len(v) == 64 and set(v) <= _HEX64)]
    return [f"{MANIFEST} entries without a sha256 hex digest: {', '.join(bad[:4])}"] if bad else []


def required_files(serving_dir: Path, cur: dict) -> list[str]:
    req = ["CURRENT.json"]
    for k, v in cur.items():
        if isinstance(v, str) and k != "set_version":  # model_id -> version
            req += [f"{k}/{v}/model.txt", f"{k}/{v}/meta.json"]
    for table in (cur.get("calibration") or {}).values():
        req.append(f"calibration/{table}.json")
        if (serving_dir / "calibration" / f"{table}.reliability.json").exists():
            req.append(f"calibration/{table}.reliability.json")
    if (serving_dir / RECON_CARD).exists():
        req.append(RECON_CARD)
    return sorted(set(req))


@dataclass
class BundleReport:
    ok: bool
    set_version: str | None
    checked: int = 0
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (f"serving bundle {self.set_version}: {self.checked} files verified" if self.ok
                else f"serving bundle UNVERIFIED ({len(self.errors)} problem(s)): " + "; ".join(self.errors[:4]))


def verify_bundle(serving_dir: Path) -> BundleReport:
    serving_dir = Path(serving_dir)
    cp, mp = serving_dir / "CURRENT.json", serving_dir / MANIFEST
    if not cp.exists():
        return BundleReport(False, None, errors=["CURRENT.json missing"])
    try:
        cur = json.loads(cp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return BundleReport(False, None, errors=[f"CURRENT.json unreadable: {type(e).__name__}"])
    cerr = current_errors(cur)
    if cerr:
        return BundleReport(False, None, errors=cerr)
    sv = cur.get("set_version")
    if not mp.exists():
        return BundleReport(False, sv, errors=[f"{MANIFEST} missing (no pinned digests)"])
    try:
        man = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return BundleReport(False, sv, errors=[f"{MANIFEST} unreadable: {type(e).__name__}"])
    merr = manifest_errors(man)
    if merr:
        return BundleReport(False, sv, errors=merr)
    files = dict(man["files"])
    errs = []
    if man.get("algorithm") != "sha256":
        errs.append("manifest algorithm is not sha256")
    if man.get("set_version") != sv:
        errs.append(f"manifest set_version {man.get('set_version')} != CURRENT {sv}")
    errs += [f"{rel} not covered by manifest" for rel in required_files(serving_dir, cur) if rel not in files]
    n, base = 0, serving_dir.resolve()
    for rel, want in sorted(files.items()):
        try:
            p = (serving_dir / rel).resolve()
        except (OSError, ValueError):
            errs.append(f"{rel[:40]} unresolvable path")
            continue
        if base not in p.parents:
            errs.append(f"{rel} outside serving dir")
        elif not p.exists():
            errs.append(f"{rel} missing")
        elif sha256_full(p) != want:
            errs.append(f"{rel} digest mismatch")
        else:
            n += 1
    return BundleReport(not errs, sv, n, errs)


def write_manifest(serving_dir: Path) -> dict:
    serving_dir = Path(serving_dir)
    cur = json.loads((serving_dir / "CURRENT.json").read_text(encoding="utf-8"))
    rels = required_files(serving_dir, cur)
    missing = [r for r in rels if not (serving_dir / r).exists()]
    if missing:
        raise FileNotFoundError(f"cannot pin a bundle with missing files: {missing}")
    man = {"set_version": cur.get("set_version"), "algorithm": "sha256",
           "files": {r: sha256_full(serving_dir / r) for r in rels}}
    (serving_dir / MANIFEST).write_text(json.dumps(man, indent=1, sort_keys=True), encoding="utf-8")
    return man


if __name__ == "__main__":  # pragma: no cover
    from aeronexus_core.forecast.registry import confidential_root

    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--verify", action="store_true")
    g.add_argument("--write", action="store_true")
    ap.add_argument("--serving-dir", default=None)
    a = ap.parse_args()
    d = Path(a.serving_dir) if a.serving_dir else confidential_root() / "models" / "serving"
    if a.write:
        m = write_manifest(d)
        print(f"pinned {len(m['files'])} files for {m['set_version']}")
    r = verify_bundle(d)
    print(r.summary())
    raise SystemExit(0 if r.ok else 1)
