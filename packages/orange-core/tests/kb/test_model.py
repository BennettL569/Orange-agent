from __future__ import annotations

from pathlib import Path

import pytest
from orange_core.kb.errors import KbPackInvalid
from orange_core.kb.model import (
    BilingualText,
    Chunk,
    KbLayer,
    KbScope,
    KnowledgePack,
    MediaType,
    load_manifest,
)

GOOD = """
schema_version = 1
id = "fem-basics"
name = "Finite element basics"
version = "1.2.0"
license = "CC-BY-4.0"
source = "https://example.org/fem"
embedding_model = "local:qwen3-embedding-0.6b"
future_key = "kept"

[description]
en = "Lecture notes on FEM."
zh = "有限元方法讲义。"
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "pack" / "kbpack.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_load_manifest_from_file_and_dir(tmp_path: Path) -> None:
    path = _write(tmp_path, GOOD)
    for target in (path, path.parent):
        m = load_manifest(target)
        assert m.id == "fem-basics"
        assert m.version == "1.2.0"
        assert m.description.get("en") == "Lecture notes on FEM."
        assert m.description.get("zh-CN") == "有限元方法讲义。"
        assert m.embedding_model == "local:qwen3-embedding-0.6b"
        assert m.model_extra == {"future_key": "kept"}  # forward compatible


def test_description_string_is_english(tmp_path: Path) -> None:
    m = load_manifest(_write(tmp_path, 'id = "x"\nname = "X"\nversion = "1"\ndescription = "Only English"\n'))
    assert m.description == BilingualText(en="Only English")
    assert m.schema_version == 1
    assert m.license == "" and m.embedding_model is None


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ('id = "Bad_Id"\nname = "X"\nversion = "1"\n', "id"),
        ('id = "-x"\nname = "X"\nversion = "1"\n', "id"),
        ('id = "x"\nversion = "1"\n', "name"),
        ('id = "x"\nname = "  "\nversion = "1"\n', "name"),
        ('id = "x"\nname = "X"\nversion = ""\n', "version"),
        ('id = "x"\nname = "X"\nversion = "1"\nschema_version = "one"\n', "schema_version"),
    ],
)
def test_invalid_manifests(tmp_path: Path, text: str, fragment: str) -> None:
    with pytest.raises(KbPackInvalid) as info:
        load_manifest(_write(tmp_path, text))
    assert info.value.code == "kb.pack_invalid"
    assert any(fragment in e["loc"] for e in info.value.details["errors"])


def test_unparseable_missing_and_newer_manifest(tmp_path: Path) -> None:
    with pytest.raises(KbPackInvalid):
        load_manifest(_write(tmp_path, "id = [unclosed"))
    with pytest.raises(KbPackInvalid):
        load_manifest(tmp_path / "nowhere")
    with pytest.raises(KbPackInvalid) as info:
        load_manifest(_write(tmp_path, 'schema_version = 99\nid = "x"\nname = "X"\nversion = "1"\n'))
    assert info.value.details["schema_version"] == 99
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "kbpack.toml").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(KbPackInvalid):
        load_manifest(tmp_path / "bin")


def test_pack_id_pattern_bounds() -> None:
    KnowledgePack(id="a" * 64, name="n", version="1")
    with pytest.raises(ValueError):
        KnowledgePack(id="a" * 65, name="n", version="1")
    KnowledgePack(id="a.b_c-1", name="n", version="1")


def test_bilingual_fallbacks() -> None:
    assert BilingualText(en="E").get("zh-CN") == "E"
    assert BilingualText(zh="中").get("en") == "中"
    assert BilingualText(zh="中").get(None) == "中"
    assert BilingualText().get("en") == ""


def test_enums_are_stable() -> None:
    assert [m.value for m in KbLayer] == ["builtin", "user", "project", "session", "references"]
    assert KbScope("user").layer is KbLayer.USER
    assert KbScope.PROJECT.layer is KbLayer.PROJECT
    assert {m.value for m in MediaType} == {"md", "txt", "pdf"}


def test_chunk_search_text_includes_headings() -> None:
    c = Chunk(chunk_id="project:a.md#0000", doc_id="project:a.md", ordinal=0, text="body")
    assert c.search_text == "body"
    c2 = c.model_copy(update={"heading_path": ["Intro", "Setup"]})
    assert c2.search_text == "Intro > Setup\nbody"


@pytest.mark.parametrize("bad", ["fem\n", "fem\r\n", "\nfem", "fem\x00"])
def test_pack_id_rejects_trailing_newline(tmp_path: Path, bad: str) -> None:
    """Regression: PACK_ID_RE used ``$`` with re.match, which accepts a trailing newline."""
    import json as _json

    (tmp_path / "kbpack.toml").write_text(
        f'id = {_json.dumps(bad)}\nname = "x"\nversion = "1"\n', encoding="utf-8"
    )
    with pytest.raises(KbPackInvalid):
        load_manifest(tmp_path)


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_every_layer_and_problem_has_a_label_in_both_locales(locale: str) -> None:
    """Review finding: the session layer had no ``kb.layer.session`` label (the raw key was shown)."""
    import json

    from orange_core.kb.model import KbProblemCode
    from orange_core.resources import content_root

    catalogs = content_root() / "locales" / locale
    kb = json.loads((catalogs / "kb.json").read_text(encoding="utf-8"))
    cli = json.loads((catalogs / "cli.json").read_text(encoding="utf-8"))
    for layer in KbLayer:
        assert kb.get(f"kb.layer.{layer.value}"), layer
        assert cli.get(f"cli.layer.{layer.value}"), layer
    for code in KbProblemCode:
        assert kb.get(f"kb.problem.{code.value}"), code
