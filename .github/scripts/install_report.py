#!/usr/bin/env python3
"""Combine the per-platform reports of install-test.yml (M0 P1-7) into one table. Stdlib only.

    python3 .github/scripts/install_report.py REPORTS_DIR [--out summary.md]
    python3 .github/scripts/install_report.py --self-test

REPORTS_DIR holds one folder per job (the downloaded ``install-report-*`` artifacts), each with the
``report.json`` that ``packaging/install_test.sh`` wrote. The table lists, per platform: result, time
from the start of the installer to the end of ``orange init`` (limit: P1-7, 10 minutes), the installed
core size after first use (limit: §5.16, 300 MB) and the failed steps. A missing report (a job that
died before writing one) is listed as such. Written to ``--out`` and to ``$GITHUB_STEP_SUMMARY`` when set.

The exit status is always 0: each job already failed or passed on its own gates; this is the overview.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any


def load_reports(root: Path) -> list[tuple[str, dict[str, Any] | None]]:
    """``(job folder name, report or None)`` for every folder under ``root``, sorted by name."""
    rows: list[tuple[str, dict[str, Any] | None]] = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        path = folder / "report.json"
        try:
            rows.append((folder.name, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, json.JSONDecodeError):
            rows.append((folder.name, None))
    return rows


def _num(value: Any, unit: str) -> str:
    return "?" if value is None else f"{value} {unit}"


def render(rows: list[tuple[str, dict[str, Any] | None]]) -> str:
    lines = [
        "## Installation test (M0 P1-7, plan §5.16)",
        "",
        "| job | platform | mirror | result | download → `orange init` | core after first use | failed steps |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, report in rows:
        if report is None:
            lines.append(
                f"| {name} | ? | ? | **no report** (the job stopped early; see its log) | ? | ? | ? |"
            )
            continue
        platform = f"{report.get('os', '?')} {report.get('arch', '')}".strip()
        if report.get("wsl"):
            platform += f" ({report['wsl']})"
        result = "passed" if report.get("ok") else "**failed**"
        time = _num(report.get("total_seconds"), "s")
        time += f" / {report.get('max_seconds', '?')} s ({report.get('time_verdict', '?')})"
        size = _num(report.get("core_mib_after_use"), "MiB")
        size += f" / {report.get('max_core_mib', '?')} MiB ({report.get('size_verdict', '?')})"
        failed = report.get("failed_steps") or "—"
        lines.append(
            f"| {name} | {platform} | {report.get('mirror', '?')} | {result} | {time} | {size} | {failed} |"
        )
    lines += [
        "",
        "Times start with `install.sh` (uv, Python and the third-party packages are downloaded; Orange's own",
        "release files come from this run's build) and end when `orange init` returns. Sizes: see",
        "`packaging/measure_install.py`; per-package sizes are in each job's `report.md`.",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("reports", nargs="?", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.reports is None or not args.reports.is_dir():
        print("install_report: REPORTS_DIR must be a folder", file=sys.stderr)
        return 2
    text = render(load_reports(args.reports))
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)
    return 0


def self_test() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "install-report-ubuntu-24.04").mkdir()
        (root / "install-report-ubuntu-24.04" / "report.json").write_text(
            json.dumps(
                {
                    "ok": False,
                    "os": "Ubuntu 24.04.3 LTS",
                    "arch": "x86_64",
                    "wsl": "",
                    "mirror": "none",
                    "total_seconds": 41,
                    "max_seconds": 600,
                    "time_verdict": "pass",
                    "core_mib_after_use": 471.2,
                    "max_core_mib": 300,
                    "size_verdict": "warn",
                    "failed_steps": "",
                }
            ),
            encoding="utf-8",
        )
        (root / "install-report-wsl").mkdir()
        (root / "install-report-wsl" / "report.json").write_text(
            json.dumps({"ok": True, "os": "Ubuntu 24.04", "arch": "x86_64", "wsl": "WSL2", "mirror": "none"}),
            encoding="utf-8",
        )
        (root / "install-report-macos-latest").mkdir()  # job died before writing a report
        text = render(load_reports(root))
    checks = {
        "missing report listed": "| install-report-macos-latest | ? | ? | **no report**" in text,
        "time with verdict": "41 s / 600 s (pass)" in text,
        "size with verdict": "471.2 MiB / 300 MiB (warn)" in text,
        "failed result": "| **failed** |" in text,
        "wsl platform": "Ubuntu 24.04 x86_64 (WSL2)" in text,
        "unknown values": "? / ? s (?)" in text,
        "sorted by job": text.index("macos-latest") < text.index("ubuntu-24.04") < text.index("report-wsl"),
    }
    failed = [name for name, ok in checks.items() if not ok]
    for name in failed:
        print(f"install_report self-test FAILED: {name}", file=sys.stderr)
    if failed:
        print(text, file=sys.stderr)
        return 1
    print(f"install_report self-test OK ({len(checks)} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
