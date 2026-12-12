"""``python -m src``: run the offer scanner (same as ``python -m src.scanner``)."""

from __future__ import annotations

from .scanner import main

if __name__ == "__main__":
    raise SystemExit(main())
