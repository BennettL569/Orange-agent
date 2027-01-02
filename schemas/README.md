# Orange file-format JSON Schemas

JSON Schemas (draft 2020-12) of the files Orange reads and writes (plan §5.19). Every file is
**generated** from the Pydantic model that reads or writes it by:

```sh
uv run python scripts/export_schemas.py            # (re)write every schema, index.json and the SDK TS
uv run python scripts/export_schemas.py --check    # exit 1 when a file is stale or an extra file lingers
```

Do not edit the generated files by hand. `--check` is run by the test suite
(`packages/orange-core/tests/compute/test_local_registry_schemas.py::test_exported_schemas_are_up_to_date`,
relied on by `docs/dev/CI.md`) and also covers `web/sdk/src/events.generated.ts`. A `*.schema.json`
under a generated folder that the build no longer produces (e.g. after an event type was removed) makes
`--check` fail and is deleted by a normal run. `schemas/third_party/` and the hand-written `README.md`
files are never touched.

| Folder | Describes |
|---|---|
| `compute/` | `run.json`, `RunSpec`, one `results/ledger.jsonl` entry |
| `experiments/` | `contract.yaml`, a locked version of an experiment plan |
| `papers/` | writing-package manifest, `paper.toml`, AI-use entry, figure provenance, review round / response, the reviewers' and reviser's strict JSON |
| `venues/` | a venue / tier profile YAML file |
| `components/` | `component.json` of an installed optional component |
| `updates/` | `manifest.json` of a self backup |
| `repro/` | `manifest.json` of a reproduction package |
| `config/` | `orange.toml` and `~/.orange/config.toml` |
| `kb/` | `kbpack.toml` and `.orange/kb.lock.json` |
| `events/` | the event envelope and one complete-event schema per registered event type |
| `index.json` | every exported schema file, sorted, with its path, title, model and version (and the event type for event schemas) |

Each folder's `README.md` lists its files and the model behind each. The `$id` URIs use the placeholder
host `orange.local`: an identifier, not a URL that resolves (like `schemas/third_party/`). Relative
`$ref`s (e.g. an event schema's `envelope.schema.json`) resolve against that `$id`.

Every versioned file carries a `schema_version` (or the event envelope's `v`); a file written for a
newer version than this Orange supports opens read-only or is refused with "upgrade Orange" rather than
being half-read. See `migrations/README.md` for the format versions and the migration rules.
