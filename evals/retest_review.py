"""Entry point for the capped reasoning-review retest. See evals/README.md.

uv run python evals/retest_review.py --out DIR --max-cost CNY
    [--project DIR P0001 P0002 ...]... [--set review-rule [--items ID...]]
    [--depth standard|deep] [--routing FILE.toml] [--max-output-tokens 8000] [--yes] [--demo]
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from orange_evals.review_retest import main

if __name__ == "__main__":
    raise SystemExit(main())
