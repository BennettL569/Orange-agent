"""Freeze a sample workspace written by an Orange release (plan §5.19, ``docs/dev/WORKSPACE.md``).

CI opens and migrates every sample under ``packages/orange-core/tests/fixtures/workspaces/<release>/`` with the
current code (``packages/orange-core/tests/foundation/test_sample_workspaces.py``). Run this script once per
release, **with the released Orange**, so the sample holds exactly what that release writes::

    # the released CLI (e.g. a checkout of the release tag synced with ``uv sync --all-packages --frozen``)
    uv run python scripts/make_sample_workspace.py v0.2.0 --source "tag v0.2.0" \
        --orange /path/to/release/.venv/bin/orange \
        --python /path/to/release/.venv/bin/python

It drives the CLI of that release in demo mode (no network, no model, no key) through the user guide's demo
flow - direction, field scan, sub-direction choice, a target venue, a one-round exploration, a point of the
user's own with a verification and the answer to its question - in a throw-away ``ORANGE_HOME``, stops the
server, then writes:

``<release>/workspace/``
    the workspace files without what ``orange export`` leaves out (``.orange-cache/``, ``.git/``, lock files,
    PDFs, experiment code);
``<release>/expected.json``
    what the release itself projects from that log (read with the release's own ``orange_core``): workspace id,
    schema version, ``last_seq`` and the status of every point, job and question;
``<release>/README.md``
    how the sample was made.

The script only uses CLI commands and ``orange_core`` APIs that exist since 0.1.0, so the same script works for
every release. A sample is frozen data: never regenerate an existing release's sample with newer code.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "packages" / "orange-core" / "tests" / "fixtures" / "workspaces"

DIRECTION = "Retrieval-augmented generation for low-resource languages"
OWN_POINT = "Cross-lingual retrieval distillation improves RAG recall for low-resource languages"

#: Left out of the sample, as ``orange export`` leaves them out of an archive.
_SKIP_DIRS = {".orange-cache", ".git"}
_SKIP_FILES = {".DS_Store", ".lock"}

_READ_STATE = textwrap.dedent(
    """
    import json, sys
    from orange_core.workspace import open_workspace

    ws = open_workspace(sys.argv[1], register=False)
    try:
        state = ws.state
        points = {pid: str(getattr(p.status, "value", p.status)) for pid, p in state.points.points.items()}
        from orange_core.explore.jobs import JobService
        jobs = {j.id: str(getattr(j.state, "value", j.state)) for j in JobService(ws).list()}
        from orange_core.questions import QuestionService
        questions = {}
        for q in QuestionService(ws).list(status=None):
            questions[q.id] = str(getattr(q.status, "value", q.status))
        print(json.dumps({
            "workspace_id": ws.id,
            "schema_version": ws.config.schema_version,
            "last_seq": state.last_seq,
            "points": dict(sorted(points.items())),
            "jobs": dict(sorted(jobs.items())),
            "questions": dict(sorted(questions.items())),
            "projection_errors": len(state.errors),
        }))
    finally:
        ws.close()
    """
)


def _run(orange: str, args: list[str], *, env: dict[str, str], cwd: Path, check: bool = True) -> str:
    print("$ orange " + " ".join(args), flush=True)
    proc = subprocess.run(
        [orange, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=900, check=False
    )
    if proc.returncode != 0 and check:
        sys.stderr.write(proc.stdout + proc.stderr)
        raise SystemExit(f"orange {' '.join(args)} failed with exit code {proc.returncode}")
    return proc.stdout


def _json(orange: str, args: list[str], *, env: dict[str, str], cwd: Path) -> object:
    out = _run(orange, ["--json", *args], env=env, cwd=cwd)
    return json.loads(out) if out.strip() else None


def _job_id(payload: object) -> str | None:
    """The job id in a JSON answer of the CLI (``{"job": {"id": …}}``, ``{"id": …}``, ``{"job_id": …}``)."""
    if isinstance(payload, dict):
        for key in ("job_id", "analysis_job_id", "scan_job_id"):
            value = payload.get(key)
            if isinstance(value, str) and value.startswith("J"):
                return value
        job = payload.get("job")
        if isinstance(job, dict) and isinstance(job.get("id"), str):
            return job["id"]
        value = payload.get("id")
        if isinstance(value, str) and value.startswith("J"):
            return value
        for item in payload.values():
            found = _job_id(item)
            if found:
                return found
    if isinstance(payload, list):
        for item in payload:
            found = _job_id(item)
            if found:
                return found
    return None


def _follow(orange: str, job: str | None, *, env: dict[str, str], cwd: Path) -> None:
    if job:
        _run(orange, ["explore", "status", "--job", job, "--follow"], env=env, cwd=cwd, check=False)


def _copy_workspace(src: Path, dst: Path) -> None:
    def ignore(directory: str, names: list[str]) -> set[str]:
        rel = Path(directory).relative_to(src)
        skipped = {n for n in names if n in _SKIP_DIRS or n in _SKIP_FILES or n.endswith(".lock")}
        if rel.parts[:1] == ("references",) and len(rel.parts) == 1:
            skipped |= {n for n in names if n in {"pdf", "parsed"}}
        if len(rel.parts) == 2 and rel.parts[0] == "experiments":
            skipped |= {n for n in names if n == "code"}
        return skipped

    shutil.copytree(src, dst, ignore=ignore, symlinks=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("release", help="release tag, e.g. v0.1.0 (the folder name of the sample)")
    parser.add_argument("--orange", required=True, help="the release's orange executable")
    parser.add_argument("--python", required=True, help="the Python of the release's environment")
    parser.add_argument("--out", type=Path, default=FIXTURES, help=f"parent folder (default {FIXTURES})")
    parser.add_argument("--force", action="store_true", help="replace an existing sample of this release")
    parser.add_argument("--source", default="", help='where the release came from, e.g. "commit 5371c8d"')
    args = parser.parse_args(argv)

    target = args.out / args.release
    if target.exists():
        if not args.force:
            raise SystemExit(
                f"{target} exists: samples are frozen (use --force only for a sample of this run)"
            )
        shutil.rmtree(target)

    with tempfile.TemporaryDirectory(prefix="orange-sample-") as tmp:
        base = Path(tmp)
        home = base / "home"
        home.mkdir()
        ws = base / "sample"
        env = {
            k: v
            for k, v in os.environ.items()
            if k in {"PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "LOGNAME", "UV_CACHE_DIR"}
        }
        env.update(
            {"ORANGE_HOME": str(home), "ORANGE_RUNTIME": "demo", "ORANGE_LOCALE": "en", "NO_COLOR": "1"}
        )
        orange = args.orange
        try:
            _run(orange, ["init", str(ws), "--name", f"Sample workspace (Orange {args.release})", "--locale", "en",
                          "--no-git"], env=env, cwd=base)  # fmt: skip
            analyze = _job_id(_json(orange, ["direction", "set", DIRECTION], env=env, cwd=ws))
            _follow(orange, analyze, env=env, cwd=ws)
            scan = _job_id(_json(orange, ["direction", "scan"], env=env, cwd=ws))
            _follow(orange, scan, env=env, cwd=ws)
            _run(orange, ["direction", "select", "1,2"], env=env, cwd=ws)
            _run(orange, ["venue", "target", "add", "tier/ccf-b-ai-ml-conf"], env=env, cwd=ws)
            explore_args = ["explore", "start", "--hours", "0.1", "--max-rounds", "1", "--budget", "2"]
            explore = _job_id(_json(orange, explore_args, env=env, cwd=ws))
            _follow(orange, explore, env=env, cwd=ws)
            # a card draft (plan §5.2.1): --yes confirms it once drafted; a draft that still waits for an
            # answer is confirmed explicitly (``point verify`` refuses a draft)
            added = _json(orange, ["point", "add", OWN_POINT, "--yes"], env=env, cwd=ws)
            pid = None
            if isinstance(added, dict):
                pid = added.get("id") or added.get("display_id") or (added.get("point") or {}).get("id")
            if isinstance(pid, str) and isinstance(added, dict) and added.get("status") == "draft":
                _run(orange, ["--json", "point", "confirm", pid], env=env, cwd=ws)
            if isinstance(pid, str):
                verify = _job_id(_json(orange, ["point", "verify", pid], env=env, cwd=ws))
                _follow(orange, verify, env=env, cwd=ws)
            inbox = _json(orange, ["inbox"], env=env, cwd=ws)
            items = inbox.get("items") if isinstance(inbox, dict) else inbox
            for item in items or []:
                if isinstance(item, dict) and item.get("options") and item.get("status", "open") == "open":
                    _run(orange, ["answer", str(item["id"]), "--option", "1"], env=env, cwd=ws, check=False)
                    break
        finally:
            _run(orange, ["server", "stop"], env=env, cwd=base, check=False)

        state = subprocess.run(
            [args.python, "-c", _READ_STATE, str(ws)],
            env={**env, "ORANGE_RUNTIME": ""},
            capture_output=True,
            text=True,
            timeout=300,
            check=True,
        )
        expected = json.loads(state.stdout.strip().splitlines()[-1])
        if expected.pop("projection_errors"):
            raise SystemExit("the release's own projection of the sample has errors")
        version = subprocess.run(
            [orange, "--version"], env=env, capture_output=True, text=True, timeout=60, check=True
        ).stdout.split()[-1]

        target.mkdir(parents=True)
        _copy_workspace(ws, target / "workspace")
        for path in (target / "workspace").rglob("*"):
            if path.is_file() and str(base) in path.read_text(encoding="utf-8", errors="replace"):
                raise SystemExit(f"{path} contains the temporary path {base}; the sample must be portable")
        expected = {"orange_version": version, **expected}
        source = f" ({args.source})" if args.source else ""
        (target / "expected.json").write_text(json.dumps(expected, indent=2, ensure_ascii=False) + "\n")
        (target / "README.md").write_text(
            textwrap.dedent(
                f"""\
                # Sample workspace written by Orange {version}

                Frozen data for `packages/orange-core/tests/foundation/test_sample_workspaces.py` (plan §5.19:
                every release's sample workspace is opened and migrated to the current format in CI). Do not edit
                or regenerate it with newer code.

                Made with `scripts/make_sample_workspace.py {args.release}` and the CLI of Orange {version}{source} in demo
                mode (`ORANGE_RUNTIME=demo`: deterministic offline scripts instead of a model, built-in literature
                samples): direction set, field scan, sub-directions 1 and 2 selected, target
                `tier/ccf-b-ai-ml-conf`, a one-round exploration, an own point verified and the first open question
                answered with option 1. `workspace/` leaves out what `orange export` leaves out (`.orange-cache/`,
                `.git/`, lock files). `expected.json` is what Orange {version} itself projects from this log.
                """
            )
        )
    print(f"sample written to {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
