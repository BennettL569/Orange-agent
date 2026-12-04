"""Measure the disk size of an installed Orange (plan §5.16, M0 P1-7; reported only, no size limit).

    python -I packaging/measure_install.py --env DIR [--runtime DIR] [--python DIR] [--cache DIR]
                                          [--json FILE] [--top 15]

Definitions (also printed in the report):

* **core** = Orange's environment ``ORANGE_HOME/runtime/env`` (Orange's five packages and every
  third-party package they pull in: server, CLI, web UI, model access, literature connectors) plus the
  rest of ``runtime/`` (the uv binary the installer downloaded, the release wheels it keeps, the
  installer's record). This is the size the installation test reports.
* **python** = the Python interpreter the environment runs on (``runtime/python``, or wherever
  ``pyvenv.cfg`` points), reported separately: it is absent when a system Python was used.
* **components** = optional components (``runtime/components``, ``orange component install``),
  reported separately and part of neither number.
* **footprint** = core + python: what a fresh machine needs on disk for Orange.
* **cache** = uv's download cache. It is not part of the installation (``uv cache clean`` removes it);
  shown so the peak disk use during installation is known.

``--tool-env`` is the old name of ``--env`` (installers before 2026-12 made a uv tool environment
outside ``runtime/``); it still works.

Sizes are apparent sizes (sum of ``st_size``, symlinks not followed, every inode counted once), in
bytes and MiB (1 MiB = 1024 × 1024 bytes; "MB" in the plan is read as MiB). On APFS and on Linux uv
clones or hard-links files from its cache, so the cache and the environment share disk blocks; the
numbers above count each folder on its own.

Per-package sizes come from each ``*.dist-info/RECORD`` in the environment's ``site-packages``. Files
no RECORD lists (``__pycache__`` written when the modules are first imported) are reported as
``unattributed``.

Only the standard library is used, so the Python of the installed environment can run it.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from pathlib import Path
from typing import Any

MIB = 1024 * 1024


def _walk_size(
    root: Path, seen: set[tuple[int, int]] | None = None, *, skip: tuple[Path, ...] = ()
) -> tuple[int, int]:
    """``(bytes, files)`` under ``root``: apparent sizes, symlinks not followed, inodes counted once (also
    across calls that share ``seen``); the folders in ``skip`` are left out."""
    seen = set() if seen is None else seen
    total = files = 0
    if not root.exists():
        return 0, 0
    skipped = {os.path.realpath(s) for s in skip}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if os.path.realpath(os.path.join(dirpath, d)) not in skipped]
        for name in filenames + [d for d in dirnames if (Path(dirpath) / d).is_symlink()]:
            path = Path(dirpath) / name
            try:
                st = path.lstat()
            except OSError:
                continue
            key = (st.st_dev, st.st_ino)
            if key in seen:
                continue
            seen.add(key)
            total += st.st_size
            files += 1
    return total, files


def site_packages(env: Path) -> Path | None:
    """The ``site-packages`` folder of a virtual environment (POSIX or Windows layout)."""
    candidates = [*sorted(env.glob("lib/python*/site-packages")), env / "Lib" / "site-packages"]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def _dist_name(dist_info: Path) -> tuple[str, str]:
    meta = dist_info / "METADATA"
    name = version = ""
    try:
        with meta.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if not line.strip():
                    break
                if line.startswith("Name:"):
                    name = line.split(":", 1)[1].strip()
                elif line.startswith("Version:"):
                    version = line.split(":", 1)[1].strip()
    except OSError:
        pass
    if not name:
        stem = dist_info.name.removesuffix(".dist-info")
        name, _, version = stem.partition("-")
    return name, version


def per_distribution(site: Path) -> tuple[list[dict[str, Any]], int, int]:
    """Size of every installed distribution from its RECORD; returns ``(rows, attributed, unattributed)``."""
    seen: set[tuple[int, int]] = set()
    rows: list[dict[str, Any]] = []
    for dist_info in sorted(site.glob("*.dist-info")):
        record = dist_info / "RECORD"
        name, version = _dist_name(dist_info)
        size = files = 0
        try:
            with record.open(encoding="utf-8", newline="") as fh:
                entries = [row[0] for row in csv.reader(fh) if row]
        except OSError:
            entries = []
        for entry in entries:
            path = (site / entry).resolve(strict=False) if ".." in Path(entry).parts else site / entry
            try:
                st = path.lstat()
            except OSError:
                continue
            key = (st.st_dev, st.st_ino)
            if key in seen:
                continue
            seen.add(key)
            size += st.st_size
            files += 1
        rows.append({"name": name, "version": version, "bytes": size, "files": files})
    rows.sort(key=lambda r: (-r["bytes"], r["name"].lower()))
    attributed = sum(r["bytes"] for r in rows)
    total, _ = _walk_size(site)
    return rows, attributed, max(total - attributed, 0)


def _entry(
    path: Path | None, seen: set[tuple[int, int]] | None = None, *, skip: tuple[Path, ...] = ()
) -> dict[str, Any]:
    if path is None:
        return {"path": None, "bytes": 0, "files": 0, "mib": 0.0}
    size, files = _walk_size(path, seen, skip=skip)
    return {"path": str(path), "bytes": size, "files": files, "mib": round(size / MIB, 1)}


def _python_home(env: Path) -> Path | None:
    """Install prefix of the interpreter a venv runs on (``home`` in ``pyvenv.cfg``)."""
    cfg = env / "pyvenv.cfg"
    try:
        lines = cfg.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "home" and value.strip():
            bin_dir = Path(value.strip())
            return bin_dir.parent if bin_dir.name.lower() in ("bin", "scripts") else bin_dir
    return None


def measure(
    env_dir: Path,
    *,
    runtime: Path | None = None,
    python: Path | None = None,
    cache: Path | None = None,
    top: int = 15,
) -> dict[str, Any]:
    python_dir = python if python is not None else _python_home(env_dir)
    if python_dir is not None:
        # uv points venvs at a minor-version link (cpython-3.12-…) to the patch-version folder
        python_dir = python_dir.resolve()
    # One inode set for the parts of the installation, so a file is counted in one part only; the
    # environment, the interpreter and the components live inside runtime/ and are left out of its rest.
    seen: set[tuple[int, int]] = set()
    env = _entry(env_dir, seen)
    python_entry = _entry(python_dir, seen)
    python_entry["managed_by_uv"] = python_dir is not None and (
        "uv" in python_dir.parts or (runtime is not None and _inside(python_dir, runtime))
    )
    components = runtime / "components" if runtime is not None else None
    components_entry = _entry(components if components is not None and components.is_dir() else None, seen)
    runtime_entry = _entry(None)
    if runtime is not None:
        skip = tuple(p for p in (env_dir, runtime / "python", python_dir, components) if p is not None)
        runtime_entry = _entry(runtime, seen, skip=skip)
        runtime_entry["uv"] = _entry(runtime / "bin")["bytes"]
        runtime_entry["wheels"] = _entry(runtime / "wheels")["bytes"]
    site = site_packages(env_dir)
    rows: list[dict[str, Any]] = []
    attributed = unattributed = 0
    if site is not None:
        rows, attributed, unattributed = per_distribution(site)
    for row in rows:
        row["mib"] = round(row["bytes"] / MIB, 1)
    core = env["bytes"] + runtime_entry["bytes"]
    footprint = core + python_entry["bytes"]
    return {
        "definition": (
            "core = Orange's environment (ORANGE_HOME/runtime/env) + the rest of ORANGE_HOME/runtime "
            "(uv, release wheels); python = the interpreter the environment runs on (reported separately); "
            "footprint = core + python; components = optional components (in neither); "
            "cache = uv download cache (not part of the installation). "
            "Apparent sizes, symlinks not followed, each inode once; MiB."
        ),
        "core_bytes": core,
        "core_mib": round(core / MIB, 1),
        "footprint_bytes": footprint,
        "footprint_mib": round(footprint / MIB, 1),
        "env": env,
        "runtime": runtime_entry,
        "python": python_entry,
        "components": components_entry,
        "cache": _entry(cache) if cache is not None else _entry(None),
        "site_packages": str(site) if site else None,
        "distributions": len(rows),
        "attributed_bytes": attributed,
        "unattributed_bytes": unattributed,
        "top": rows[:top],
        "all": rows,
    }


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
    except ValueError:
        return False
    return True


def render(report: dict[str, Any]) -> str:
    lines = [
        f"core: {report['core_mib']} MiB (environment {report['env']['mib']} MiB"
        f" + rest of runtime {report['runtime']['mib']} MiB)",
        f"python: {report['python']['mib']} MiB ({report['python']['path']})",
        f"footprint: {report['footprint_mib']} MiB; uv cache: {report['cache']['mib']} MiB",
        f"{report['distributions']} distributions; not listed in any RECORD (bytecode caches):"
        f" {round(report['unattributed_bytes'] / MIB, 1)} MiB",
        "largest distributions:",
    ]
    lines += [f"  {r['mib']:>7} MiB  {r['name']} {r['version']}" for r in report["top"]]
    return "\n".join(lines)


def render_markdown(report: dict[str, Any]) -> str:
    """The report as a Markdown section (job summaries, report.md)."""
    unattributed = round(report["unattributed_bytes"] / MIB, 1)
    lines = [
        "### Installed size",
        "",
        "| part | MiB | files |",
        "|---|---:|---:|",
        f"| **core** (environment + rest of runtime) | **{report['core_mib']}** | |",
        f"| environment (`runtime/env`) | {report['env']['mib']} | {report['env']['files']} |",
        f"| rest of runtime (uv, release wheels) | {report['runtime']['mib']} | {report['runtime']['files']} |",
        f"| Python interpreter | {report['python']['mib']} | {report['python']['files']} |",
        f"| optional components (not in core) | {report['components']['mib']} | {report['components']['files']} |",
        f"| footprint (core + Python) | {report['footprint_mib']} | |",
        f"| uv cache (not installed; `uv cache clean`) | {report['cache']['mib']} | {report['cache']['files']} |",
        "",
        f"{report['distributions']} distributions; files no RECORD lists (bytecode caches): {unattributed} MiB.",
        "",
        "| largest distributions | version | MiB |",
        "|---|---|---:|",
    ]
    lines += [f"| {r['name']} | {r['version']} | {r['mib']} |" for r in report["top"]]
    lines += ["", f"_{report['definition']}_", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--env", "--tool-env", dest="env", type=Path, required=True, help="Orange's environment (runtime/env)"
    )
    parser.add_argument("--runtime", type=Path, help="ORANGE_HOME/runtime")
    parser.add_argument("--python", type=Path, help="interpreter prefix (default: from pyvenv.cfg)")
    parser.add_argument("--cache", type=Path, help="uv cache folder")
    parser.add_argument("--json", type=Path, help="write the full report here")
    parser.add_argument("--markdown", type=Path, help="write a Markdown section here")
    parser.add_argument("--top", type=int, default=15)
    args = parser.parse_args(argv)
    if not args.env.is_dir():
        print(f"measure_install: {args.env} is not a folder", file=sys.stderr)
        return 2
    report = measure(args.env, runtime=args.runtime, python=args.python, cache=args.cache, top=args.top)
    if args.json:
        args.json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.markdown:
        args.markdown.write_text(render_markdown(report), encoding="utf-8")
    print(render(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
