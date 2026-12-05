"""Exit non-zero unless the OKD CPU logprob patch is mounted and registered.

Does not import vLLM or PyTorch (that would add ~10s+ on every pod start). The import hook
in sitecustomize.py is checked on sys.meta_path; the first logprob request loads the module.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

PATCH_DIR = Path("/etc/bioparser/vllm-cpu-patch")
SITECUSTOMIZE = PATCH_DIR / "sitecustomize.py"
VERIFY_SELF = PATCH_DIR / "verify-cpu-logprob-patch.py"
PATCH_FINDER_NAME = "_PatchRanksKernel"


def _patch_finder_registered() -> bool:
    return any(getattr(entry, "__name__", None) == PATCH_FINDER_NAME for entry in sys.meta_path)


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

    if not _patch_finder_registered():
        print(
            f"error: {PATCH_FINDER_NAME} not on sys.meta_path; "
            "sitecustomize.py was not loaded at interpreter startup",
            file=sys.stderr,
        )
        return 1

    print("ok: CPU logprob patch wiring")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
