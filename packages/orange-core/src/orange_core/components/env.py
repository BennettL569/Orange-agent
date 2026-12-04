"""Environments of component processes (plan §5.16, §5.17 item 8, §5.18).

* :func:`base_env` — nothing of Orange's own environment but ``PATH``, ``HOME``, user, locale and temp
  dir (no ``ORANGE_*``, no ``ORANGE_SECRET_*``, no API keys), the privacy switches
  (:data:`PRIVACY_ENV`: Hugging Face, MinerU and generic telemetry off) and the component's own folders,
  so caches and models stay inside ``<components>/<id>/``.
* :func:`install_env` — :func:`base_env` plus the download mirrors
  (:func:`orange_core.mirrors.component_env` of the effective ``[mirrors]``), the user's proxy and CA
  settings and ``UV_EXCLUDE_NEWER``. Installs are the only time a component touches the network.
* :func:`runtime_env` — :func:`base_env` plus the offline switches (:data:`OFFLINE_ENV`), no proxy at
  all, and the ``[components] device`` choice: ``ORANGE_COMPONENT_DEVICE`` for Orange's runner (the Qwen
  models) and, for ``cpu``, MinerU's own switches (:data:`CPU_ONLY_ENV`: ``MINERU_DEVICE_MODE``, its table
  models' ``MINERU_TABLE_DEVICE`` and ``MINERU_LLAMA_CPP_BACKEND``; read by MinerU 4.2.3's
  ``mineru.model.runtime``). Workers also run under :func:`network_sandbox_prefix` where the OS offers one (macOS
  ``sandbox-exec`` denying all outbound IP traffic; Linux ``unshare -rn``, probed once because Ubuntu
  24.04 restricts unprivileged user namespaces), so a component cannot send anything even if a library
  tried to.
"""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from orange_core.components.model import ComponentSpec
from orange_core.mirrors import EffectiveMirrors, component_env

__all__ = [
    "BASE_KEEP",
    "CPU_ONLY_ENV",
    "INSTALL_KEEP",
    "OFFLINE_ENV",
    "PRIVACY_ENV",
    "SANDBOX_PROFILE",
    "base_env",
    "component_dirs",
    "install_env",
    "network_sandbox_prefix",
    "runtime_env",
]

BASE_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SYSTEMROOT")
#: Passed to install steps only: downloads must work behind the user's proxy / with their CA bundle, and
#: uv may use the user's own cache and Python folder.
INSTALL_KEEP = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "UV_NATIVE_TLS",
    "UV_CACHE_DIR",
    "UV_PYTHON_INSTALL_DIR",
)

#: Telemetry and analytics switches of the libraries inside the components (always set).
PRIVACY_ENV: dict[str, str] = {
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
    "DISABLE_TELEMETRY": "1",
    "DO_NOT_TRACK": "1",
    "MINERU_TELEMETRY_DISABLED": "1",
    "ANONYMIZED_TELEMETRY": "False",
    "SCARF_NO_ANALYTICS": "true",
    "TOKENIZERS_PARALLELISM": "false",
    "PYTHONNOUSERSITE": "1",
    "PYTHONIOENCODING": "utf-8",
}

#: Run time: models come from the component folder only.
OFFLINE_ENV: dict[str, str] = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
    "MINERU_MODEL_SOURCE": "local",
    "NO_PROXY": "*",
    "no_proxy": "*",
}

#: ``[components] device = "cpu"``: what keeps MinerU off the GPU (MinerU chooses CUDA / MPS by itself
#: otherwise; the Qwen models get the device from the runner's ``--device``).
CPU_ONLY_ENV: dict[str, str] = {
    "MINERU_DEVICE_MODE": "cpu",
    "MINERU_TABLE_DEVICE": "cpu",
    "MINERU_LLAMA_CPP_BACKEND": "cpu",
}

#: macOS sandbox profile of a component worker: everything allowed except outbound IP traffic
#: (connections to localhost included: a local proxy would otherwise forward it).
SANDBOX_PROFILE = "(version 1)(allow default)(deny network-outbound (remote ip))"


def component_dirs(component_dir: Path) -> dict[str, str]:
    """Cache and model folders of a component (inside its own folder)."""
    cache = component_dir / "cache"
    return {
        "HF_HOME": str(component_dir / "hf"),
        "MODELSCOPE_CACHE": str(component_dir / "modelscope"),
        "MINERU_HOME": str(component_dir / "home"),
        "XDG_CACHE_HOME": str(cache),
        "TORCH_HOME": str(cache / "torch"),
        "MPLCONFIGDIR": str(cache / "matplotlib"),
    }


def base_env(component_dir: Path, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The clean environment every component process starts from (module docstring)."""
    source = os.environ if environ is None else environ
    env = {key: source[key] for key in BASE_KEEP if key in source}
    env.update(PRIVACY_ENV)
    env.update(component_dirs(component_dir))
    return env


def install_env(
    spec: ComponentSpec,
    component_dir: Path,
    mirrors: EffectiveMirrors,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Environment of the install steps of ``spec``: downloads through the configured mirrors."""
    source = os.environ if environ is None else environ
    env = base_env(component_dir, source)
    env.update({key: source[key] for key in INSTALL_KEEP if key in source})
    env.update(component_env(mirrors))
    if env.get("MINERU_MODEL_SOURCE") not in ("huggingface", "modelscope"):
        env.pop("MINERU_MODEL_SOURCE", None)  # "auto": MinerU's own default
    if spec.exclude_newer:
        env["UV_EXCLUDE_NEWER"] = spec.exclude_newer
    # uv's package cache inside the component (removing the component frees it; uv links from it, so
    # it costs no extra space on the same disk) unless the user chose a cache of their own
    env.setdefault("UV_CACHE_DIR", str(component_dir / "cache" / "uv"))
    env["UV_NO_CONFIG"] = "1"  # no uv.toml of the user's projects changes how a component installs
    return env


def runtime_env(
    component_dir: Path, *, device: str = "auto", environ: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Environment of a component worker: offline, no proxy (module docstring)."""
    env = base_env(component_dir, environ)
    env.update(OFFLINE_ENV)
    env["ORANGE_COMPONENT_DEVICE"] = device
    if device == "cpu":
        env.update(CPU_ONLY_ENV)
    return env


@functools.cache
def _sandbox_prefix() -> tuple[str, ...]:
    if sys.platform == "darwin":
        tool = shutil.which("sandbox-exec") or (
            "/usr/bin/sandbox-exec" if Path("/usr/bin/sandbox-exec").exists() else None
        )
        if tool and _probe([tool, "-p", SANDBOX_PROFILE, "/usr/bin/true"]):
            return (tool, "-p", SANDBOX_PROFILE)
        return ()
    if sys.platform.startswith("linux"):
        tool = shutil.which("unshare")
        if tool and _probe([tool, "-rn", "true"]):
            return (tool, "-rn")
    return ()


def _probe(argv: list[str]) -> bool:
    try:
        res = subprocess.run(argv, capture_output=True, timeout=10, check=False, env={"PATH": os.defpath})
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0


def network_sandbox_prefix() -> list[str]:
    """Command prefix that keeps a worker off the network, or ``[]`` (probed once per process)."""
    return list(_sandbox_prefix())
