"""The built-in optional components (plan §5.16, D8, D10), pinned.

Every version below was checked on PyPI, Hugging Face, ModelScope and Docker Hub on 2026-12-04 and was
released before the workspace's ``[tool.uv] exclude-newer`` cutoff (the 7-day rule). The Python
components are hash-locked in ``content/components/locks/<id>.txt`` (``scripts/lock_components.py``).

* ``qwen3-embedding`` / ``qwen3-reranker`` — Qwen3-Embedding-0.6B and Qwen3-Reranker-0.6B (Apache-2.0)
  through sentence-transformers, served to Orange as the ``local`` provider (``local:qwen3-embedding-0.6b``,
  ``local:qwen3-reranker-0.6b``; D8 "嵌入和重排默认用本地的 Qwen3-Embedding-0.6B 和 Qwen3-Reranker-0.6B").
  Model files are fixed by revision and checked by SHA-256 (the same bytes on both hubs).
* ``mineru`` — MinerU 4.2.3, tier-1 PDF parser (D8, ``docs/dev/PDF-PARSER-BENCH.md``). Its licence is
  the "MinerU Open Source License" (Apache-2.0 plus extra terms), so the user accepts it explicitly.
  Orange calls it only as a separate program over a pipe (never imported, vendored or linked).
* ``grobid`` — GROBID 0.9.1 (CRF models, amd64 + arm64 image), bibliographic metadata of PDFs.
* ``texlive`` — the TeX Live Docker image the paper build uses (``orange_core.papers.engine``; D10).
"""

from __future__ import annotations

import os
import platform
import sys

from orange_core.components.model import ComponentSpec, DockerImage, HubRef, ModelArtifact

__all__ = [
    "BUILTIN_COMPONENTS",
    "EXCLUDE_NEWER",
    "LOCAL_PROVIDER_ID",
    "RUNNER_PROTOCOL",
    "TEX_DOCKER_IMAGE",
    "TEX_DOCKER_IMAGE_ENV",
    "current_platform",
    "docker_reference",
    "get_definitions",
]

#: Provider id of Orange's own local models (reserved: no configured provider may use it).
LOCAL_PROVIDER_ID = "local"
#: Version of the JSON-lines protocol between Orange and the component runner; part of the fingerprint.
RUNNER_PROTOCOL = 1
#: Resolution cutoff of the component locks (= ``[tool.uv] exclude-newer`` of the root pyproject.toml).
EXCLUDE_NEWER = "2026-11-20T00:00:00Z"
#: The TeX Live image of ``orange_core.papers.engine.DEFAULT_DOCKER_IMAGE`` (components cannot import
#: papers; a test keeps the two equal) and its override variable.
TEX_DOCKER_IMAGE = "texlive/texlive:TL2025-historic"
TEX_DOCKER_IMAGE_ENV = "ORANGE_TEX_DOCKER_IMAGE"

_UV_PLATFORMS = ("darwin-arm64", "linux-x86_64")
_DOCKER_PLATFORMS = ("darwin-arm64", "darwin-x86_64", "linux-x86_64", "linux-aarch64")

_QWEN_REQUIREMENTS = (
    "sentence-transformers==6.3.0",
    "transformers==5.23.0",
    "torch==2.15.0",
    "huggingface-hub==2.4.0",
    "modelscope==1.40.3",
)

BUILTIN_COMPONENTS: tuple[ComponentSpec, ...] = (
    ComponentSpec(
        id="qwen3-embedding",
        kind="uv",
        provides=("embedder",),
        version="0.6B",
        license="Apache-2.0",
        license_url="https://huggingface.co/Qwen/Qwen3-Embedding-0.6B",
        homepage="https://huggingface.co/Qwen/Qwen3-Embedding-0.6B",
        approx_download_mb=2300,
        platforms=_UV_PLATFORMS,
        python="3.12",
        requirements=_QWEN_REQUIREMENTS,
        exclude_newer=EXCLUDE_NEWER,
        lock="qwen3-embedding.txt",
        runner_args=("--task", "embed", "--model", "Qwen3-Embedding-0.6B"),
        models=(
            ModelArtifact(
                name="Qwen3-Embedding-0.6B",
                huggingface=HubRef(
                    repo="Qwen/Qwen3-Embedding-0.6B", revision="97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
                ),
                modelscope=HubRef(
                    repo="Qwen/Qwen3-Embedding-0.6B", revision="dd3e37eb506b3addbd930037796e25d349ae9010"
                ),
                verify_sha256={
                    "model.safetensors": "0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd",
                    "tokenizer.json": "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a",
                },
                license="Apache-2.0",
            ),
        ),
        model_download="hub",
        model_ids=("local:qwen3-embedding-0.6b",),
        dimensions=1024,
    ),
    ComponentSpec(
        id="qwen3-reranker",
        kind="uv",
        provides=("reranker",),
        version="0.6B",
        license="Apache-2.0",
        license_url="https://huggingface.co/Qwen/Qwen3-Reranker-0.6B",
        homepage="https://huggingface.co/Qwen/Qwen3-Reranker-0.6B",
        approx_download_mb=2300,
        platforms=_UV_PLATFORMS,
        python="3.12",
        requirements=_QWEN_REQUIREMENTS,
        exclude_newer=EXCLUDE_NEWER,
        lock="qwen3-reranker.txt",
        runner_args=("--task", "rerank", "--model", "Qwen3-Reranker-0.6B"),
        models=(
            ModelArtifact(
                name="Qwen3-Reranker-0.6B",
                huggingface=HubRef(
                    repo="Qwen/Qwen3-Reranker-0.6B", revision="e61197ed45024b0ed8a2d74b80b4d909f1255473"
                ),
                modelscope=HubRef(
                    repo="Qwen/Qwen3-Reranker-0.6B", revision="0311d7b88fd535395d154b17fe08f85327306508"
                ),
                verify_sha256={
                    "model.safetensors": "27cd75a405b9c1b46b59abfd88aaa209e6fed2a1972cde9b70e7659537c5e65b",
                    "tokenizer.json": "aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4",
                },
                license="Apache-2.0",
            ),
        ),
        model_download="hub",
        model_ids=("local:qwen3-reranker-0.6b",),
    ),
    ComponentSpec(
        id="mineru",
        kind="uv",
        provides=("pdf_parser",),
        version="4.2.3",
        license="LicenseRef-MinerU-Open-Source-License",
        license_url="https://github.com/opendatalab/MinerU/blob/master/LICENSE.md",
        license_review=True,
        homepage="https://github.com/opendatalab/MinerU",
        approx_download_mb=2100,
        platforms=_UV_PLATFORMS,
        python="3.12",
        requirements=("mineru==4.2.3",),
        exclude_newer=EXCLUDE_NEWER,
        lock="mineru.txt",
        runner_args=("--task", "parse"),
        model_download="mineru",
    ),
    ComponentSpec(
        id="grobid",
        kind="docker",
        provides=("pdf_metadata",),
        version="0.9.1",
        license="Apache-2.0",
        license_url="https://github.com/grobidOrg/grobid/blob/master/LICENSE",
        homepage="https://github.com/grobidOrg/grobid",
        approx_download_mb=500,
        platforms=_DOCKER_PLATFORMS,
        docker=DockerImage(
            image="grobid/grobid:0.9.1-crf",
            digest="sha256:223957791ac2bbe48609dcc58a689b16b60baeae13a8734ef440ae6bfb38f4cd",
            port=8070,
        ),
    ),
    ComponentSpec(
        id="texlive",
        kind="docker",
        provides=("tex",),
        version="TL2025",
        license="LicenseRef-TeX-Live",
        license_url="https://tug.org/texlive/copying.html",
        homepage="https://hub.docker.com/r/texlive/texlive",
        approx_download_mb=2600,
        platforms=_DOCKER_PLATFORMS,
        docker=DockerImage(image=TEX_DOCKER_IMAGE, env_override=TEX_DOCKER_IMAGE_ENV),
    ),
)


def get_definitions() -> dict[str, ComponentSpec]:
    """Component id → definition (built-ins, in display order)."""
    return {spec.id: spec for spec in BUILTIN_COMPONENTS}


def current_platform() -> str:
    """``<sys.platform>-<machine>``: ``darwin-arm64``, ``linux-x86_64``, ``linux-aarch64`` …"""
    machine = platform.machine().lower() or "unknown"
    if machine == "amd64":
        machine = "x86_64"
    if sys.platform == "darwin" and machine == "aarch64":
        machine = "arm64"
    return f"{sys.platform}-{machine}"


def docker_reference(image: DockerImage) -> str:
    """What ``docker pull`` / ``docker run`` gets: the override variable's value, else
    ``image@digest`` when pinned, else ``image``."""
    override = (os.environ.get(image.env_override) or "").strip() if image.env_override else ""
    if override:
        return override
    return f"{image.image}@{image.digest}" if image.digest else image.image
