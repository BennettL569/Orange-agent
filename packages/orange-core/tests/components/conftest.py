"""Fixtures of the optional-component tests: small pinned test definitions and a manager whose runner is
fake (``orange_core.components.testing``). Nothing here runs ``uv``/``docker`` or downloads a model."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest
from orange_core.components import ComponentManager
from orange_core.components.definitions import get_definitions
from orange_core.components.model import ComponentSpec, HubRef, ModelArtifact
from orange_core.components.testing import FakeRunner, fake_manager

WEIGHTS = b"fake weights"
TOKENIZER = b'{"fake": "tokenizer"}'
POOLING = b'{"pooling_mode_lasttoken": true}'


def fake_definitions() -> dict[str, ComponentSpec]:
    """The built-ins, with the Qwen model hashes replaced by those of the fake files (the real locks,
    images and everything else stay)."""
    defs = get_definitions()
    out: dict[str, ComponentSpec] = {}
    for cid, spec in defs.items():
        if spec.models:
            models = tuple(
                ModelArtifact(
                    name=m.name,
                    huggingface=HubRef(repo=m.huggingface.repo, revision=m.huggingface.revision)
                    if m.huggingface
                    else None,
                    modelscope=HubRef(repo=m.modelscope.repo, revision=m.modelscope.revision)
                    if m.modelscope
                    else None,
                    verify_sha256={
                        "model.safetensors": hashlib.sha256(WEIGHTS).hexdigest(),
                        "tokenizer.json": hashlib.sha256(TOKENIZER).hexdigest(),
                        "1_Pooling/config.json": hashlib.sha256(POOLING).hexdigest(),
                        "config.json": hashlib.sha256(b"{}").hexdigest(),
                    },
                    license=m.license,
                )
                for m in spec.models
            )
            spec = spec.model_copy(update={"models": models})
        out[cid] = spec
    return out


def model_files() -> dict[str, dict[str, bytes]]:
    files = {
        "model.safetensors": WEIGHTS,
        "tokenizer.json": TOKENIZER,
        "1_Pooling/config.json": POOLING,
        "config.json": b"{}",
        ".cache/huggingface/download/model.safetensors.metadata": b"hub bookkeeping",  # hidden: ignored
    }
    return {"Qwen3-Embedding-0.6B": dict(files), "Qwen3-Reranker-0.6B": dict(files)}


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner(model_files=model_files())


@pytest.fixture
def manager(orange_home: Path, runner: FakeRunner) -> Iterator[ComponentManager]:
    mgr = fake_manager(orange_home, runner=runner, definitions=fake_definitions())
    yield mgr
    mgr.shutdown()


@pytest.fixture
def defs() -> dict[str, ComponentSpec]:
    return fake_definitions()
