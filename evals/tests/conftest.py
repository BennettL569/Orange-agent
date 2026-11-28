"""evals/ is not a workspace package: put it on sys.path so the tests can import ``orange_evals``.
(The repository-root conftest already isolates ORANGE_HOME and the keyring for every test.)"""

from __future__ import annotations

import sys
from pathlib import Path

EVALS_DIR = Path(__file__).resolve().parent.parent
if str(EVALS_DIR) not in sys.path:
    sys.path.insert(0, str(EVALS_DIR))
