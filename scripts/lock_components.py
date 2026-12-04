"""Regenerate or check the hash locks of the optional uv components (``docs/dev/COMPONENTS.md``).

    uv run python scripts/lock_components.py              # rewrite content/components/locks/*.txt (network)
    uv run python scripts/lock_components.py --only mineru
    uv run python scripts/lock_components.py --check      # offline: the locks match the definitions
    uv run python scripts/lock_components.py --rehead     # offline: rewrite only the headers

A lock is ``uv pip compile --universal --generate-hashes --python-version <python> --exclude-newer
<cutoff>`` of the definition's top-level pins (``orange_core.components.definitions``), so it holds every
package of every supported platform with its sha256, under a header that records the component, the
top-level pins, the Python version, the cutoff and the sha256 of the body
(``orange_core.components.locks.render_lock``). The installer applies it with ``uv pip sync
--require-hashes``. ``--check`` verifies, offline, that the header matches the definition (component,
pins, Python, cutoff), that the body is unchanged since it was generated (its sha256), that every entry
carries a hash and that every top-level pin is locked at its version. It cannot re-resolve the
dependencies (that needs the network): run the script without ``--check`` after changing a definition.
``--rehead`` rewrites the header of the existing locks without touching their bodies; it refuses a lock
whose recorded top-level pins differ from the definition (that needs a new resolution).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _definitions():  # imported lazily: --help works without the workspace
    from orange_core.components.definitions import get_definitions

    return {k: v for k, v in get_definitions().items() if v.kind == "uv"}


def check(ids: list[str]) -> int:
    from orange_core.components.locks import lock_problems

    problems: list[str] = []
    for spec in _definitions().values():
        if ids and spec.id not in ids:
            continue
        problems.extend(lock_problems(spec))
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print("component locks: OK")
    return 1 if problems else 0


def rehead(ids: list[str]) -> int:
    from orange_core.components.locks import lock_header, lock_path, lock_problems, render_lock, split_lock

    status = 0
    for spec in _definitions().values():
        if ids and spec.id not in ids:
            continue
        path = lock_path(spec)
        assert path is not None
        text = path.read_text(encoding="utf-8")
        recorded = lock_header(text).get("pins")
        if recorded != " ".join(spec.requirements):
            print(f"{spec.id}: the lock was resolved for {recorded!r}; regenerate it", file=sys.stderr)
            status = 1
            continue
        _header, body = split_lock(text)
        new = render_lock(spec, body)
        problems = lock_problems(spec, new)
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            status = 1
            continue
        path.write_text(new, encoding="utf-8")
        print(f"{spec.id}: rewrote the header of {path.relative_to(REPO_ROOT)}")
    return status


def lock(ids: list[str]) -> int:
    from orange_core.components.locks import lock_path, lock_problems, render_lock

    status = 0
    for spec in _definitions().values():
        if ids and spec.id not in ids:
            continue
        out = lock_path(spec)
        assert out is not None and spec.python and spec.exclude_newer
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="orange-lock-") as tmp:
            req = Path(tmp) / "requirements.in"
            req.write_text("\n".join(spec.requirements) + "\n", encoding="utf-8")
            compiled = Path(tmp) / "lock.txt"
            argv = [
                "uv",
                "pip",
                "compile",
                str(req),
                "--universal",
                "--generate-hashes",
                "--no-header",
                "--python-version",
                spec.python,
                "--exclude-newer",
                spec.exclude_newer,
                "-o",
                str(compiled),
            ]
            print("$", " ".join(argv), flush=True)
            env = {k: v for k, v in os.environ.items() if not k.startswith("UV_INDEX")}
            res = subprocess.run(argv, env=env, check=False)
            if res.returncode != 0:
                print(f"{spec.id}: uv pip compile failed ({res.returncode})", file=sys.stderr)
                status = 1
                continue
            body = compiled.read_text(encoding="utf-8").replace(str(req), "requirements.in")
        text = render_lock(spec, body)
        problems = lock_problems(spec, text)
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            status = 1
            continue
        out.write_text(text, encoding="utf-8")
        print(f"{spec.id}: wrote {out.relative_to(REPO_ROOT)} ({len(text) // 1024} KB)")
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="verify the locks offline")
    parser.add_argument("--rehead", action="store_true", help="rewrite only the headers (offline)")
    parser.add_argument("--only", action="append", default=[], metavar="ID", help="only this component")
    args = parser.parse_args(argv)
    if args.check:
        return check(args.only)
    if args.rehead:
        return rehead(args.only)
    return lock(args.only)


if __name__ == "__main__":
    sys.exit(main())
