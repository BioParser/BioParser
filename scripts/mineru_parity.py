"""Compare patched and unpatched MinerU images. See mineru_parity_lib/README.md."""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.mineru_parity_lib.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
