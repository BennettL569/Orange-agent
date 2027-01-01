"""Export Orange's own file-format JSON Schemas into ``schemas/`` (plan §5.19).

    uv run python scripts/export_schemas.py            # (re)writes schemas/**/*.schema.json + index.json + the SDK TS
    uv run python scripts/export_schemas.py --check    # exit 1 if a file is out of date (or an extra file lingers)

The schemas are generated from the Pydantic models that read and write the files, so they cannot
drift from the code (``packages/orange-core/tests/compute/test_local_registry_schemas.py`` runs
``--check``). The event payload models (``orange_core/events/payloads.py`` and each domain's
``event_payloads.py``) are the Python source of truth; ``schemas/events/`` is exported from them and
``web/sdk/src/events.generated.ts`` is generated from those exported schema files. Do not hand-edit
any generated file.

Folders:

* ``schemas/compute/``   — ``run.json``, ``RunSpec``, one ``results/ledger.jsonl`` entry
* ``schemas/experiments/`` — ``contract.yaml``, the locked experiment plan
* ``schemas/papers/``    — writing-package manifest, ``paper.toml``, AI-use entry, figure provenance,
  review round / response, the reviewers' and reviser's strict JSON
* ``schemas/venues/``    — a venue / tier profile YAML file
* ``schemas/components/``— ``component.json`` of an installed optional component
* ``schemas/updates/``   — ``manifest.json`` of a self backup
* ``schemas/repro/``     — ``manifest.json`` of a reproduction package
* ``schemas/config/``    — ``orange.toml`` (:class:`ProjectConfig`) and ``~/.orange/config.toml``
  (:class:`AppConfig`)
* ``schemas/kb/``        — ``kbpack.toml`` (:class:`KnowledgePack`) and ``.orange/kb.lock.json``
  (:class:`KbLock`)
* ``schemas/events/``    — the event envelope and one complete-event schema per registered event type
* ``schemas/index.json`` — every exported schema file, sorted, with its title, model and version

``$id`` URIs use the placeholder host ``orange.local`` (identifiers, not URLs that resolve), like
``schemas/third_party/``. ``--root DIR`` writes into a temp dir and never touches the repository;
``--ts-out PATH`` overrides the generated TypeScript file (default
``web/sdk/src/events.generated.ts``, or ``<root>/events.generated.ts`` when only ``--root`` is given).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMAS = REPO_ROOT / "schemas"
DEFAULT_TS = REPO_ROOT / "web" / "sdk" / "src" / "events.generated.ts"
DRAFT = "https://json-schema.org/draft/2020-12/schema"
ID_BASE = "https://orange.local/schemas"

#: Folders whose ``*.schema.json`` files are generated (``--check`` reports lingering extras here).
GENERATED_DIRS = (
    "compute",
    "experiments",
    "papers",
    "venues",
    "components",
    "updates",
    "repro",
    "config",
    "kb",
    "events",
)


def _targets() -> list[tuple[str, Any, str, str]]:
    from orange_core.components.model import INSTALL_RECORD_VERSION, InstallRecord
    from orange_core.compute import RUN_RECORD_VERSION, RUN_SPEC_VERSION, RunRecord, RunSpec
    from orange_core.config import SUPPORTED_SCHEMA_VERSION, AppConfig, ProjectConfig
    from orange_core.experiments import LEDGER_VERSION, LedgerEntry
    from orange_core.kb.lock import LOCK_SCHEMA_VERSION, KbLock
    from orange_core.kb.model import PACK_SCHEMA_VERSION, KnowledgePack
    from orange_core.papers import PACK_VERSION, PackManifest, PaperToml
    from orange_core.papers.aiuse import AiUseEntry
    from orange_core.papers.cite_support_schemas import (
        CITE_SUPPORT_VERSION,
        CiteSupportReport,
        SupportDraft,
    )
    from orange_core.papers.figures import FigureProvenance
    from orange_core.papers.model import PAPER_TOML_VERSION
    from orange_core.papers.review_schemas import (
        REVIEW_FILE_VERSION,
        AreaChairDraft,
        CitationReviewDraft,
        MethodsReviewDraft,
        ReviewResponse,
        ReviewRound,
        SectionRevision,
    )
    from orange_core.plans.files import CONTRACT_VERSION, Contract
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
            "experiments/contract.schema.json",
            Contract,
            "Orange experiment plan (experiments/<E>/contract.yaml)",
            f"schema_version {CONTRACT_VERSION}",
        ),
        (
            "papers/writing-pack-manifest.schema.json",
            PackManifest,
            "Orange writing package manifest.json",
            f"version {PACK_VERSION}",
        ),
        (
            "papers/paper-toml.schema.json",
            PaperToml,
            "Orange paper.toml",
            f"schema_version {PAPER_TOML_VERSION}",
        ),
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
            "papers/area-chair-review.schema.json",
            AreaChairDraft,
            "Orange review panel: the area chair's output (strict JSON, prompt area_chair.merge)",
            "prompt version 1",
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
            "papers/cite-support-report.schema.json",
            CiteSupportReport,
            "Orange citation support report (papers/<ID>/cite-support/report.json)",
            f"schema_version {CITE_SUPPORT_VERSION}",
        ),
        (
            "papers/cite-support-verdict.schema.json",
            SupportDraft,
            "Orange citation support verdict (strict JSON, prompt citation_reviewer.support)",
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
        (
            "config/orange-toml.schema.json",
            ProjectConfig,
            "Orange orange.toml (project manifest)",
            f"schema_version {SUPPORTED_SCHEMA_VERSION}",
        ),
        (
            "config/config-toml.schema.json",
            AppConfig,
            "Orange ~/.orange/config.toml (app defaults)",
            f"schema_version {SUPPORTED_SCHEMA_VERSION}",
        ),
        (
            "kb/kbpack.schema.json",
            KnowledgePack,
            "Orange kbpack.toml (knowledge pack manifest)",
            f"schema_version {PACK_SCHEMA_VERSION}",
        ),
        (
            "kb/kb-lock.schema.json",
            KbLock,
            "Orange .orange/kb.lock.json (knowledge pack lock)",
            f"schema_version {LOCK_SCHEMA_VERSION}",
        ),
    ]


def _model_schema_doc(rel: str, model: Any, title: str, version: str) -> dict[str, Any]:
    schema = model.model_json_schema(mode="validation")
    return {
        "$schema": DRAFT,
        "$id": f"{ID_BASE}/{rel}",
        "$comment": f"Generated from {model.__module__}.{model.__qualname__} by scripts/export_schemas.py "
        f"({version}). Do not edit by hand.",
        **schema,
        "title": title,
    }


def _rename_actor(node: Any) -> None:
    """Rename the shared ``Actor`` ``$def`` to ``EventEnvelopeActor`` everywhere (one actor type in the
    generated TS), rewriting every ``#/$defs/Actor`` reference. A different shape under the same name
    still fails the generator's dedup rule."""
    if isinstance(node, dict):
        if node.get("$ref") == "#/$defs/Actor":
            node["$ref"] = "#/$defs/EventEnvelopeActor"
        defs = node.get("$defs")
        if isinstance(defs, dict) and "Actor" in defs:
            defs["EventEnvelopeActor"] = defs.pop("Actor")
        for value in node.values():
            _rename_actor(value)
    elif isinstance(node, list):
        for item in node:
            _rename_actor(item)


def _envelope_doc() -> dict[str, Any]:
    from orange_core.events.envelope import ENVELOPE_VERSION, Event

    schema = Event.model_json_schema(mode="validation")
    _rename_actor(schema)
    # As persisted and streamed, the envelope always carries v and data.
    schema.get("properties", {}).get("v", {}).pop("default", None)
    required = set(schema.get("required", [])) | {"v", "data"}
    order = ["v", "seq", "id", "ts", "type", "actor", "subject", "data", "idem"]
    schema["required"] = [k for k in order if k in required]
    return {
        "$schema": DRAFT,
        "$id": f"{ID_BASE}/events/envelope.schema.json",
        "$comment": "Generated from orange_core.events.envelope.Event by scripts/export_schemas.py. "
        f"v is the event log's format version (ENVELOPE_VERSION={ENVELOPE_VERSION}) — the event log's "
        "schema_version in the sense of plan §5.19. Do not edit by hand.",
        **schema,
        "title": "Orange event envelope",
    }


def _event_docs() -> tuple[dict[str, str], list[dict[str, Any]]]:
    """``{rel: text}`` of the envelope + per-type event schemas, and their index entries."""
    from orange_core.events import load_all_slices
    from orange_core.events.envelope import ENVELOPE_VERSION
    from orange_core.events.payloads import registered_payloads

    load_all_slices()
    out: dict[str, str] = {}
    index: list[dict[str, Any]] = []
    version = f"envelope v{ENVELOPE_VERSION}"

    env = _envelope_doc()
    out["events/envelope.schema.json"] = json.dumps(env, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
    index.append(
        {
            "path": "events/envelope.schema.json",
            "title": env["title"],
            "model": "orange_core.events.envelope.Event",
            "version": version,
        }
    )

    for event_type, model in registered_payloads().items():
        rel = f"events/{event_type}.schema.json"
        payload = model.model_json_schema(mode="validation")
        _rename_actor(payload)  # one shared actor type (EventEnvelopeActor), like the envelope
        defs = payload.pop("$defs", {})
        doc: dict[str, Any] = {
            "$schema": DRAFT,
            "$id": f"{ID_BASE}/{rel}",
            "$comment": f"Generated from {model.__module__}.{model.__qualname__} by scripts/export_schemas.py "
            f"({version}). Do not edit by hand.",
            "title": f"Orange event {event_type}",
            "allOf": [{"$ref": "envelope.schema.json"}],
            "type": "object",
            "properties": {"type": {"const": event_type}, "data": payload},
            "required": ["type", "data"],
        }
        if defs:
            doc["$defs"] = defs
        out[rel] = json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
        index.append(
            {
                "path": rel,
                "title": doc["title"],
                "model": f"{model.__module__}.{model.__qualname__}",
                "version": version,
                "event_type": event_type,
            }
        )
    return out, index


def build() -> dict[str, str]:
    """``{relative path: file text}`` of every schema and the index."""
    out: dict[str, str] = {}
    index: list[dict[str, Any]] = []
    for rel, model, title, version in _targets():
        doc = _model_schema_doc(rel, model, title, version)
        out[rel] = json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
        index.append(
            {
                "path": rel,
                "title": title,
                "model": f"{model.__module__}.{model.__qualname__}",
                "version": version,
            }
        )
    event_files, event_index = _event_docs()
    out.update(event_files)
    index.extend(event_index)
    index.sort(key=lambda e: e["path"])
    out["index.json"] = json.dumps({"schemas": index}, indent=2, ensure_ascii=False, sort_keys=False) + "\n"
    return out


# ============================================================================================
# JSON Schema → TypeScript (reads the exported schema documents, not the models)
# ============================================================================================


def _ref_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def _literal(value: Any) -> str:
    if isinstance(value, str):
        return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _ts_type(schema: dict[str, Any]) -> str:
    """A TypeScript type expression for a schema node (ignores ``format``)."""
    if not isinstance(schema, dict) or not schema:
        return "unknown"
    if "$ref" in schema:
        return _ref_name(schema["$ref"])
    if "const" in schema:
        return _literal(schema["const"])
    if "enum" in schema:
        return " | ".join(_literal(v) for v in schema["enum"]) or "unknown"
    for key in ("anyOf", "oneOf"):
        if key in schema:
            parts = [_ts_type(s) for s in schema[key]]
            return " | ".join(dict.fromkeys(parts)) or "unknown"
    if "allOf" in schema:
        parts = [_ts_type(s) for s in schema["allOf"]]
        return " & ".join(dict.fromkeys(parts)) or "unknown"
    typ = schema.get("type")
    if isinstance(typ, list):
        return " | ".join(dict.fromkeys(_ts_type({**schema, "type": t}) for t in typ))
    if typ == "string":
        return "string"
    if typ in ("integer", "number"):
        return "number"
    if typ == "boolean":
        return "boolean"
    if typ == "null":
        return "null"
    if typ == "array":
        if "prefixItems" in schema:
            items = ", ".join(_ts_type(s) for s in schema["prefixItems"])
            rest = schema.get("items")
            tail = f", ...{_ts_type(rest)}[]" if isinstance(rest, dict) and rest else ""
            return f"[{items}{tail}]"
        items = schema.get("items")
        return f"{_ts_type(items)}[]" if isinstance(items, dict) else "unknown[]"
    if typ == "object" or "properties" in schema or "additionalProperties" in schema:
        return _ts_object_inline(schema)
    return "unknown"


def _ts_object_inline(schema: dict[str, Any]) -> str:
    props = schema.get("properties", {})
    required = set(schema.get("required", []))
    additional = schema.get("additionalProperties")
    if not props:
        if isinstance(additional, dict):
            return f"Record<string, {_ts_type(additional)}>"
        return "Record<string, unknown>"
    lines = []
    for name, sub in props.items():
        opt = "" if name in required else "?"
        lines.append(f"{_js_key(name)}{opt}: {_ts_type(sub)}")
    if additional is True or additional is None:
        lines.append("[key: string]: unknown")
    elif isinstance(additional, dict):
        lines.append(f"[key: string]: {_ts_type(additional)}")
    return "{ " + "; ".join(lines) + " }"


def _js_key(name: str) -> str:
    if name.isidentifier():
        return name
    return "'" + name.replace("'", "\\'") + "'"


def _jsdoc(text: str | None, indent: str) -> str:
    if not text:
        return ""
    clean = " ".join(text.split())
    return f"{indent}/** {clean} */"


def _emit_named(name: str, schema: dict[str, Any], out: list[str]) -> None:
    """Emit a named interface (object) or type alias (union / enum / map)."""
    desc = schema.get("description")
    is_object = schema.get("type") == "object" and "properties" in schema and "anyOf" not in schema
    doc = _jsdoc(desc, "")
    if doc:
        out.append(doc)
    if is_object:
        out.append(f"export interface {name} {{")
        props = schema.get("properties", {})
        required = set(schema.get("required", []))
        for pname, sub in props.items():
            pdoc = _jsdoc(sub.get("description"), "  ")
            if pdoc:
                out.append(pdoc)
            opt = "" if pname in required else "?"
            out.append(f"  {_js_key(pname)}{opt}: {_ts_type(sub)};")
        additional = schema.get("additionalProperties")
        if additional is True or additional is None:
            out.append("  [key: string]: unknown;")
        elif isinstance(additional, dict):
            out.append(f"  [key: string]: {_ts_type(additional)};")
        out.append("}")
    else:
        out.append(f"export type {name} = {_ts_type(schema)};")
    out.append("")


def generate_ts(files: dict[str, str]) -> str:
    """Generate ``events.generated.ts`` from the exported event schema documents."""
    envelope = json.loads(files["events/envelope.schema.json"])
    type_docs: dict[str, dict[str, Any]] = {}
    for rel, text in files.items():
        if rel.startswith("events/") and rel != "events/envelope.schema.json":
            doc = json.loads(text)
            type_docs[doc["properties"]["type"]["const"]] = doc

    defs: dict[str, dict[str, Any]] = {}

    def collect(schema: dict[str, Any]) -> None:
        for name, sub in schema.get("$defs", {}).items():
            if name in defs:
                if defs[name] != sub:
                    raise ValueError(
                        f"conflicting shapes for shared type {name!r}; cannot generate TypeScript"
                    )
            else:
                defs[name] = sub

    collect(envelope)
    for doc in type_docs.values():
        collect(doc)

    out: list[str] = [
        "// Generated by scripts/export_schemas.py from schemas/events/*.schema.json. Do not edit.",
        "",
    ]

    # Shared nested types ($defs), sorted by name.
    for name in sorted(defs):
        _emit_named(name, defs[name], out)

    # The envelope.
    env_schema = {
        k: v for k, v in envelope.items() if k not in ("$defs", "$schema", "$id", "$comment", "title")
    }
    _emit_named("EventEnvelope", env_schema, out)

    # One payload type per event type, named after the model title.
    payload_names: dict[str, str] = {}
    for event_type in sorted(type_docs):
        data = type_docs[event_type]["properties"]["data"]
        name = data.get("title") or event_type
        payload_names[event_type] = name
        _emit_named(name, data, out)

    # The type map and helpers.
    out.append("/** Map of event type to its payload (`data`) type. */")
    out.append("export interface EventDataByType {")
    for event_type in sorted(payload_names):
        out.append(f"  '{event_type}': {payload_names[event_type]};")
    out.append("}")
    out.append("")
    out.append("export type EventType = keyof EventDataByType;")
    out.append("")
    out.append("export const EVENT_TYPES = [")
    for event_type in sorted(payload_names):
        out.append(f"  '{event_type}',")
    out.append("] as const;")
    out.append("")
    out.append("/** A persisted / streamed event with its typed payload. */")
    out.append(
        "export type TypedOrangeEvent<T extends EventType = EventType> = EventEnvelope & { type: T; "
        "data: EventDataByType[T] };"
    )
    out.append("")
    return "\n".join(out)


# ============================================================================================
# CLI
# ============================================================================================


def _extra_schema_files(root: Path, produced: dict[str, str]) -> list[str]:
    extras: list[str] = []
    for folder in GENERATED_DIRS:
        directory = root / folder
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.schema.json")):
            rel = path.relative_to(root).as_posix()
            if rel not in produced:
                extras.append(rel)
    return extras


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only check that the files are up to date")
    parser.add_argument("--root", type=Path, default=None, help=f"schemas directory (default {SCHEMAS})")
    parser.add_argument("--ts-out", type=Path, default=None, help="generated TypeScript file path")
    args = parser.parse_args(argv)

    root = args.root if args.root is not None else SCHEMAS
    if args.ts_out is not None:
        ts_path = args.ts_out
    elif args.root is not None:
        ts_path = root / "events.generated.ts"
    else:
        ts_path = DEFAULT_TS

    files = build()
    ts_text = generate_ts(files)
    stale: list[str] = []

    for rel, text in files.items():
        path = root / rel
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == text:
            continue
        if args.check:
            stale.append(rel)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path}")

    current_ts = ts_path.read_text(encoding="utf-8") if ts_path.exists() else None
    if current_ts != ts_text:
        if args.check:
            stale.append(str(ts_path))
        else:
            ts_path.parent.mkdir(parents=True, exist_ok=True)
            ts_path.write_text(ts_text, encoding="utf-8")
            print(f"wrote {ts_path}")

    extras = _extra_schema_files(root, files)
    if extras:
        if args.check:
            stale.extend(extras)
        else:
            for rel in extras:
                (root / rel).unlink()
                print(f"removed stale {root / rel}")

    if stale:
        print(f"out of date: {', '.join(stale)}; run scripts/export_schemas.py", file=sys.stderr)
        return 1
    if args.check:
        print("schemas and generated TypeScript are up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
