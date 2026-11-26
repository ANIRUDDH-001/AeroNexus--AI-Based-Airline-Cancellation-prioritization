# Legacy synthetic prototype — register

AeroNexus started as a prototype driven by a **synthetic** schedule generator. The product has since been rebuilt
on real historical data (see `docs/ARCHITECTURE.md`). The prototype is kept, unchanged, for history and for its
own unit tests. It is **not** part of the product, the evaluation or any reported result.

Enforced by `tests/test_import_boundary.py`: nothing reachable from the operations API, the core engine or the
pipelines may import a module listed below (static, transitive check, including `import_module` calls).

| Path | What it was | Status |
|---|---|---|
| `packages/datagen/` | Synthetic network/schedule generator | Legacy; CI smoke only |
| `packages/ml/` (incl. `models/surrogate.joblib`) | Surrogate model trained on synthetic runs | Legacy |
| `apps/api/aeronexus_api/main.py`, `routers/`, `schemas.py`, `storage.py`, `narration.py`, `auth.py`, `settings.py` | Prototype API | Legacy; not started by `scripts/run_operations.py` |
| `packages/core/aeronexus_core/{model,expressions,cases,benchmark,fdtl,validate}.py`, `search/`, `scoring/`, `simulator/`, `constraints/`, `config/` | Prototype engine | Legacy |
| `configs/`, `data/cases/`, `data/static-runs/`, `data/benchmarks/` | Prototype presets and synthetic outputs | Legacy |
| `apps/occ` pages `/`, `/flights`, `/runs`, `/parameters`, `/cases`, `/data`, `/how-it-works` | Prototype console | Redirected to `/operations` in local operations mode |
| `tests/test_*.py` except `test_operations_*`, `test_import_boundary.py` | Prototype tests | Kept green |
| `docs/legacy/` | Prototype plan, brief, pitch | Archived (moved, not deleted) |
| Hosted stack (Render keepalive workflow, `render.yaml`, hosted-deploy notes, prototype `apps/api/Dockerfile`) | Retired hosting of the prototype | Removed 2026-11-26; the root `Dockerfile` builds the operations API only; Vercel git deployments disabled in `apps/occ/vercel.json` |

Rules: do not import these modules from active code; do not cite their outputs as evidence; do not reintroduce hosted
deployment of the prototype. Removing any of it needs an explicit decision by the maintainers.
