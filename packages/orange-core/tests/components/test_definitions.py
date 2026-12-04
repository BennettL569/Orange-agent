"""The built-in component definitions: exact pins, hash locks, licences, the TeX image (plan §5.16, D8)."""

from __future__ import annotations

import importlib.util
import re
import sys
import tomllib
from pathlib import Path

import pytest
from orange_core.components.definitions import (
    BUILTIN_COMPONENTS,
    EXCLUDE_NEWER,
    LOCAL_PROVIDER_ID,
    TEX_DOCKER_IMAGE,
    TEX_DOCKER_IMAGE_ENV,
    docker_reference,
    get_definitions,
)
from orange_core.components.locks import (
    fingerprint,
    lock_path,
    lock_problems,
    parse_lock,
    split_pin,
)
from orange_core.components.model import DockerImage

REPO = Path(__file__).resolve().parents[4]
SPDX_OR_REF = re.compile(r"^(LicenseRef-[A-Za-z0-9.-]+|[A-Za-z0-9.+-]+)$")


def test_builtin_ids_and_capabilities() -> None:
    defs = get_definitions()
    assert list(defs) == ["qwen3-embedding", "qwen3-reranker", "mineru", "grobid", "texlive"]
    assert defs["qwen3-embedding"].provides == ("embedder",)
    assert defs["qwen3-reranker"].provides == ("reranker",)
    assert defs["mineru"].provides == ("pdf_parser",)
    assert defs["grobid"].provides == ("pdf_metadata",)
    assert defs["texlive"].provides == ("tex",)
    assert defs["qwen3-embedding"].model_ids == ("local:qwen3-embedding-0.6b",)
    assert defs["qwen3-embedding"].dimensions == 1024
    assert defs["qwen3-reranker"].model_ids == ("local:qwen3-reranker-0.6b",)
    assert LOCAL_PROVIDER_ID == "local"


@pytest.mark.parametrize("spec", [s for s in BUILTIN_COMPONENTS if s.kind == "uv"], ids=lambda s: s.id)
def test_uv_components_are_exactly_pinned_and_hash_locked(spec) -> None:  # type: ignore[no-untyped-def]
    assert spec.python == "3.12"
    assert spec.requirements, spec.id
    for requirement in spec.requirements:
        name, version = split_pin(requirement)  # raises unless "name==version"
        assert name and re.match(r"^\d+(\.\d+)+$", version), requirement
    path = lock_path(spec)
    assert path is not None and path.is_file(), path
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Hash lock of the Orange optional component"), "header names the generator"
    assert "scripts/lock_components.py" in text.splitlines()[0]
    assert lock_problems(spec, text) == []
    locked = parse_lock(text)
    for requirement in spec.requirements:
        name, version = split_pin(requirement)
        assert locked[name] == version
    # every requirement line of the lock carries at least one sha256
    entries = re.split(r"\n(?=[A-Za-z0-9])", text.split("\n", 2)[2])
    assert entries and all("--hash=sha256:" in e for e in entries if e.strip() and not e.startswith("#"))


def test_exclude_newer_matches_the_workspace_cutoff() -> None:
    root = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    cutoff = root["tool"]["uv"]["exclude-newer"]
    assert EXCLUDE_NEWER <= cutoff
    for spec in BUILTIN_COMPONENTS:
        if spec.kind == "uv":
            assert spec.exclude_newer == EXCLUDE_NEWER


def test_licences_are_recorded_and_mineru_needs_acceptance() -> None:
    for spec in BUILTIN_COMPONENTS:
        assert SPDX_OR_REF.match(spec.license), spec.license
        assert spec.license_url.startswith("https://")
        assert spec.homepage.startswith("https://")
        assert spec.approx_download_mb > 0
        for model in spec.models:
            assert model.license
    defs = get_definitions()
    assert defs["mineru"].license == "LicenseRef-MinerU-Open-Source-License"
    assert defs["mineru"].license_review is True
    assert [s.id for s in BUILTIN_COMPONENTS if s.license_review] == ["mineru"]
    assert defs["qwen3-embedding"].license == "Apache-2.0"
    assert defs["grobid"].license == "Apache-2.0"


def test_models_are_pinned_to_revisions_and_hashes() -> None:
    for spec in BUILTIN_COMPONENTS:
        for model in spec.models:
            for ref in (model.huggingface, model.modelscope):
                assert ref is not None and re.fullmatch(r"[0-9a-f]{40}", ref.revision), ref
            assert set(model.verify_sha256) == {"model.safetensors", "tokenizer.json"}
            assert all(re.fullmatch(r"[0-9a-f]{64}", h) for h in model.verify_sha256.values())


def test_docker_images() -> None:
    grobid = get_definitions()["grobid"].docker
    assert grobid is not None and grobid.port == 8070
    assert grobid.digest is not None and re.fullmatch(r"sha256:[0-9a-f]{64}", grobid.digest)
    assert docker_reference(grobid) == f"grobid/grobid:0.9.1-crf@{grobid.digest}"
    texlive = get_definitions()["texlive"].docker
    assert texlive is not None and texlive.env_override == TEX_DOCKER_IMAGE_ENV
    assert docker_reference(texlive) == TEX_DOCKER_IMAGE


def test_tex_image_matches_the_paper_build_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    from orange_core.papers import engine

    assert TEX_DOCKER_IMAGE == engine.DEFAULT_DOCKER_IMAGE
    assert TEX_DOCKER_IMAGE_ENV == "ORANGE_TEX_DOCKER_IMAGE"
    assert TEX_DOCKER_IMAGE_ENV in Path(engine.__file__).read_text(encoding="utf-8")
    monkeypatch.setenv(TEX_DOCKER_IMAGE_ENV, "registry.example/texlive:mine")
    assert docker_reference(DockerImage(image=TEX_DOCKER_IMAGE, env_override=TEX_DOCKER_IMAGE_ENV)) == (
        "registry.example/texlive:mine"
    )


def test_fingerprint_changes_with_the_pins() -> None:
    spec = get_definitions()["qwen3-embedding"]
    same = fingerprint(spec)
    assert same == fingerprint(spec) and re.fullmatch(r"[0-9a-f]{64}", same)
    bumped = spec.model_copy(update={"requirements": ("sentence-transformers==9.9.9",)})
    assert fingerprint(bumped) != same
    other_model = spec.model_copy(update={"models": ()})
    assert fingerprint(other_model) != same


def test_lock_problems_reports_missing_hashes_and_wrong_versions() -> None:
    spec = get_definitions()["mineru"]
    bad = "# header\nmineru==4.2.2 \\\n    --hash=sha256:" + "0" * 64 + "\nrequests==2.0.0\n"
    problems = lock_problems(spec, bad)
    assert any("mineru==4.2.3 is locked as '4.2.2'" in p for p in problems)
    assert any("requests has no --hash" in p for p in problems)
    with pytest.raises(ValueError):
        split_pin("torch>=2")


def test_lock_script_check_passes() -> None:
    script = REPO / "scripts" / "lock_components.py"
    module_spec = importlib.util.spec_from_file_location("lock_components", script)
    assert module_spec is not None and module_spec.loader is not None
    module = importlib.util.module_from_spec(module_spec)
    sys.modules["lock_components"] = module
    try:
        module_spec.loader.exec_module(module)
        assert module.check([]) == 0
    finally:
        sys.modules.pop("lock_components", None)
