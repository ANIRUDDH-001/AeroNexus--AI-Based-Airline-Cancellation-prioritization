"""Deployment configuration of the operations API boundary (no confidential data needed)."""
import pytest

from aeronexus_api.operations import configured_origins, loopback


def test_default_has_no_extra_origins():
    assert configured_origins("") == frozenset()


def test_exact_origins_are_normalised():
    assert configured_origins(" https://OCC.example.internal ,http://10.0.0.5:3000") == frozenset(
        {"https://occ.example.internal", "http://10.0.0.5:3000"})


@pytest.mark.parametrize("bad", ["*", "https://*.example.com", "ftp://x", "https://x/path", "https://u:p@x",
                                 "example.com", "https://x?q=1"])
def test_wildcards_paths_and_credentials_are_rejected(bad):
    with pytest.raises(ValueError):
        configured_origins(bad)


def test_loopback_requires_known_port_and_bare_origin():
    assert loopback("http://127.0.0.1:3000", {3000})
    assert not loopback("http://127.0.0.1:3001", {3000})
    assert not loopback("http://evil.example:3000", {3000})
    assert not loopback("http://127.0.0.1:3000/x", {3000})


def _checkout():
    from pathlib import Path

    import aeronexus_data.store as store
    return Path(store.__file__).resolve().parents[3]


def test_root_inside_checkout_or_its_workspace_is_refused(monkeypatch, tmp_path):
    from pathlib import Path

    from aeronexus_data.store import confidential_root
    checkout = _checkout()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))  # home unrelated to the checkout
    for bad in (checkout / "data", checkout.parent / "AeroNexus-Confidential"):
        monkeypatch.setenv("AERONEXUS_CONFIDENTIAL_ROOT", str(bad))
        with pytest.raises(ValueError):
            confidential_root()


def test_clone_directly_under_home_can_use_default_root(monkeypatch):
    from pathlib import Path

    from aeronexus_data.store import confidential_root
    checkout = _checkout()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: checkout.parent))
    monkeypatch.setenv("AERONEXUS_CONFIDENTIAL_ROOT", str(checkout.parent / "AeroNexus-Confidential"))
    assert confidential_root() == (checkout.parent / "AeroNexus-Confidential").resolve()
    monkeypatch.setenv("AERONEXUS_CONFIDENTIAL_ROOT", str(checkout / "x"))
    with pytest.raises(ValueError):
        confidential_root()


def test_exported_operations_openapi_is_current():
    """docs/api/operations-openapi.json is the collaborator-facing contract; regenerate with
    `python scripts/export_openapi.py --operations`."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "export_openapi.py"
    spec = importlib.util.spec_from_file_location("export_openapi", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["--operations", "--check"]) == 0
