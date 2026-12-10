"""Export Orange's own file-format JSON Schemas into ``schemas/`` (plan §5.19).

    uv run python scripts/export_schemas.py            # (re)writes schemas/{compute,papers,venues,components,updates,repro}/*.schema.json
    uv run python scripts/export_schemas.py --check    # exit 1 if a file is out of date

The schemas are generated from the Pydantic models that read and write the files, so they cannot
drift from the code (``packages/orange-core/tests/compute/test_schemas.py`` runs ``--check``):

* ``schemas/compute/run.schema.json``           — ``run.json`` (:class:`orange_core.compute.RunRecord`)
* ``schemas/compute/run-spec.schema.json``      — :class:`orange_core.compute.RunSpec`
* ``schemas/compute/ledger-entry.schema.json``  — one line of ``results/ledger.jsonl``
* ``schemas/papers/writing-pack-manifest.schema.json`` — ``manifest.json`` of a writing package
  (:class:`orange_core.papers.PackManifest`)
* ``schemas/papers/paper-toml.schema.json``      — ``paper.toml`` of a paper project
  (:class:`orange_core.papers.PaperToml`, ``docs/dev/WRITING.md``)
* ``schemas/papers/ai-use-entry.schema.json``    — one line of ``papers/<ID>/ai-use.jsonl``
* ``schemas/papers/figure-provenance.schema.json`` — ``<figure>.provenance.json``
* ``schemas/papers/review-round.schema.json``     — ``papers/<ID>/reviews/round-<N>/review.json`` of the
  pre-submission self-check (:class:`orange_core.papers.review_schemas.ReviewRound`)
* ``schemas/papers/review-response.schema.json`` — ``response.json`` of a revised round (every item mapped
  to its change; :class:`orange_core.papers.review_schemas.ReviewResponse`)
* ``schemas/papers/methods-review.schema.json``, ``citation-review.schema.json``, ``section-revision.schema.json``
  — the strict JSON the reviewers and the reviser return (``MethodsReviewDraft``, ``CitationReviewDraft``,
  ``SectionRevision``)
* ``schemas/venues/profile.schema.json``          — a venue / tier profile YAML file
  (``content/kb-venues/**``, ``~/.orange/venues/*.yaml``, ``<ws>/.orange/venues/*.yaml``;
  :class:`orange_core.venues.schema.VenueProfile`, ``docs/dev/VENUES.md``)
* ``schemas/components/component-record.schema.json`` — ``component.json`` of an installed optional
  component (:class:`orange_core.components.InstallRecord`, ``docs/dev/COMPONENTS.md``)
* ``schemas/updates/backup-manifest.schema.json`` — ``manifest.json`` of a backup made by ``orange self
  backup`` / before ``orange self update`` (:class:`orange_core.updates.BackupManifest`, packaging/README.md)
* ``schemas/repro/manifest.schema.json`` — ``manifest.json`` of a reproduction package
  (:class:`orange_core.repro.ReproManifest`, ``docs/dev/COMPUTE.md`` §12)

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
    from orange_core.components.model import INSTALL_RECORD_VERSION, InstallRecord
    from orange_core.compute import RUN_RECORD_VERSION, RUN_SPEC_VERSION, RunRecord, RunSpec
    from orange_core.experiments import LEDGER_VERSION, LedgerEntry
    from orange_core.papers import PACK_VERSION, PackManifest, PaperToml
    from orange_core.papers.aiuse import AiUseEntry
    from orange_core.papers.figures import FigureProvenance
    from orange_core.papers.model import PAPER_TOML_VERSION
    from orange_core.papers.review_schemas import (
        REVIEW_FILE_VERSION,
        CitationReviewDraft,
        MethodsReviewDraft,
        ReviewResponse,
        ReviewRound,
        SectionRevision,
    )
    from orange_core.repro import REPRO_VERSION, ReproManifest
    from orange_core.updates.backup import BACKUP_FORMAT, BackupManifest
    from orange_core.venues.schema import VENUE_PROFILE_SCHEMA_VERSION, VenueProfile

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
        ("papers/paper-toml.schema.json", PaperToml, "Orange paper.toml", f"schema_version {PAPER_TOML_VERSION}"),
        (
            "papers/ai-use-entry.schema.json",
            AiUseEntry,
            "Orange papers/<ID>/ai-use.jsonl entry (one JSON object per line)",
            "schema_version 1",
        ),
        (
            "papers/figure-provenance.schema.json",
            FigureProvenance,
            "Orange figure provenance (<figure>.provenance.json)",
            "schema_version 1",
        ),
        (
            "papers/review-round.schema.json",
            ReviewRound,
            "Orange review round (papers/<ID>/reviews/round-<N>/review.json, a pre-submission self-check)",
            f"schema_version {REVIEW_FILE_VERSION}",
        ),
        (
            "papers/review-response.schema.json",
            ReviewResponse,
            "Orange response to a review round (papers/<ID>/reviews/round-<N>/response.json, a pre-submission "
            "self-check)",
            f"schema_version {REVIEW_FILE_VERSION}",
        ),
        (
            "papers/methods-review.schema.json",
            MethodsReviewDraft,
            "Orange methods / statistics reviewer output (strict JSON, prompt methods_reviewer.review)",
            "prompt version 1",
        ),
        (
            "papers/citation-review.schema.json",
            CitationReviewDraft,
            "Orange citation reviewer output (strict JSON, prompt citation_reviewer.review)",
            "prompt version 1",
        ),
        (
            "papers/section-revision.schema.json",
            SectionRevision,
            "Orange section revision after a review round (strict JSON, prompt section_writer.revise)",
            "prompt version 1",
        ),
        (
            "venues/profile.schema.json",
            VenueProfile,
            "Orange venue / tier profile (content/kb-venues/**/*.yaml, ~/.orange/venues/*.yaml, "
            "<ws>/.orange/venues/*.yaml; YAML: one profile or a list of profiles)",
            f"schema_version {VENUE_PROFILE_SCHEMA_VERSION}",
        ),
        (
            "components/component-record.schema.json",
            InstallRecord,
            "Orange optional component install record (component.json)",
            f"schema_version {INSTALL_RECORD_VERSION}",
        ),
        (
            "updates/backup-manifest.schema.json",
            BackupManifest,
            "Orange backup manifest (<ORANGE_HOME>/backups/<name>/manifest.json)",
            f"format {BACKUP_FORMAT}",
        ),
        (
            "repro/manifest.schema.json",
            ReproManifest,
            "Orange reproduction package manifest.json",
            f"version {REPRO_VERSION}",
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
