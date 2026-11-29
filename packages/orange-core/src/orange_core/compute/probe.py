"""Parsing of machine facts (CPU count, memory, GPUs) — shared by the local and the SSH check.

Everything here is defensive: the input comes from another machine or another program, so lines
are length-capped, control characters are dropped, numbers are parsed with regular expressions and
anything unexpected is ignored rather than raised.
"""

from __future__ import annotations

import re

from orange_core.compute.record import GpuInfo

__all__ = [
    "PROBE_BEGIN",
    "PROBE_END",
    "PROBE_SCRIPT",
    "ProbeFacts",
    "clean_text",
    "parse_nvidia_smi",
    "parse_probe",
    "parse_python_version",
]

PROBE_BEGIN = "orange-probe-begin 1"
PROBE_END = "orange-probe-end"

#: POSIX ``sh`` script sent on stdin to ``ssh … sh -s``. Fixed text: no user input is ever part of it.
PROBE_SCRIPT = f"""\
echo '{PROBE_BEGIN}'
printf 'uname %s\\n' "$(uname -sm 2>/dev/null)"
printf 'release %s\\n' "$(uname -r 2>/dev/null)"
printf 'python %s\\n' "$(python3 --version 2>&1 | head -n 1)"
printf 'nproc %s\\n' "$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null)"
printf 'meminfo %s\\n' "$(grep -i '^MemTotal:' /proc/meminfo 2>/dev/null)"
printf 'memsize %s\\n' "$(sysctl -n hw.memsize 2>/dev/null)"
if command -v nvidia-smi >/dev/null 2>&1; then
  nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>/dev/null | head -n 64 | while IFS= read -r line; do printf 'gpu %s\\n' "$line"; done
fi
echo '{PROBE_END}'
exit 0
"""

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_MAX_LINE = 500
_MAX_LINES = 400


def clean_text(value: str, limit: int = 200) -> str:
    return _CONTROL_RE.sub("", value).strip()[:limit]


def parse_python_version(text: str) -> str | None:
    m = re.search(r"Python\s+(\d+\.\d+(?:\.\d+)?(?:[a-z]+\d*)?)", text or "")
    return m.group(1) if m else None


def _int(text: str) -> int | None:
    m = re.search(r"\d+", text or "")
    return int(m.group(0)) if m else None


def parse_nvidia_smi(text: str) -> tuple[list[GpuInfo], str | None]:
    """``nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader`` →
    ``(gpus, driver)``. Lines like ``NVIDIA A100-SXM4-80GB, 81920 MiB, 550.54.15``."""
    gpus: list[GpuInfo] = []
    driver: str | None = None
    for raw in (text or "").splitlines()[:64]:
        line = clean_text(raw, _MAX_LINE)
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        name = clean_text(parts[0]) if parts else ""
        if not name or name.lower().startswith(("no devices", "nvidia-smi has failed", "failed")):
            continue
        memory = None
        if len(parts) > 1:
            m = re.match(r"(\d+)\s*(MiB|GiB|MB|GB)?", parts[1], re.IGNORECASE)
            if m:
                value = int(m.group(1))
                unit = (m.group(2) or "MiB").lower()
                memory = value * 1024 if unit in ("gib", "gb") else value
        if len(parts) > 2 and parts[2] and driver is None and re.match(r"^\d+(\.\d+)*$", parts[2]):
            driver = parts[2]
        gpus.append(GpuInfo(name=name, vendor="nvidia", memory_mb=memory))
    return gpus, driver


class ProbeFacts:
    """What :func:`parse_probe` found (every field optional)."""

    def __init__(self) -> None:
        self.complete = False
        self.os: str | None = None
        self.arch: str | None = None
        self.release: str | None = None
        self.python: str | None = None
        self.cpus: int | None = None
        self.memory_gb: float | None = None
        self.gpus: list[GpuInfo] = []
        self.driver: str | None = None


def parse_probe(stdout: str) -> ProbeFacts | None:
    """Parse the output of :data:`PROBE_SCRIPT`; ``None`` when the begin marker is missing.

    Text before the marker (a login banner, ``motd``) is skipped.
    """
    lines = (stdout or "").splitlines()[: _MAX_LINES + 50]
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == PROBE_BEGIN)
    except StopIteration:
        return None
    facts = ProbeFacts()
    gpu_lines: list[str] = []
    for raw in lines[start + 1 : start + 1 + _MAX_LINES]:
        line = raw[:_MAX_LINE]
        if line.strip() == PROBE_END:
            facts.complete = True
            break
        key, _, value = line.partition(" ")
        value = clean_text(value, _MAX_LINE)
        if key == "uname" and value:
            parts = value.split()
            facts.os = clean_text(parts[0], 50) if parts else None
            facts.arch = clean_text(parts[-1], 50) if len(parts) > 1 else None
        elif key == "release" and value:
            facts.release = clean_text(value, 100)
        elif key == "python":
            facts.python = parse_python_version(value)
        elif key == "nproc":
            n = _int(value)
            facts.cpus = n if n and 0 < n <= 100_000 else None
        elif key == "meminfo" and value:
            kb = _int(value.split(":", 1)[-1])
            if kb and facts.memory_gb is None:
                facts.memory_gb = round(kb / 1024 / 1024, 1)
        elif key == "memsize" and value:
            total = _int(value)
            if total and facts.memory_gb is None:
                facts.memory_gb = round(total / 1024**3, 1)
        elif key == "gpu" and value:
            gpu_lines.append(value)
    facts.gpus, facts.driver = parse_nvidia_smi("\n".join(gpu_lines))
    return facts
