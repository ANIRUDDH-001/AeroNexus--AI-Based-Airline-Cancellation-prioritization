"""The operational product never imports the legacy synthetic prototype (static, transitive import check,
including importlib.import_module calls with literal names)."""
import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ROOTS = {"aeronexus_core": REPO / "packages/core", "aeronexus_data": REPO / "packages/data",
         "aeronexus_api": REPO / "apps/api", "aeronexus_datagen": REPO / "packages/datagen",
         "aeronexus_ml": REPO / "packages/ml", "pipelines": REPO}
ENTRY_POINTS = ("aeronexus_api.operations", "aeronexus_core.engine", "pipelines.ingest", "pipelines.cost_eval",
                "pipelines.build_serving", "pipelines.eval_reconstruct", "pipelines.watchdog")
# Legacy synthetic prototype: kept for history (see LEGACY.md), never reachable from the product or pipelines.
LEGACY = ("aeronexus_datagen", "aeronexus_ml", "aeronexus_api.main", "aeronexus_api.routers", "aeronexus_api.schemas",
          "aeronexus_api.storage", "aeronexus_api.narration", "aeronexus_api.auth", "aeronexus_api.settings",
          "aeronexus_core.model", "aeronexus_core.expressions", "aeronexus_core.search", "aeronexus_core.scoring",
          "aeronexus_core.simulator", "aeronexus_core.constraints", "aeronexus_core.cases", "aeronexus_core.benchmark",
          "aeronexus_core.fdtl", "aeronexus_core.config", "aeronexus_core.validate")


def module_file(name: str) -> Path | None:
    top = name.split(".")[0]
    if top not in ROOTS:
        return None
    base = ROOTS[top].joinpath(*name.split("."))
    for p in (base.with_suffix(".py"), base / "__init__.py"):
        if p.is_file():
            return p
    return None


def imports(name: str, path: Path) -> set[str]:
    pkg = name if path.name == "__init__.py" else name.rpartition(".")[0]
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = pkg.split(".")
                base = ".".join(parts[: len(parts) - node.level + 1] + ([base] if base else []))
            out.add(base)
            out |= {f"{base}.{a.name}" for a in node.names}
        elif (isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "import_module"
              and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            out.add(node.args[0].value)  # dynamic imports with a literal module name
    return out


def reachable() -> set[str]:
    seen, todo = set(), list(ENTRY_POINTS)
    while todo:
        name = todo.pop()
        path = module_file(name)
        if name in seen or path is None:
            continue
        seen.add(name)
        parts = name.split(".")
        todo += [".".join(parts[:i]) for i in range(1, len(parts))]  # parent packages execute first
        todo += sorted(imports(name, path))
    return seen


def test_product_and_pipelines_never_import_legacy_modules():
    hits = sorted(m for m in reachable() if any(m == x or m.startswith(x + ".") for x in LEGACY))
    assert hits == [], f"legacy modules reachable from the product: {hits}"


def test_entry_points_resolve():
    assert all(module_file(e) for e in ENTRY_POINTS)
