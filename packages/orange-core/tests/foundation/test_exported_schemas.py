"""Exported JSON Schemas (work package p15a-schemas gap B): validity, determinism, the index,
real examples, stale-extra detection and ``--root`` isolation.
"""

from __future__ import annotations

import importlib.util
import json
import tomllib
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from jsonschema import Draft202012Validator

REPO = Path(__file__).resolve().parents[4]
SCHEMAS = REPO / "schemas"


def _module() -> Any:
    spec = importlib.util.spec_from_file_location("export_schemas", REPO / "scripts" / "export_schemas.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_schema_file_is_a_valid_draft202012_schema() -> None:
    for path in sorted(SCHEMAS.rglob("*.schema.json")):
        if "third_party" in path.parts:
            continue
        schema = json.loads(path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)


def test_build_is_deterministic() -> None:
    module = _module()
    assert module.build() == module.build()


def test_config_schema_has_no_nondeterministic_defaults() -> None:
    module = _module()
    files = module.build()
    for rel in ("config/orange-toml.schema.json", "config/config-toml.schema.json"):
        doc = json.loads(files[rel])
        defs = doc.get("$defs", {})
        project = defs.get("ProjectSection", {})
        for field in ("workspace_id", "created_at"):
            prop = project.get("properties", {}).get(field, {})
            assert "default" not in prop, f"{rel}: {field} leaked a default_factory value"
    assert files["config/orange-toml.schema.json"] == module.build()["config/orange-toml.schema.json"]


def test_index_lists_the_required_file_kinds() -> None:
    index = json.loads((SCHEMAS / "index.json").read_text(encoding="utf-8"))
    paths = {entry["path"] for entry in index["schemas"]}
    required = {
        "config/orange-toml.schema.json",
        "events/envelope.schema.json",
        "compute/run.schema.json",
        "compute/ledger-entry.schema.json",
        "venues/profile.schema.json",
        "kb/kbpack.schema.json",
        "kb/kb-lock.schema.json",
    }
    assert required <= paths
    assert [e["path"] for e in index["schemas"]] == sorted(paths)
    for entry in index["schemas"]:
        assert {"path", "title", "model", "version"} <= set(entry)
        if entry["path"].startswith("events/") and entry["path"] != "events/envelope.schema.json":
            assert entry.get("event_type")


def test_pack_id_pattern_is_exposed() -> None:
    doc = json.loads((SCHEMAS / "kb" / "kbpack.schema.json").read_text(encoding="utf-8"))
    assert doc["properties"]["id"]["pattern"] == r"^[a-z0-9][a-z0-9._-]{0,63}$"


def test_orange_toml_example_validates(tmp_path: Path) -> None:
    from orange_core.workspace import init_workspace

    ws = init_workspace(tmp_path / "ws", name="Example", git=False)
    try:
        # the JSON form of the written config (TOML native datetimes become ISO strings)
        raw = ws.config.model_dump(mode="json")
        on_disk = tomllib.loads((ws.root / "orange.toml").read_text(encoding="utf-8"))
        assert on_disk["project"]["workspace_id"] == raw["project"]["workspace_id"]
    finally:
        ws.close()
    schema = json.loads((SCHEMAS / "config" / "orange-toml.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(raw, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**raw, "schema_version": "not-an-int"}, schema)


def test_kbpack_and_lock_examples_validate(tmp_path: Path) -> None:
    from orange_core.kb.lock import KbLock, LockedIndex, render_kb_lock
    from orange_core.kb.model import load_manifest

    pack = tmp_path / "kbpack.toml"
    pack.write_text(
        'schema_version = 1\nid = "fem-basics"\nname = "FEM"\nversion = "1.0.0"\n', encoding="utf-8"
    )
    manifest = load_manifest(pack)
    pack_schema = json.loads((SCHEMAS / "kb" / "kbpack.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(manifest.model_dump(mode="json"), pack_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**manifest.model_dump(mode="json"), "id": "Bad ID!"}, pack_schema)

    lock = KbLock(index=LockedIndex(chunker="md-heading-v2:800:100"))
    lock_schema = json.loads((SCHEMAS / "kb" / "kb-lock.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(json.loads(render_kb_lock(lock)), lock_schema)


def test_check_reports_and_run_removes_stale_extra_files(tmp_path: Path) -> None:
    module = _module()
    assert module.main(["--root", str(tmp_path)]) == 0
    stray = tmp_path / "events" / "point.removed.schema.json"
    stray.write_text("{}\n", encoding="utf-8")
    assert module.main(["--root", str(tmp_path), "--check"]) == 1
    assert stray.exists()
    assert module.main(["--root", str(tmp_path)]) == 0
    assert not stray.exists()
    assert module.main(["--root", str(tmp_path), "--check"]) == 0


def test_root_never_touches_the_repository(tmp_path: Path) -> None:
    module = _module()
    repo_ts = REPO / "web" / "sdk" / "src" / "events.generated.ts"
    before = repo_ts.read_bytes()
    repo_index = (SCHEMAS / "index.json").read_bytes()
    assert module.main(["--root", str(tmp_path)]) == 0
    assert (tmp_path / "events.generated.ts").is_file()
    assert (tmp_path / "index.json").is_file()
    assert repo_ts.read_bytes() == before
    assert (SCHEMAS / "index.json").read_bytes() == repo_index


def test_check_covers_the_generated_typescript(tmp_path: Path) -> None:
    module = _module()
    ts = tmp_path / "events.generated.ts"
    assert module.main(["--root", str(tmp_path), "--ts-out", str(ts)]) == 0
    ts.write_text("// stale\n", encoding="utf-8")
    assert module.main(["--root", str(tmp_path), "--ts-out", str(ts), "--check"]) == 1
