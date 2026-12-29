# Orange venue profile format

JSON Schema (draft 2020-12) of the venue and tier profiles Orange reads (plan §5.4 item 1, §5.19,
§5.21). It is **generated** from the Pydantic model by `uv run python scripts/export_schemas.py`; do not
edit it by hand. `uv run python scripts/export_schemas.py --check` (run by
`packages/orange-core/tests/compute/test_local_registry_schemas.py::test_exported_schemas_are_up_to_date`)
fails when it is stale.

| File | Describes | Model |
|---|---|---|
| `profile.schema.json` | one venue / tier profile: a YAML file under `content/kb-venues/` (built in), `~/.orange/venues/` (yours) or `<workspace>/.orange/venues/` (the project's). A YAML file may also hold a list of profiles; each item follows this schema. | `orange_core.venues.schema.VenueProfile` |

Every profile carries `schema_version` (currently `2`; built-in files use `1`; a file written for a newer version is refused
with "upgrade Orange" instead of being half-read). Localised texts (`name`, `scope.summary`,
`disclaimer`, review criterion names) are either a plain string (English) or `{en, zh}`. The `$id` URI
uses the placeholder host `orange.local`: an identifier, not a URL that resolves.

Rules the schema cannot express are checked by the model (tier labels per evaluation system, tier
profiles need a disclaimer, non-CS and Chinese-language profiles are `default_confidence: low`, …) and
documented in `docs/dev/VENUES.md`. The built-in profiles are also integrity-checked against
`content/kb-venues/SHA256SUMS.json` (`uv run python -m orange_core.venues.manifest`).
