"""Entry point of the monthly human blind review (plan §5.14). See evals/README.md.

uv run python evals/blind_review.py pack (--workspace DIR ... | --all-workspaces) [--month YYYY-MM] ...
uv run python evals/blind_review.py score --dir DIR [--record PATH] [--replace] [--include-notes]
"""

from __future__ import annotations

import sys
from pathlib import Path

# evals/ is not a workspace package: make ``orange_evals`` importable from this checkout.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from orange_evals.blind_review import main

if __name__ == "__main__":
    raise SystemExit(main())
