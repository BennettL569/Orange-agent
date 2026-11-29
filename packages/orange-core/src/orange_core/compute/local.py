"""``local`` — this computer as a compute backend (descriptor only in this release).

:meth:`LocalBackend.check` reports what is here: OS, architecture, the Python Orange runs on, CPU
count, memory, an Apple GPU (Apple silicon: Metal, shared memory) and NVIDIA GPUs when
``nvidia-smi`` is installed. Nothing leaves the machine.
"""

from __future__ import annotations

import os
import platform
import shutil
import sys
import time
from collections.abc import Callable

from orange_core.compute._proc import ProcResult, run_argv
from orange_core.compute.backend import BackendCapabilities, BackendInfo, CheckReport, DescriptorBackend
from orange_core.compute.probe import clean_text, parse_nvidia_smi
from orange_core.compute.record import GpuInfo, Hardware

__all__ = ["LOCAL_BACKEND_ID", "LocalBackend", "local_hardware"]

LOCAL_BACKEND_ID = "local"

Runner = Callable[[list[str], float], ProcResult]


def _default_runner(argv: list[str], timeout: float) -> ProcResult:
    return run_argv(argv, timeout=timeout)


def _memory_gb(runner: Runner) -> float | None:
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        size = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and size > 0:
            return round(pages * size / 1024**3, 1)
    except (AttributeError, ValueError, OSError):
        pass
    if sys.platform == "darwin":
        out = runner(["sysctl", "-n", "hw.memsize"], 5.0)
        if out.returncode == 0 and out.stdout.strip().isdigit():
            return round(int(out.stdout.strip()) / 1024**3, 1)
    return None


def _apple_gpu(runner: Runner) -> GpuInfo | None:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        return None
    chip = None
    sysctl = shutil.which("sysctl") or "/usr/sbin/sysctl"
    out = runner([sysctl, "-n", "machdep.cpu.brand_string"], 5.0)
    if out.returncode == 0 and out.stdout.strip():
        chip = clean_text(out.stdout.strip(), 100)
    name = f"{chip} GPU" if chip and chip.lower().startswith("apple") else "Apple GPU"
    return GpuInfo(name=name, vendor="apple", memory_mb=None)


def _nvidia(runner: Runner) -> tuple[list[GpuInfo], str | None]:
    exe = shutil.which("nvidia-smi")
    if exe is None:
        return [], None
    out = runner(
        [exe, "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
        10.0,
    )
    if out.returncode != 0:
        return [], None
    return parse_nvidia_smi(out.stdout)


def local_hardware(runner: Runner | None = None) -> Hardware:
    """Hardware facts of this computer (used by ``local`` checks and recorded with imported runs)."""
    run = runner or _default_runner
    gpus: list[GpuInfo] = []
    apple = _apple_gpu(run)
    if apple is not None:
        gpus.append(apple)
    nvidia, driver = _nvidia(run)
    gpus.extend(nvidia)
    return Hardware(
        os=clean_text(f"{platform.system()} {platform.release()}".strip(), 200) or None,
        arch=platform.machine() or None,
        cpus=os.cpu_count(),
        memory_gb=_memory_gb(run),
        gpus=gpus,
        driver=driver,
        python=platform.python_version(),
    )


class LocalBackend(DescriptorBackend):
    """This computer. Always present; cannot be configured or removed."""

    kind = "local"

    def __init__(self, backend_id: str = LOCAL_BACKEND_ID, *, runner: Runner | None = None) -> None:
        self.id = backend_id
        self._runner = runner

    def describe(self) -> BackendInfo:
        return BackendInfo(
            id=self.id,
            kind=self.kind,
            builtin=True,
            execution="planned",
            capabilities=BackendCapabilities(execute=False, remote=False),
        )

    def check(self) -> CheckReport:
        started = time.perf_counter()
        hw = local_hardware(self._runner)
        return CheckReport(
            backend_id=self.id,
            kind=self.kind,
            ok=True,
            reachable=True,
            latency_ms=round((time.perf_counter() - started) * 1000),
            os=platform.system() or None,
            arch=hw.arch,
            python=hw.python,
            cpus=hw.cpus,
            memory_gb=hw.memory_gb,
            gpus=hw.gpus,
            details={"release": platform.release(), "driver": hw.driver}
            if hw.driver
            else {"release": platform.release()},
        )
