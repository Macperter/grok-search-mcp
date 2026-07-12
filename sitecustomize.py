from __future__ import annotations

import sys
from pathlib import Path

src = Path(__file__).resolve().parent / "src"
if src.is_dir():
    path = str(src)
    if path not in sys.path:
        sys.path.insert(0, path)

