# Orange knowledge-base schemas

JSON Schemas (draft 2020-12) of the knowledge-base pack manifest and lock file (plan §5.8, §5.19;
`docs/dev/KNOWLEDGE.md`). They are **generated** from the Pydantic models by
`uv run python scripts/export_schemas.py`; do not edit them by hand.
`uv run python scripts/export_schemas.py --check` fails when they are stale.

| File | Describes | Model |
|---|---|---|
| `kbpack.schema.json` | `kbpack.toml` — the manifest of a knowledge pack (a folder of markdown / text / PDF sources). | `orange_core.kb.model.KnowledgePack` |
| `kb-lock.schema.json` | `<workspace>/.orange/kb.lock.json` — pins the installed packs, skills and the embedding model for reproducibility. | `orange_core.kb.lock.KbLock` |

`kbpack.toml` carries `schema_version` (`PACK_SCHEMA_VERSION = 1`); a newer one is refused by
`load_manifest` with "upgrade Orange". The pack `id` rule is exposed in the schema as the pattern
`^[a-z0-9][a-z0-9._-]{0,63}$` (1–64 lower-case letters, digits, `.`, `_`, `-`, starting with a letter or
digit); it is the folder name of the pack.

`kb.lock.json` carries `schema_version` (`LOCK_SCHEMA_VERSION = 1`). `write_kb_lock` never overwrites
(downgrades) an existing lock whose `schema_version` is newer than this Orange supports: it keeps the
file, logs a warning and returns `False`. The lock is deterministic (sorted keys, no timestamps) and
lives in git. The `$id` URIs use the placeholder host `orange.local` (identifiers, not URLs that
resolve).
