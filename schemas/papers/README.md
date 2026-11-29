# Orange writing package format

`writing-pack-manifest.schema.json` (draft 2020-12) describes `manifest.json` of a writing package
(format `orange-writing-pack`, `version` 1), the bundle `orange paper pack` exports for the writing
stage (plan M1a node 2). It is **generated** from `orange_core.papers.PackManifest` by
`uv run python scripts/export_schemas.py`; do not edit it by hand (`--check` fails when it is stale).

Adding an optional field keeps `version`; removing or renaming a field or a file of the package, or
changing what one means, raises it. The package layout and its rules: `docs/dev/WRITING-PACK.md`.
