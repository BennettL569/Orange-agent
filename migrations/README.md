# Workspace format migrations

This folder is the top-level `migrations/` of plan §5.15. It holds **documentation only**: the migration
steps themselves ship inside the orange-core package (see below), so they are versioned and installed
with the code that runs them.

## The workspace format version

The workspace format is versioned by `schema_version` in `orange.toml`
(`orange_core.config.SUPPORTED_SCHEMA_VERSION`, currently **1**). One version number covers every file
of the workspace: a step from version N to N+1 may rewrite any of them. A workspace with an older
`schema_version` is not opened (`workspace.needs_migration`, 409); `orange migrate` brings it forward.
A newer one opens **read-only**.

## Per-file format versions

Each versioned file kind carries its own version constant and has a JSON Schema under `schemas/`
(plan §5.19; `schemas/README.md`). Every one of them is at version **1** today.

| File kind | Version constant | Schema |
|---|---|---|
| `orange.toml` (workspace) | `orange_core.config.SUPPORTED_SCHEMA_VERSION` | `schemas/config/orange-toml.schema.json` |
| `~/.orange/config.toml` (app) | `orange_core.config.SUPPORTED_SCHEMA_VERSION` | `schemas/config/config-toml.schema.json` |
| event envelope `v` (the event log's `schema_version`) | `orange_core.events.envelope.ENVELOPE_VERSION` | `schemas/events/envelope.schema.json` |
| `run.json` | `orange_core.compute.RUN_RECORD_VERSION` | `schemas/compute/run.schema.json` |
| run spec | `orange_core.compute.RUN_SPEC_VERSION` | `schemas/compute/run-spec.schema.json` |
| `results/ledger.jsonl` entry | `orange_core.experiments.LEDGER_VERSION` | `schemas/compute/ledger-entry.schema.json` |
| `paper.toml` | `orange_core.papers.model.PAPER_TOML_VERSION` | `schemas/papers/paper-toml.schema.json` |
| writing-package `manifest.json` | `orange_core.papers.PACK_VERSION` | `schemas/papers/writing-pack-manifest.schema.json` |
| `ai-use.jsonl` entry | (1) | `schemas/papers/ai-use-entry.schema.json` |
| figure provenance | (1) | `schemas/papers/figure-provenance.schema.json` |
| review round / response | `orange_core.papers.review_schemas.REVIEW_FILE_VERSION` | `schemas/papers/review-round.schema.json`, `review-response.schema.json` |
| venue / tier profile | `orange_core.venues.schema.VENUE_PROFILE_SCHEMA_VERSION` | `schemas/venues/profile.schema.json` |
| `kbpack.toml` | `orange_core.kb.model.PACK_SCHEMA_VERSION` | `schemas/kb/kbpack.schema.json` |
| `.orange/kb.lock.json` | `orange_core.kb.lock.LOCK_SCHEMA_VERSION` | `schemas/kb/kb-lock.schema.json` |
| `component.json` | `orange_core.components.model.INSTALL_RECORD_VERSION` | `schemas/components/component-record.schema.json` |
| backup `manifest.json` | `orange_core.updates.backup.BACKUP_FORMAT` | `schemas/updates/backup-manifest.schema.json` |
| reproduction `manifest.json` | `orange_core.repro.REPRO_VERSION` | `schemas/repro/manifest.schema.json` |

## Where the steps live

Steps are modules `packages/orange-core/src/orange_core/migrations/vNNNN.py`, each exposing
`apply(root: Path) -> None`, listed in `orange_core.migrations.MIGRATIONS` (oldest first) and shipped
inside the orange-core wheel. That is why this top-level folder only holds documentation. The framework
(`orange_core/migrations/__init__.py`) drives them; `orange migrate`
(`orange_cli/commands/maintenance.py`) is the user entry point.

## Rules the framework enforces

* **Forward only.** Steps go from N to N+1; there is no downgrade.
* **Backup first.** A real run backs the workspace up (`backup_workspace`, an export archive in the
  cache's `backups/`) before touching anything.
* **Dry run on a copy.** Steps never run on the workspace itself: `migrate_workspace` copies it
  (without the cache, `.git`, PDFs and experiment code), runs every step on the copy and opens the copy
  to verify it. `--dry-run` stops there. A real run installs the changed files — `orange.toml` last —
  and records `workspace.migrated`.
* **The event log is never rewritten.** `.orange/events/` is append-only (ARCHITECTURE.md §4); a step
  that changes a byte of it is refused (`migrate.events_modified`) before the real workspace is touched.
  Event-format changes are handled when events are **read** (upcasting by the reducers / the envelope's
  `v`).
* **Newer versions open read-only.** A newer `orange.toml` `schema_version` *or* a newer event envelope
  `v` makes the workspace read-only (`read_only_reason` `schema` / `events`); `orange doctor` reports it
  (`doctor.schema_newer` / `doctor.events_newer`) and the user is told to upgrade Orange. `orange import`
  refuses an archive whose log is newer (`import.newer_events`), and `orange migrate` refuses a workspace
  whose log is newer. `write_kb_lock` never downgrades a newer `kb.lock.json`.

## Frozen sample workspaces

Every release freezes a sample workspace under
`packages/orange-core/tests/fixtures/workspaces/<release>/` (made by `scripts/make_sample_workspace.py`
with that release's CLI). `tests/foundation/test_sample_workspaces.py` copies each sample, migrates it to
the current format the way `orange migrate` does, opens it and checks it replays cleanly. The frozen
samples are never modified.

## Adding a step

1. Bump `SUPPORTED_SCHEMA_VERSION` in `orange_core/config.py`.
2. Write `orange_core/migrations/vNNNN.py` with `apply(root)` — deterministic, idempotent, never touching
   `.orange/events/`; it runs on a copy or a freshly imported archive, so it must not assume empty folders
   exist.
3. List it in `MIGRATIONS` as `Migration(from_version=N, description="…", apply=vNNNN.apply)`.
4. Add unit tests, freeze a sample workspace of the release before the bump, and add a row to the table
   below (`tests/foundation/test_migrations_readme.py` keeps it honest).

## Steps

| From → to | Description | Module |
|---|---|---|
| _none yet: every format is at version 1_ | | |
