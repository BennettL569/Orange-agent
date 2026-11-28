"""Entry point of Orange's gold-set evaluations (plan §5.14). See evals/README.md.

uv run python evals/run.py <set>|all --runtime demo|real [--offline | --record] [--limit N]
"""

from __future__ import annotations

import sys
from pathlib import Path

# evals/ is not a workspace package: make ``orange_evals`` importable from this checkout.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from orange_evals.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
