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
    lock_header,
    lock_path,
    lock_problems,
    parse_lock,
    render_lock,
    split_lock,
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
    # the header records what the lock was resolved for
    header = lock_header(text)
    assert header["id"] == spec.id and header["python"] == spec.python
    assert header["exclude_newer"] == spec.exclude_newer == EXCLUDE_NEWER
    assert header["pins"] == " ".join(spec.requirements)
    # every requirement line of the lock carries at least one sha256
    _lines, body = split_lock(text)
    entries = re.split(r"\n(?=[A-Za-z0-9])", body)
    assert entries and all("--hash=sha256:" in e for e in entries if e.strip())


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
            # every file the loaders read is pinned, not only the weights (a mirror cannot change a
            # pooling setting, a prompt or a chat template)
            assert {
                "model.safetensors",
                "config.json",
                "config_sentence_transformers.json",
                "modules.json",
                "tokenizer.json",
                "tokenizer_config.json",
                "vocab.json",
                "merges.txt",
            } <= set(model.verify_sha256)
            assert not [f for f in model.verify_sha256 if f.startswith(".") or f == "README.md"]
            assert all(re.fullmatch(r"[0-9a-f]{64}", h) for h in model.verify_sha256.values())
    defs = get_definitions()
    assert "1_Pooling/config.json" in defs["qwen3-embedding"].models[0].verify_sha256
    reranker = defs["qwen3-reranker"].models[0].verify_sha256
    assert {"1_LogitScore/config.json", "sentence_bert_config.json", "chat_template.jinja"} <= set(reranker)


def test_docker_images() -> None:
    grobid = get_definitions()["grobid"].docker
    assert grobid is not None and grobid.port == 8070
    assert grobid.digest is not None and re.fullmatch(r"sha256:[0-9a-f]{64}", grobid.digest)
    assert docker_reference(grobid) == f"grobid/grobid:0.9.1-crf@{grobid.digest}"
    texlive = get_definitions()["texlive"].docker
    assert texlive is not None and texlive.env_override == TEX_DOCKER_IMAGE_ENV
    assert texlive.image == TEX_DOCKER_IMAGE


def test_tex_image_matches_the_paper_build_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    from orange_core.papers import engine

    # one value: what `orange component install texlive` pulls is what a paper build looks for (also once
    # the default is pinned by digest, docs/dev/COMPONENTS.md §8)
    monkeypatch.delenv(TEX_DOCKER_IMAGE_ENV, raising=False)
    texlive = get_definitions()["texlive"].docker
    assert (
        texlive is not None
        and docker_reference(texlive) == engine.DEFAULT_DOCKER_IMAGE == engine.docker_image()
    )
    assert engine.DEFAULT_DOCKER_IMAGE.startswith(TEX_DOCKER_IMAGE)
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
    bad = render_lock(spec, "mineru==4.2.2 \\\n    --hash=sha256:" + "0" * 64 + "\nrequests==2.0.0\n")
    problems = lock_problems(spec, bad)
    assert any("mineru==4.2.3 is locked as '4.2.2'" in p for p in problems)
    assert any("requests has no --hash" in p for p in problems)
    assert not [p for p in problems if "header" in p]  # the header itself is right
    with pytest.raises(ValueError):
        split_pin("torch>=2")


def _without_entry(text: str, name: str) -> str:
    out: list[str] = []
    skipping = False
    for line in text.splitlines(keepends=True):
        if line.startswith(f"{name}=="):
            skipping = True
            continue
        if skipping and line[:1].isspace():
            continue
        skipping = False
        out.append(line)
    return "".join(out)


def test_lock_check_catches_hand_edits_and_header_drift() -> None:
    spec = get_definitions()["qwen3-embedding"]
    path = lock_path(spec)
    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert lock_problems(spec, text) == []
    # a transitive entry deleted by hand: uv pip sync would install an environment without it
    assert "\nfilelock==" in text
    edited = _without_entry(text, "filelock")
    assert any("the lock body was edited" in p for p in lock_problems(spec, edited))
    # an arbitrary header
    _header, body = split_lock(text)
    problems = lock_problems(spec, "# some comment\n" + body)
    assert any("does not record body_sha256" in p for p in problems)
    assert any("does not record exclude_newer" in p for p in problems)
    # a definition that changed after the lock was made: another cutoff, Python or pin
    for update, key in (
        ({"exclude_newer": "2026-12-01T00:00:00Z"}, "exclude_newer"),
        ({"python": "3.13"}, "python"),
        ({"requirements": (*spec.requirements[:-1], "modelscope==1.40.4")}, "pins"),
        ({"id": "other"}, "id"),
    ):
        changed = spec.model_copy(update=update)
        assert any(f"records {key}" in p for p in lock_problems(changed, text)), key
    # the header of another component's lock
    reranker = lock_path(get_definitions()["qwen3-reranker"])
    assert reranker is not None
    assert any("records id 'qwen3-reranker'" in p for p in lock_problems(spec, reranker.read_text(encoding="utf-8")))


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
