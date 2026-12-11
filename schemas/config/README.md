# Orange configuration schemas

JSON Schemas (draft 2020-12) of Orange's two TOML configuration files (plan §5.19). They are
**generated** from the Pydantic models by `uv run python scripts/export_schemas.py`; do not edit them by
hand. `uv run python scripts/export_schemas.py --check` fails when they are stale.

| File | Describes | Model |
|---|---|---|
| `orange-toml.schema.json` | `<workspace>/orange.toml` — the project manifest. | `orange_core.config.ProjectConfig` |
| `config-toml.schema.json` | `~/.orange/config.toml` — app defaults (providers, model routing, locale). | `orange_core.config.AppConfig` |

Both carry `schema_version` (currently `SUPPORTED_SCHEMA_VERSION = 1`). A workspace whose `orange.toml`
has a newer `schema_version` opens read-only; an older one is migrated by `orange migrate`
(`migrations/README.md`). The output is deterministic: no `default_factory` value (the random
`workspace_id` UUID, the `created_at` timestamp) leaks into a `default`.

Editors with TOML schema support can validate `orange.toml` against `orange-toml.schema.json` in the
Orange repository. The `$id` URI uses the placeholder host `orange.local` (an identifier, not a URL that
resolves). Rules the schema cannot express are checked by the model and documented in the `config.py`
docstring and `docs/dev/WORKSPACE.md`.
