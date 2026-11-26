"""Confidential workspace root for every pipeline and research script (aeronexus_core.paths: env
AERONEXUS_CONFIDENTIAL_ROOT, default <home>/AeroNexus-Confidential; refused inside the checkout or synced folders)."""
from aeronexus_core.paths import confidential_root

ROOT_DIR = confidential_root()
