"""Export the Orange server's OpenAPI schema for the web SDK.

    uv run python scripts/export_openapi.py            # writes web/sdk/openapi.json
    uv run python scripts/export_openapi.py --check    # exit 1 if the file is out of date
    uv run python scripts/export_openapi.py --out other.json --no-jobs

The app is built in an isolated temporary ORANGE_HOME (nothing under ~/.orange is read or written);
no server is started. The job and chat routers are included when server-jobs is installed.
Generate TypeScript types from the file with ``openapi-typescript`` (web/sdk).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO_ROOT / "web" / "sdk" / "openapi.json"


def build_schema(*, enable_jobs: bool = True) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="orange-openapi-") as home:
        saved = {k: os.environ.get(k) for k in ("ORANGE_HOME", "ORANGE_SECRETS_BACKEND")}
        os.environ["ORANGE_HOME"] = home
        os.environ["ORANGE_SECRETS_BACKEND"] = "memory"
        try:
            from orange_server.app import create_app
            from orange_server.settings import ServerSettings

            app = create_app(ServerSettings(home=Path(home), port=0), enable_jobs=enable_jobs)
            return app.openapi()
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def render(schema: dict[str, Any]) -> str:
    return json.dumps(schema, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"output file (default {DEFAULT_OUT})")
    parser.add_argument("--check", action="store_true", help="only check that the file is up to date")
    parser.add_argument("--no-jobs", action="store_true", help="leave out the job / chat routers")
    args = parser.parse_args(argv)
    text = render(build_schema(enable_jobs=not args.no_jobs))
    if args.check:
        current = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
        if current != text:
            print(f"{args.out} is out of date: run scripts/export_openapi.py", file=sys.stderr)
            return 1
        print(f"{args.out} is up to date")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    paths = len(build_paths(text))
    print(f"wrote {args.out} ({paths} paths)")
    return 0


def build_paths(text: str) -> list[str]:
    return sorted(json.loads(text).get("paths", {}))


if __name__ == "__main__":
    sys.exit(main())
