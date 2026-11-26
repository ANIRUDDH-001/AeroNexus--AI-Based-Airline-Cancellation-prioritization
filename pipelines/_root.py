"""Confidential workspace root for every pipeline (env AERONEXUS_CONFIDENTIAL_ROOT; never inside the repo)."""
from aeronexus_core.forecast.registry import confidential_root

ROOT_DIR = confidential_root()
