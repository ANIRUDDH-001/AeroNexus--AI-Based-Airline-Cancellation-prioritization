"""Write OpenAPI documents. Neither needs confidential data (only the app's route and model definitions).

    python scripts/export_openapi.py --operations          # operations API -> docs/api/operations-openapi.json
    python scripts/export_openapi.py --operations --check  # exit 1 if that committed document is stale
    python scripts/export_openapi.py [--check]             # LEGACY prototype API -> apps/occ/openapi.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
for p in ("packages/core", "packages/data", "packages/datagen", "packages/ml", "apps/api"):
    sys.path.insert(0, str(REPO / p))

OUT = REPO / "apps" / "occ" / "openapi.json"
OPS_OUT = REPO / "docs" / "api" / "operations-openapi.json"


def document(operations: bool = False) -> str:
    if operations:
        from aeronexus_api.operations import app
    else:
        from aeronexus_api.main import app

    return json.dumps(app.openapi(), indent=1, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    ops = "--operations" in argv
    out = OPS_OUT if ops else OUT
    text = document(ops)
    if "--check" in argv:
        current = out.read_text(encoding="utf-8") if out.exists() else ""
        if current != text:
            print(f"{out} is stale: run python scripts/export_openapi.py and npm run api:types in apps/occ")
            return 1
        print(f"{out.name} is current")
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8", newline=chr(10))
    print(f"wrote {out} ({len(json.loads(text)['paths'])} paths)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
