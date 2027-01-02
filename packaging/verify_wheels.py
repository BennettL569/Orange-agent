"""Check the Orange release wheels in a folder (used by scripts/build_release.sh).

    python packaging/verify_wheels.py dist/                 # all checks
    python packaging/verify_wheels.py dist/ --allow-missing-web

Checks (exit 1 on the first list of failures, printed together):

* exactly one wheel per package (orange-core, -capabilities, -runtime, -server, -cli), all with the
  same version, which also matches every ``packages/*/pyproject.toml``;
* ``orange_core/_content/`` holds every bundled content file of the checkout (prompts, locales,
  kb-venues, catalog, CSL styles, skills, templates), with both ``en`` and ``zh-CN`` locales;
* ``orange_server/static/index.html`` and at least one ``static/assets/*.js`` are present (the web
  UI, plan §5.16: users need no Node) and the in-browser mock backend is not;
* the ``orange`` console script points at ``orange_cli.main:app``;
* ``orange_core/papers/word_filter.lua`` is present (the one-way Word export's own filter);
* every wheel carries the repository's ``LICENSE`` (Apache-2.0 §4(a)) in ``*.dist-info/licenses/``;
* no wheel ships ``__pycache__``, ``*.pyc``, tests or ``.DS_Store`` files.

Only the standard library is used (Python >= 3.11 for ``tomllib``).
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
import zipfile
from pathlib import Path

PACKAGES = ("orange_core", "orange_capabilities", "orange_runtime", "orange_server", "orange_cli")
CONTENT_DIRS = ("prompts", "locales", "kb-venues", "catalog", "csl", "skills", "templates")
REQUIRED_CONTENT_DIRS = ("prompts", "locales", "kb-venues", "catalog", "csl", "skills")
MOCK_MARKERS = (b"createMockBackend", b"orange.mock")
WHEEL_RE = re.compile(r"^(?P<name>[a-z_]+)-(?P<version>[^-]+)-py3-none-any\.whl$")
IGNORED_NAMES = {".DS_Store", ".gitkeep"}


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def content_files(root: Path) -> set[str]:
    """Content files a wheel must carry, as paths relative to ``content/`` (hidden files and caches skipped)."""
    found: set[str] = set()
    for sub in CONTENT_DIRS:
        base = root / sub
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            rel = path.relative_to(root)
            if not path.is_file() or path.name in IGNORED_NAMES:
                continue
            if any(part.startswith(".") or part == "__pycache__" for part in rel.parts):
                continue
            found.add(rel.as_posix())
    return found


def pyproject_versions(root: Path) -> dict[str, str]:
    versions: dict[str, str] = {}
    for pyproject in sorted((root / "packages").glob("*/pyproject.toml")):
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        project = data.get("project", {})
        versions[str(project.get("name", pyproject.parent.name)).replace("-", "_")] = str(
            project.get("version")
        )
    return versions


def check(dist: Path, *, allow_missing_web: bool) -> list[str]:
    problems: list[str] = []
    wheels: dict[str, Path] = {}
    versions: set[str] = set()
    for path in sorted(dist.glob("*.whl")):
        match = WHEEL_RE.match(path.name)
        if not match or match["name"] not in PACKAGES:
            continue
        if match["name"] in wheels:
            problems.append(
                f"more than one wheel for {match['name']}: {wheels[match['name']].name}, {path.name}"
            )
        wheels[match["name"]] = path
        versions.add(match["version"])
    for name in PACKAGES:
        if name not in wheels:
            problems.append(f"missing wheel for {name} in {dist}")
    if len(versions) > 1:
        problems.append(f"wheels have different versions: {sorted(versions)}")
    root = repo_root()
    declared = pyproject_versions(root)
    for name, version in sorted(declared.items()):
        if versions and version not in versions:
            problems.append(
                f"packages/*/pyproject.toml declares {name} {version}, wheels are {sorted(versions)}"
            )
    if problems:
        return problems

    for name, path in wheels.items():
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            for entry in names:
                parts = entry.split("/")
                if "__pycache__" in parts or entry.endswith(".pyc") or parts[-1] == ".DS_Store":
                    problems.append(f"{path.name}: unexpected file {entry}")
                if "tests" in parts[:-1]:
                    problems.append(f"{path.name}: test file shipped: {entry}")
            problems += _check_license(path.name, zf, names, root / "LICENSE")
            if name == "orange_core":
                problems += _check_content(path.name, names, root / "content")
                if "orange_core/papers/word_filter.lua" not in names:
                    problems.append(f"{path.name}: orange_core/papers/word_filter.lua missing")
            elif name == "orange_server":
                problems += _check_web(path.name, zf, names, allow_missing_web=allow_missing_web)
            elif name == "orange_cli":
                problems += _check_entry_point(path.name, zf, names)
    return problems


def _check_license(wheel: str, zf: zipfile.ZipFile, names: list[str], license_file: Path) -> list[str]:
    shipped = [n for n in names if n.endswith(".dist-info/licenses/LICENSE")]
    if not shipped:
        return [f"{wheel}: no LICENSE in *.dist-info/licenses/"]
    # compared without line endings: a Windows checkout may hold CRLF
    if zf.read(shipped[0]).splitlines() != license_file.read_bytes().splitlines():
        return [f"{wheel}: its LICENSE differs from the repository's LICENSE"]
    return []


def _check_content(wheel: str, names: list[str], content_root: Path) -> list[str]:
    problems: list[str] = []
    prefix = "orange_core/_content/"
    shipped = {n[len(prefix) :] for n in names if n.startswith(prefix) and not n.endswith("/")}
    for sub in REQUIRED_CONTENT_DIRS:
        if not any(s.startswith(sub + "/") for s in shipped):
            problems.append(f"{wheel}: {prefix}{sub}/ is empty or missing")
    for locale in ("en", "zh-CN"):
        if not any(s.startswith(f"locales/{locale}/") for s in shipped):
            problems.append(f"{wheel}: locale {locale} missing from {prefix}locales/")
    expected = content_files(content_root)
    missing = sorted(expected - shipped)
    if missing:
        shown = ", ".join(missing[:8]) + (" …" if len(missing) > 8 else "")
        problems.append(f"{wheel}: {len(missing)} content file(s) of the checkout are not bundled: {shown}")
    return problems


def _check_web(wheel: str, zf: zipfile.ZipFile, names: list[str], *, allow_missing_web: bool) -> list[str]:
    static = "orange_server/static/"
    if f"{static}index.html" not in names:
        if allow_missing_web:
            print(f"note: {wheel} has no web UI (orange_server/static/index.html); --allow-missing-web given")
            return []
        return [f"{wheel}: {static}index.html missing (run scripts/build_web.sh before building)"]
    problems: list[str] = []
    if not any(n.startswith(f"{static}assets/") and n.endswith(".js") for n in names):
        problems.append(f"{wheel}: no {static}assets/*.js")
    for entry in names:
        if entry.startswith(static) and entry.endswith((".js", ".html")):
            data = zf.read(entry)
            if any(marker in data for marker in MOCK_MARKERS):
                problems.append(f"{wheel}: {entry} contains the in-browser mock backend")
    return problems


def _check_entry_point(wheel: str, zf: zipfile.ZipFile, names: list[str]) -> list[str]:
    entry_points = [n for n in names if n.endswith(".dist-info/entry_points.txt")]
    if not entry_points:
        return [f"{wheel}: no entry_points.txt"]
    text = zf.read(entry_points[0]).decode("utf-8")
    if not re.search(r"^orange\s*=\s*orange_cli\.main:app\s*$", text, re.MULTILINE):
        return [f"{wheel}: console script 'orange = orange_cli.main:app' missing"]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dist", type=Path, help="folder with the built wheels")
    parser.add_argument(
        "--allow-missing-web",
        action="store_true",
        help="accept an orange-server wheel without the built web UI",
    )
    args = parser.parse_args(argv)
    if not args.dist.is_dir():
        print(f"verify_wheels: {args.dist} is not a folder", file=sys.stderr)
        return 2
    problems = check(args.dist, allow_missing_web=args.allow_missing_web)
    if problems:
        print("verify_wheels: FAILED", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    for path in sorted(args.dist.glob("orange_*.whl")):
        with zipfile.ZipFile(path) as zf:
            print(f"  ok  {path.name}  ({len(zf.namelist())} files, {path.stat().st_size // 1024} KiB)")
    print("verify_wheels: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
