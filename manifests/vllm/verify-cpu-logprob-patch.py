"""Exit non-zero unless the OKD CPU startup patches are mounted and registered.

Does not import vLLM or PyTorch (that would add ~10s+ on every pod start). The import hooks
in sitecustomize.py are checked on sys.meta_path; vLLM imports trigger them lazily.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

PATCH_DIR = Path("/etc/bioparser/vllm-cpu-patch")
SITECUSTOMIZE = PATCH_DIR / "sitecustomize.py"
VERIFY_SELF = PATCH_DIR / "verify-cpu-logprob-patch.py"
PATCH_FINDER_NAME = "_PatchRanksKernel"
INT8_FINDER_NAME = "_PatchCpuInt8Fallback"


def _patch_finder_registered(name: str = PATCH_FINDER_NAME) -> bool:
    return any(getattr(entry, "__name__", None) == name for entry in sys.meta_path)


def main() -> int:
    if not SITECUSTOMIZE.is_file():
        print(f"error: missing {SITECUSTOMIZE}", file=sys.stderr)
        return 1
    if not VERIFY_SELF.is_file():
        print(f"error: missing {VERIFY_SELF}", file=sys.stderr)
        return 1

    patch_dir = str(PATCH_DIR)
    pythonpath = os.environ.get("PYTHONPATH", "")
    if patch_dir not in pythonpath.split(":"):
        print(
            "error: PYTHONPATH must include the patch directory before Python starts",
            file=sys.stderr,
        )
        return 1

    required = [PATCH_FINDER_NAME]
    if os.environ.get("VLLM_CPU_INT8_FALLBACK", "1") != "0":
        required.append(INT8_FINDER_NAME)

    for finder_name in required:
        if not _patch_finder_registered(finder_name):
            print(
                f"error: {finder_name} not on sys.meta_path; "
                "sitecustomize.py was not loaded at interpreter startup",
                file=sys.stderr,
            )
            return 1

    print("ok: CPU logprob patch wiring")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
