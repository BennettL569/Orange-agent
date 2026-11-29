# Orange compute file formats

JSON Schemas (draft 2020-12) of the files Orange writes for experiments and runs (plan §5.10, §5.19).
They are **generated** from the Pydantic models by `uv run python scripts/export_schemas.py`; do not
edit them by hand. `uv run python scripts/export_schemas.py --check` (run by
`packages/orange-core/tests/compute/test_local_registry_schemas.py::test_exported_schemas_are_up_to_date`)
fails when they are stale.

| File | Describes | Model |
|---|---|---|
| `run.schema.json` | `experiments/E<NNNN>-<slug>/runs/R<NNNN>/run.json`, the authoritative run record with provenance | `orange_core.compute.RunRecord` |
| `run-spec.schema.json` | `RunSpec`, the backend-neutral description of a run | `orange_core.compute.RunSpec` |
| `ledger-entry.schema.json` | one line of `results/ledger.jsonl` (append-only evidence ledger) | `orange_core.experiments.LedgerEntry` |

Every file carries `schema_version`; it is bumped for incompatible changes. The `$id` URIs use the
placeholder host `orange.local`: they are identifiers, not URLs that resolve. Details and the
provenance rules: `docs/dev/COMPUTE.md`.
