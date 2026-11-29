"""Export Orange's own file-format JSON Schemas into ``schemas/`` (plan §5.19).

    uv run python scripts/export_schemas.py            # (re)writes schemas/{compute,papers}/*.schema.json
    uv run python scripts/export_schemas.py --check    # exit 1 if a file is out of date

The schemas are generated from the Pydantic models that read and write the files, so they cannot
drift from the code (``packages/orange-core/tests/compute/test_schemas.py`` runs ``--check``):

* ``schemas/compute/run.schema.json``           — ``run.json`` (:class:`orange_core.compute.RunRecord`)
* ``schemas/compute/run-spec.schema.json``      — :class:`orange_core.compute.RunSpec`
* ``schemas/compute/ledger-entry.schema.json``  — one line of ``results/ledger.jsonl``
* ``schemas/papers/writing-pack-manifest.schema.json`` — ``manifest.json`` of a writing package
  (:class:`orange_core.papers.PackManifest`)

``$id`` URIs use the placeholder host ``orange.local`` (identifiers, not URLs that resolve), like
``schemas/third_party/``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMAS = REPO_ROOT / "schemas"


def _targets() -> list[tuple[str, Any, str, str]]:
    from orange_core.compute import RUN_RECORD_VERSION, RUN_SPEC_VERSION, RunRecord, RunSpec
    from orange_core.experiments import LEDGER_VERSION, LedgerEntry
    from orange_core.papers import PACK_VERSION, PackManifest

    return [
        ("compute/run.schema.json", RunRecord, "Orange run.json", f"schema_version {RUN_RECORD_VERSION}"),
        ("compute/run-spec.schema.json", RunSpec, "Orange RunSpec", f"schema_version {RUN_SPEC_VERSION}"),
        (
            "compute/ledger-entry.schema.json",
            LedgerEntry,
            "Orange results/ledger.jsonl entry (one JSON object per line)",
            f"schema_version {LEDGER_VERSION}",
        ),
        (
            "papers/writing-pack-manifest.schema.json",
            PackManifest,
            "Orange writing package manifest.json",
            f"version {PACK_VERSION}",
        ),
    ]


def build() -> dict[str, str]:
    """``{relative path: file text}`` of every schema."""
    out: dict[str, str] = {}
    for rel, model, title, version in _targets():
        schema = model.model_json_schema(mode="validation")
        doc = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": f"https://orange.local/schemas/{rel}",
            "$comment": f"Generated from {model.__module__}.{model.__qualname__} by scripts/export_schemas.py "
            f"({version}). Do not edit by hand.",
            **schema,
            "title": title,
        }
        out[rel] = json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only check that the files are up to date")
    parser.add_argument("--root", type=Path, default=SCHEMAS, help=f"schemas directory (default {SCHEMAS})")
    args = parser.parse_args(argv)
    stale = []
    for rel, text in build().items():
        path = args.root / rel
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == text:
            continue
        if args.check:
            stale.append(rel)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path}")
    if stale:
        print(f"out of date: {', '.join(stale)}; run scripts/export_schemas.py", file=sys.stderr)
        return 1
    if args.check:
        print("schemas are up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
