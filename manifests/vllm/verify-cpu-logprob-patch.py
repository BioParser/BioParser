"""Exit non-zero unless the OKD CPU logprob patch is mounted and active."""
from __future__ import annotations

import os
import sys
from pathlib import Path

PATCH_DIR = Path("/etc/bioparser/vllm-cpu-patch")
SITECUSTOMIZE = PATCH_DIR / "sitecustomize.py"
EXPECTED_RANKS_TYPE = "_TorchRanksKernel"


def main() -> int:
    if not SITECUSTOMIZE.is_file():
        print(f"error: missing {SITECUSTOMIZE}", file=sys.stderr)
        return 1

    patch_dir = str(PATCH_DIR)
    pythonpath = os.environ.get("PYTHONPATH", "")
    if patch_dir not in pythonpath.split(":"):
        print(
            "error: PYTHONPATH must include the patch directory before Python starts",
            file=sys.stderr,
        )
        return 1

    import vllm.v1.worker.gpu.sample.logprob as logprob

    ranks_type = type(logprob._ranks_kernel).__name__
    if ranks_type != EXPECTED_RANKS_TYPE:
        print(
            "error: unpatched _ranks_kernel "
            f"({ranks_type}); expected {EXPECTED_RANKS_TYPE}. "
            "Apply manifests/vllm/ (ConfigMap + Deployment).",
            file=sys.stderr,
        )
        return 1

    print("ok: CPU logprob patch active")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())