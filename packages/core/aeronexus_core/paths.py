"""The single resolver for the local confidential workspace (finding F: no machine-specific paths in code).

    AERONEXUS_CONFIDENTIAL_ROOT   explicit root (any platform; ~ and env vars are expanded)
    default                       <home>/AeroNexus-Confidential

The root is refused (ValueError) when it lies inside the code checkout, inside a OneDrive folder, or inside the folder
that holds the checkout (which may be cloud-synced) unless that folder is the home directory or one of its ancestors.
Every package (core, data, API, pipelines, research scripts) resolves the root through this function.
"""
from __future__ import annotations

import os
from pathlib import Path

ENV = "AERONEXUS_CONFIDENTIAL_ROOT"
DEFAULT_DIRNAME = "AeroNexus-Confidential"


def checkout_dir() -> Path | None:
    """Repository root when running from a source checkout (editable install); None for an installed package."""
    for parent in Path(__file__).resolve().parents:
        if (parent / "packages" / "core" / "aeronexus_core").is_dir() and (parent / "pyproject.toml").is_file():
            return parent
    return None


def confidential_root(check: bool = True) -> Path:
    raw = os.environ.get(ENV, "").strip()
    root = Path(os.path.expandvars(os.path.expanduser(raw))) if raw else Path.home() / DEFAULT_DIRNAME
    root = root.resolve()
    if not check:
        return root
    excluded = [Path(p).resolve() for k, p in os.environ.items() if k.lower().startswith("onedrive") and p]
    checkout = checkout_dir()
    if checkout is not None:
        excluded.append(checkout)
        home = Path.home().resolve()
        if checkout.parent != home and not home.is_relative_to(checkout.parent):
            excluded.append(checkout.parent)
    if any(root == p or root.is_relative_to(p) for p in excluded):
        raise ValueError("Configure a confidential root outside the code workspace and synced folders "
                         f"(set {ENV}).")
    return root
