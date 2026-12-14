# MinerU image dependencies

The `cpu` and `gpu` targets in [`mineru.Dockerfile`](../mineru.Dockerfile) install Python packages from committed lockfiles in this directory (Linux resolution only at `uv sync` time). Each target has its own resolution graph (`mineru` vs `mineru[full]`).

| Lock project | Solved environments | Notes |
| --- | --- | --- |
| [`cpu/`](cpu/) | Linux, Windows x86-64 | Docker CPU image and Windows-native `mineru-api` |
| [`gpu/`](gpu/) | Linux only | Docker GPU image (vLLM). Windows `mineru[full]` / lmdeploy is not combined in this lock; use Docker or WSL for GPU. |

Windows on ARM is out of scope.

| Directory | Docker stage | Root dependencies |
| --- | --- | --- |
| [`cpu/`](cpu/) | `cpu-build` | `mineru==…`, `docvortex==…`, `opentelemetry-api>=1.46.1` |
| [`gpu/`](gpu/) | `gpu-build` | `mineru[full]==…`, same docvortex and OTEL floor |

`mineru` and `docvortex` versions must stay aligned with `MINERU_VERSION` and `DOCVORTEX_VERSION` in [`schema.py`](../../src/bioparser/parser/backend/mineru/schema.py). Each lock project sets `[tool.uv] package = false` (dependency-only, no `[build-system]`). [`tests/parser/mineru/test_docker_image.py`](../../tests/parser/mineru/test_docker_image.py) checks those pins and runs `uv lock --check` on each lock project.

## Regenerate locks

Use [uv](https://docs.astral.sh/uv/) **0.13.10** (same pin as CI and the MinerU Dockerfile):

```sh
./.github/scripts/lock_mineru.sh
```

Or manually:

```sh
(cd docker/mineru/cpu && uv lock)
(cd docker/mineru/gpu && uv lock)
```

After bumping `mineru` or `docvortex`, also update the schema, [`docker/patches/mineru/versions.py`](../patches/mineru/versions.py), fixtures if needed, and run the MinerU patch network tests.

Dependabot does not manage these locks; refresh them deliberately when changing the image's direct dependencies.