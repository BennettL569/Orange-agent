# Workspace infrastructure: import, migrations, cache location, storage warnings, history and rollback

Plan references: §5.1 (workspace layout), §5.2.1 (moving a workspace), §5.16 (web), §5.19 (migrations,
automatic snapshots), §7 (workspace on a sync or external drive), §8 Q17 (version history and rollback).
The user-facing description is in the user guide (`docs/user-guide/en.md` §16). This page is for
developers: where each piece lives, the rules it keeps, and how to extend it.

| Piece | Module | Entry points |
|---|---|---|
| Export / import | `orange_core/archive.py` | `orange export`, `orange import`, `export_workspace`, `import_workspace` |
| Migrations | `orange_core/migrations/` | `orange migrate [--dry-run] [--all]`, `migrate_workspace`, `MIGRATIONS` |
| Cache location | `orange_core/cache_location.py` | `orange cache show / move [--back]`, `GET/POST …/cache[/move]`, web storage banner |
| Storage warnings | `orange_core/workspace.py` (`detect_storage_warnings`) | `WorkspaceRef.storage_warnings`, `orange doctor`, web banner |
| Registry listing & removal | `orange_core/workspace.py` (`match_registered_workspace`, `workspace_home_cache`), `orange_server/workspaces.py` (`WorkspaceManager.unregister`) | `orange workspace list / remove`, `DELETE /workspaces/{ws}`, web Workspaces page |
| Version history and rollback | `orange_core/history.py`, `orange_core/events/rollback.py` | `orange history`, `orange rollback`, `GET …/history`, web "Version history" page |
| Closing a workspace in the server | `orange_server/workspaces.py` (`WorkspaceManager.maintenance`, `unregister`) | cache move, rollback, removal |

## 1. Export and import (`archive.py`)

The module docstring is the specification. In short:

* An export is a zip with one top folder plus `orange-export.json`. It leaves out the cache, third-party
  PDFs and their parsed text, experiment code, `.git/` (unless `--include-git`), earlier exports and lock
  files. Symbolic links are never stored.
* An import treats the archive as untrusted. Every member is checked before anything is written (absolute
  paths, `..`, backslashes, NUL, links, special files, duplicates, case or Unicode-normalisation
  collisions, nested `.git` folders). Size limits apply to the declared total, the member count, the
  compression ratio and the bytes actually read. Orange writes each file itself (never `extractall`),
  into a temporary sibling of the destination that is renamed into place only when it is complete.
  The `details.reason` codes are `archive.UNSAFE_REASONS`; each has the catalog label
  `errors.import.unsafe_member.reason.<code>` (CLI and web show the label, never the code).
* Only a folder named exactly `.git` is the archive's repository. A component that a file system or git
  may treat as `.git` (`_names_repository`: NFC, HFS-ignorable code points removed, cut at `:`, trailing
  dots and spaces stripped, case-folded; `.git` or the NTFS short name `git~1`) is refused: as the top
  folder (`repository_name`; on case-insensitive APFS/NTFS `.GIT` *is* `.git` and would escape the
  sanitising and `--no-git`) and anywhere deeper (`nested_repository`). The staging folder's real entries
  are checked again after extraction.
* Members below `<root>/.orange-cache/` (any spelling that folds to it) are skipped: exports never contain
  the cache, and an archive must not pre-seed `state.db`, chat sessions or indexes.
* After extraction: an older format is migrated (no backup; the archive is the backup). The id is kept
  unless this machine knows it (registry, relocated cache) or `--new-id` is given. Jobs that were active
  become `failed` with reason `jobs.needs_restart` and their open questions are withdrawn.
  `workspace.imported` is recorded, a snapshot is taken, and the workspace is registered.
* An archived `.git/` is kept, but its configuration is rewritten from an allowlist (repository format
  keys only) and hooks, alternates and per-worktree configuration are removed: Orange runs git in every
  workspace, and a repository's own configuration can make git run programs (`core.fsmonitor`, filters,
  `include.path`). Every git call Orange makes also passes `-c core.hooksPath=/dev/null
  -c core.fsmonitor=false` (`snapshots.py`, `history.py`).

## 2. Migrations (`migrations/`)

The top-level [`migrations/README.md`](../../migrations/README.md) documents the format versions, the
per-file version constants and schemas, the rules and the step table; the steps themselves ship inside
the package (`packages/orange-core/src/orange_core/migrations/`).

`schema_version` in `orange.toml` versions the whole workspace format. `SUPPORTED_SCHEMA_VERSION` is in
`orange_core/config.py`. `open_workspace` raises `workspace.needs_migration` (409) for an older workspace
and opens a newer one read-only.

**Read-only reasons.** A workspace is read-only when either format is newer than this Orange:
`Workspace.read_only_reason` is `schema` (a newer `orange.toml` `schema_version`) or `events` (a newer
event envelope `v`, `ENVELOPE_VERSION` — the event log's `schema_version`). `open_workspace` probes the
log tail (`probe_event_log_version`) before building the workspace; a newer event elsewhere is caught
after the replay, and one appended later by another process switches the workspace on `refresh` /
`transaction`. Writes raise `ReadOnlyWorkspace` with `schema_version`/`supported` or
`event_version`/`supported_event_version` accordingly. `orange doctor` reports `doctor.schema_newer` /
`doctor.events_newer`; `orange import` refuses an archive whose log is newer (`import.newer_events`) and
`orange migrate` refuses such a workspace.

`migrate_workspace(root, dry_run=…)` holds the event-log lock for the whole run and:

1. backs the workspace up (an export archive in the cache's `backups/` folder; not for `--dry-run`);
2. copies the workspace (like an export) and runs every step on the copy, writing the new
   `schema_version` after each step;
3. hashes the event log before and after every step: a step that changes a byte of `.orange/events/` is
   refused (`migrate.events_modified`) before the real workspace is touched;
4. opens the copy with strict reducers to verify it (`migrate.failed`, `step: verify`);
5. stops here for `--dry-run`; otherwise copies the changed, added and removed files over, `orange.toml`
   last and atomically (`migrate.install_failed` names the backup), and records `workspace.migrated`.

**Adding a step:** bump `SUPPORTED_SCHEMA_VERSION`, write `migrations/vNNNN.py` with
`apply(root: Path) -> None` (deterministic, idempotent, no assumption that empty folders exist), list it
in `MIGRATIONS`, and add unit tests.

**Sample workspaces (CI).** Before a release changes the format, freeze a sample of the release:

```sh
# with the release's own installation, in demo mode
python scripts/make_sample_workspace.py v0.2.0 --orange /path/to/v0.2.0/bin/orange \
    --python /path/to/v0.2.0/bin/python --source "commit abc1234"
```

It writes `packages/orange-core/tests/fixtures/workspaces/<release>/` (`workspace/`, `expected.json` = the
release's own projection, `README.md`). `tests/foundation/test_sample_workspaces.py` copies every sample,
migrates it to the current format the way `orange migrate` does, opens it with strict reducers, compares
the projection with `expected.json`, and also imports it from an archive. It runs in the normal CI test
job (`pytest -m "not slow and not live"`) on every OS of the matrix. Samples are frozen: never edit or
regenerate one with newer code.

## 3. Cache location (`cache_location.py`, `paths.py`)

The cache (state.db, chat sessions, search index, HTTP and LLM caches, locks, staging, backups) is
`<workspace>/.orange-cache/` by default. `orange cache move` moves it to `~/.orange/workspaces/<id>/`.
That folder holds the cache files plus the marker `orange-cache.json` (`workspace_id`, `workspace_root`,
`moved_at`, and `taken_from` when it was another folder's before).

**Which cache.** `resolve_cache_dir` (used by every `Workspace`, `WorkspacePaths(cache_root=…)`) picks the home cache
when its marker names this folder, or when the folder it names no longer holds a workspace with this id (the drive was
mounted under another name, the project was moved). The marker is then updated and keeps the folder before in
`taken_from`, except by code that only looks (`cache_location`, a read-only `Workspace`). Any other folder with the same
id, a copy, uses its own `.orange-cache/`, so two folders never share a `state.db`. There are two exceptions, because
a folder that is not there may be the original on a drive that is not connected: the folder in `taken_from` takes the
cache back when the folder that took it is not on the list (any more), and the folder on the list that has a
`.orange-cache/` of its own keeps it.

**Known limits.** The rule knows folders by their path. A copy that is opened while the original is away, or before
the original is opened at its new place, gets the original's cache; a backup in the place of the project goes on with
the project's cache; a kept copy that is not on the list changes to the cache of an original that is gone. More rules
(folder keys, notes about users) were tried and dropped: each one brought new rare cases. Two things replace them:

* **No command deletes chats.** `cache move` is refused while `~/.orange/workspaces/<id>/` has the cache of another
  folder, present or not (`cache.in_use`). `--back` sets a `.orange-cache/` that is in the folder (another computer uses
  it, or it is from a backup) aside in `stale/`. A folder is removed only when all of it was copied, and not when
  its chats changed meanwhile.
* **Orange says where other chats are.** `other_chats` looks at the home cache, the folder's own `.orange-cache/`,
  their `stale/`, what a stopped move left (`.*.moving-*`), and the caches of folders that took one out of Orange home
  with `--back` or a new id (noted in `~/.orange/workspaces/.<id>.taken.json`). It returns the places with chat
  messages that the cache in use does not have. `orange cache show`, `orange cache move`, `orange doctor` and
  `orange workspace new-id` print them, with the project folder to open, or else how to copy `sessions/` by hand;
  `GET …/cache` has them as `other_chats`. It cannot find chats in a project folder that was renamed or moved after it
  took the cache along (that project shows them), nor the cache of another computer in that one's Orange home.

`move_cache` must run with the workspace closed in this process. It holds the event-log lock, copies next
to the target, renames into place, switches the marker, and deletes the old folder last. A failure
leaves the old cache in use (`cache.move_failed`). Moving to the place the cache already is →
`cache.already_there`.

## 4. Storage warnings (`workspace.py`)

`detect_storage_warnings(path)` returns codes in this order: sync folders by path markers
(`storage.icloud`, `storage.dropbox`, `storage.onedrive`, `storage.google_drive`, `storage.nutstore`), then
the file system of the mount (`storage.network_fs` for smbfs / nfs / afpfs / webdav / fuse.sshfs …, never
probed further), then `storage.external_drive`. External drives are detected with `diskutil info -plist`
on macOS (`RemovableMediaOrExternalDevice`, `RemovableMedia`, `Removable`, `Ejectable`; cached per mount
point) and with sysfs (`/sys/block/<dev>/removable`, the USB bus in the device path) on Linux. When neither
works, the guess uses the mount alone (a FAT / exFAT / NTFS file system under `/Volumes/`, or any mount
under `/media/` or `/run/media/`). A
failing probe never breaks opening: it yields no warning. Mount entries are `(mount_point, fstype[,
device])`; tests pass `mounts=` and `is_external=` instead of reading the machine.

The message of code `c` is `workspace.<c>` in `content/locales/*/workspace.json`. Where they show:
`WorkspaceRef.storage_warnings` (the open / init response and the summary), the web banner
(`web/app/src/components/StorageBanner.tsx`), `orange init` / `import`, and `orange doctor` (`storage`,
plus `cache`: warn while the cache is still in a risky workspace folder).

## 5. Version history and rollback (`history.py`, `events/rollback.py`)

`list_snapshots` reads the first-parent history and parses Orange's own snapshot subjects into `reasons`
(`parse_reasons`). Clients localize the reasons and hide commit ids and authors while
`[git] hide_in_gui` is true (`hide_git` in the response).

`rollback(ws, commit)` (see the module docstring for every refusal) runs inside one workspace transaction:

1. refuses while a job is active (`workspace.jobs_active`, `details.jobs`), for a read-only workspace, and
   for a version with another `schema_version` or `workspace_id`, or whose event log is not a prefix of the
   current one;
2. takes a "before rollback" snapshot (the undo point);
3. restores every tracked file except `.orange/events/` (`git restore --source=<commit>`); git-ignored files
   (cache, PDFs, experiment code) are not touched;
4. appends `workspace.rolled_back` `{to_commit, to_seq, before_commit, effective}` and marks every job that
   was active at that version `failed` with `jobs.needs_restart`;
5. takes a snapshot of the result.

Steps 2-5 hold the per-folder snapshot lock (`snapshots.snapshot_lock`, re-entrant). A background snapshot
that was queued before the rollback (the server's snapshot thread) therefore waits for the whole rollback
and never commits restored files together with the event log of before the rollback. Lock order: the
event-log lock (transaction) first, then the snapshot lock; `snapshot()` never takes the event-log lock.

**The log stays append-only.** The projection rule (ARCHITECTURE.md §4): the last `workspace.rolled_back`
event R decides. An event is in effect iff `seq >= R.seq` or its seq is in `R.data.effective`. Events that
are not in effect are folded only into slices registered with `keep_on_rollback=True`: the display-id
counters (an id is never handed out twice; job ids name DBOS workflows, point and paper ids name folders),
the budget (money spent stays spent) and `authorship` (which opinions are the user's own, also after a
rollback to before an import). Readers of raw events that build user-visible content (report,
writing and review stages) use `EventStore.effective_events()`. `Projector.apply` replays from scratch when
a batch contains a rollback; `load()` does the same when it catches up over one written by another
process.

**Idempotency follows the same rule** (`EventStore`, `events/rollback.py`): an idempotency key that only
events voided by the last rollback used is free again, and lookups (`append`, `get_by_idem`) return the
newest event with the key that is in effect. Repeating an action on something the rollback reopened
(answering a reopened question again: `answer:<qid>:scope`, `…:reask`, `…:clarified:<q>`; saving a paper
revision again; `QuestionService._replayed` keys) therefore writes a new event instead of silently
returning the voided one. Exception: `budget.*` ledger events keep their keys
(`IDEM_SURVIVES_ROLLBACK_PREFIXES`) - the budget slice keeps folding them, and `MeteredRuntime` counts
execution attempts by key, so an attempt is never charged twice.

## 6. Closing a workspace in the server (`WorkspaceManager.maintenance`)

Moving the cache and rolling back must not run while this process has the workspace open.
`maintenance(ws_id, operation)`:

* marks the workspace as under maintenance: new requests for it (and opening its folder) get 503
  `workspace.busy`;
* refuses with 409 `workspace.chat_active` while a chat run is registered on the open workspace
  (`begin_chat`, counted in `OpenWorkspace.active_chats` under the manager's lock, so the check and a new
  run cannot interleave). `POST /workspaces/{ws}/chat` registers its run before building the agent and ends
  it when the whole response is over (streamed, failed or cancelled; `_EndsChat` wraps the ASGI call): the
  run writes its conversation and its budget in-flight markers into the cache folder it found at the start;
* inside the workspace's write transaction, refuses with 409 `workspace.jobs_active` when a job of the
  ledger is active or the job host is starting or running one (`host_active_jobs`), then closes the
  `Workspace` object. Writers that were waiting for the lock get `workspace.closed`, and SSE streams of the
  old object end. The web client reconnects with `?since=`;
* runs the `on_close` callbacks, then waits for the knowledge-base refreshes of the workspace to stop
  (`orange_server.knowledge.stop_indexing`): the watcher indexes into the cache folder, and a refresh
  that kept running would write a stray index into the old folder (or into a rolled-back one). A closed
  workspace makes every refresh stop at its next step (`KnowledgeBase._check_open`: before the index
  folder is created, between files, between embedding requests, before the write; a file being read by
  tier 1 or an embedding request is abandoned, only a write in progress is finished). When one has not
  stopped after `KB_STOP_TIMEOUT_S` (60 s) the maintenance is given up with 409 `workspace.kb_busy`;
* calls `operation(root)`, and reopens the workspace in `finally`, also when the operation (or one of
  the steps above) failed. The `on_open` callbacks run again (point views, snapshots, the job host's
  watcher).

**Removing a project from the list (`WorkspaceManager.unregister`).** `DELETE /workspaces/{ws}` removes
only the entry in `~/.orange/workspaces.json`: no project file is deleted or changed, a missing folder is
never recreated (and `KnowledgeBase.write_lock` / background indexing also skip writes when `orange.toml`
is gone), and a relocated cache folder (`~/.orange/workspaces/<id>/`, reported as `home_cache`) is
left in place. `match_registered_workspace` refuses empty/blank references (`WorkspaceNotFound`; `.` stays
valid), falls back to `os.path.samefile` for existing folders (handling case-insensitive filesystems such
as APFS), and compares workspace names after NFC normalization. The route accepts optional `?path=` and
`?cancel_jobs=` query parameters (sent by both CLI and web): if `path` is given and differs from the
registered path — or from an already-open workspace's root under `self._lock` when `orange.toml` exists
there — removal is refused with 409 `workspace.path_changed` so a stale "Folder missing" view cannot drop
a project already reopened at its new path. It runs outside the open-workspace dependency (so it works when
the folder is gone), takes the resolved path's key lock and sets both the `_maintenance` marker
(`workspace.busy`, always cleared in `finally`) and `_removed` (discarded in `finally` if removal fails),
and refuses active chats (`workspace.chat_active`). While the project folder exists on disk (`orange.toml`
present), jobs that are running or waiting for an answer refuse removal (`workspace.remove_jobs_active`:
union of `host_active_jobs`, `host_live_jobs` — live DBOS runs of the current `ORANGE_WF_VERSION` queried
before entering the workspace write lock, catching waiting jobs right after a server start before recovery
registers their tasks while ignoring older-version runs — and, for an open workspace, ledger jobs in
`pending`, `running`, or `waiting_input`; paused and finished jobs do not block; an unreadable ledger
refuses). When the folder is **missing** (no `orange.toml` at the root), removal calls the job host's
`host_abandon_jobs(ws_id, cancel_jobs)` hook: if there are live or undecided orphaned jobs and
`cancel_jobs` is false (e.g. the folder vanished after the present-folder confirmation prompt opened), it
refuses with 409 `workspace.remove_would_cancel_jobs` (`details: {jobs, ids}`) before recording or stopping
anything (the web dialog stays open, switches to the missing-folder text and refreshes the list so a second
click confirms with `cancel_jobs=true`; the CLI sends `cancel_jobs=not entry.exists` captured before
prompting); when `cancel_jobs` is true (or there are no jobs), it records/updates an orphan entry with
decision `"abandon"` for every live execution and every undecided orphan of the workspace, cancels the live
DBOS workflows and stops their tasks, signals waiting orphan gates, discards the workspace from
`host.reconciled`, and returns their IDs in `cancelled_jobs` (writing nothing into the missing path; if
ending a job fails, removal is refused and the entry stays). An open workspace is closed under its write
transaction when writable and present on disk (unsubscribing point views and git auto-snapshots via
`OpenWorkspace.stop_views` inside that transaction after job checks pass and before `Workspace.close`, so
catching up on external events writes no view or snapshot files; read-only workspaces and missing folders
skip the transaction and `Workspace.close` uses `_read_lock` when `not self.folder_present()` or
`.orange/events/` is gone so `EventStore.locked()` never touches a deleted, unreadable or replaced folder),
`on_close` callbacks and `stop_indexing` run (reopening on a half-way
failure such as `workspace.kb_busy` without unregistering), and `unregister_workspace` runs last.
`WorkspaceManager.get` re-checks the registry under the key lock so a concurrent open cannot put a removed
project back on the list, `try_open_workspace` passes `for_job=True` to `open_or_init` (and skips paths
where `not folder_holds_workspace(path, ws_id)`) so a workflow's gate
refuses any id in `_removed` (checked under `self._lock` together with `register_workspace`; a user open
with `for_job=False` clears `_removed`) and never opens another project sitting at an old path, and
`reconcile_jobs` skips workspaces that are not in
`workspaces.json` so a server restart never re-registers a removed project (its jobs and any abandon
entries are reconciled lazily if the folder is opened again). Presence checks everywhere use
`folder_holds_workspace(root, id)` (cached by `orange.toml`'s `(st_dev, st_ino, st_size, st_mtime_ns,
st_ctime_ns)` signature — one `stat` when unchanged; exposed as `Workspace.folder_present()` and
`RegisteredWorkspace.exists`): a folder counts as **present** only when `orange.toml` is a regular file
that does not name a different `project.workspace_id` (an unparseable file keeps the id it had when the
process last read it, and one without any id counts as the same project, so hand edits do not make an open
project "missing"). A deleted folder, an
unreadable folder (any `OSError` from `stat`, e.g. `chmod 000`, which returns `False` instead of raising
`PermissionError`), or a folder now holding another project all count as **missing**: `Workspace.transaction`
refuses a replaced folder with `workspace.not_found` (`missing: true`) before taking the event-log lock,
`Workspace.refresh`, KB indexing, `watch_once` and SSE `_read_since` skip non-present folders without
locking or writing, and `_find_open_by_root` skips open objects whose folder no longer holds their id so
the project now at that path opens as itself. `WorkspaceManager.get` checks `folder_holds_workspace` on
already-open workspaces, raising 404 `workspace.not_found` (`missing: true`) if the folder was moved,
deleted, unreadable or replaced so a CLI `ws_call` in the new folder reopens it there instead of writing
into a recreated or replaced old path: `WorkspaceManager._register` closes the stale object (`_drop_moved`: `on_close`,
`close`, `stop_indexing`, writing nothing to the old path) and opens the new folder when no chat or job
uses it; if a chat or job is still active on the vanished or replaced old root it refuses with 409
`workspace.moved_busy` (a real copy whose old folder still holds the same id keeps 409
`workspace.duplicate_id`). On
the web, `WorkspaceLive`'s `onFatalClose` refetches the summary so another tab open on the removed project
receives 404 `workspace.not_found` and `WorkspaceLayout` replaces the page content with a removed /
missing-folder panel instead of showing stale data.

### Which folder an id means

`project.workspace_id` is copied with the folder, so the id alone does not name a project; the entry in
`workspaces.json` does. One rule, in `orange_core.workspace` (`ensure_not_a_copy`):

* the id belongs to the folder on the list as long as that folder holds a project with this id
  (`folder_holds_workspace`; a folder that is there but cannot be read counts as well: nobody can tell that
  it was moved). Another folder with the id is a copy: 409 `workspace.duplicate_id` (`workspace_id`,
  `open_path` = the folder on the list, `requested_path`), before anything is created in it. Two spellings of
  one folder are the same folder (`same_folder`: `samefile`);
* only when the listed folder is gone or holds another project is the folder a moved project, and the list
  follows. A copy opened while the original's drive is not connected is taken for the moved project: the two
  cannot be told apart, and the user guide says so (16.6).

It is checked in `register_workspace` (under the registry lock, so whoever writes the list cannot forget it;
it also never lists a folder under an id that its `orange.toml` does not have), in
`open_workspace(register=True)` and in `WorkspaceManager.open_or_init` before the folder is opened, whether the
original is open or not. The relocated cache follows the same rule (`still_holds`).
`WorkspaceManager.get(id)` opens the listed folder only as the project asked for, never as the one that is in
its place.

The id cannot tell two copies apart that changed places under an open workspace (a swap, an older copy restored
in place). The log can: event ids are unique, so `EventStore` remembers the last line it read and where that was,
and when another line is there now (`replaced()`), it reads the log again from the start, and `Workspace`
replays it and follows `orange.toml`. The services of an `OpenWorkspace` (chats, watchers) were built for the
folder that was there before, so `WorkspaceManager` closes and opens it again (`_drop_replaced`). It does not
while a job or a chat uses it: until that is over, only the log and the settings are followed. The object keeps the
`generation` of the log it was built for, because a file watcher may have read the new log before.

Job numbers (`J0001`) come from the log and so belong to a folder; runs belong to an id in the Orange home
(`durable.sqlite`, `<id>:<job>:<run>`). Two copies that had the same id in turn can both have a J0002. A start
therefore takes the next free run number (DBOS would answer with the result of an old run of that name), and
reconciliation (`reconcile_workspace`, once per opening) and the orphan registry judge a job only by the run that
this folder's log names, or by one that Orange was stopped before attaching: not older than the job when the log
names none, or than a resume that no run was attached for since (`JobView.resumed_at`). After a start
`reconcile_jobs` opens the folder on the list, never the path that a run was started with.

The CLI turns the folder it works on into an id in one place, `AppState.ws_id()`: the first use opens the
folder on the server (`POST /workspaces`), which answers with its id or refuses. It never takes the id out of
`orange.toml` and asks the server for that: this wrote into the original from within a copy. When the server
finds another id in the folder than the CLI did, the folder was replaced meanwhile and the command stops.
`-w` goes through `resolve_workspace`: a path means the folder; an id, name or prefix means the listed project
and is refused when its folder is missing (`workspace.folder_missing`), holds another project (`workspace.folder_replaced`)
or several match (`workspace.ambiguous`). `orange explore orphaned --resume/--abandon` lists the jobs of all
projects, but decides only a job of the project it runs in or was given; outside a project the number is enough
while one project has it (`cli.explore.orphan_ambiguous` otherwise).

`orange workspace new-id` (`orange_core.new_id.give_new_id`, local, without the server: it would refuse the
copy) is the way out: active jobs become `failed` (`jobs.needs_restart`) and their open questions are withdrawn (as
in an import), `workspace.id_changed` is logged, a
cache in Orange home goes along, `orange.toml` gets the new id last, the copy goes on the list. The registry stays
locked from the check to that entry (`relisting`; lock order: event log, then registry, then cache), so a server
that opens the copy meanwhile either lists it first, and the new id is refused, or is refused itself. It is
refused for the listed folder (`workspace.id_listed`), before anything is created in it. No id is ever changed
without this command (or `orange import`), and none is made up: an `orange.toml` without one is refused
(`config.invalid`).

The folder that gets the new id can be the original, too (its drive was away, or the copy is to be kept), and its
chats may be in `~/.orange/workspaces/<old id>/`. `cache_under_new_id` decides by the marker:

| the cache of the old id | under the new id |
|---|---|
| names this folder, and no other one used it | the cache is renamed; nothing stays under the old id |
| was used by this folder and another one (`workspace_root` and `taken_from`) | a new cache with a copy of `sessions/`; the other folder keeps the old one (`chats_copied_from`) |
| names a folder that is not there; this one has no `.orange-cache/` | the same: this may be the project after a move |
| anything else | nothing: this folder keeps its `.orange-cache/`, or starts without chats |

Chats that did not come along are in the result (`other_chats`, section 3), and the command says where they are.
The workspace is opened with a temporary `cache_root` meanwhile, so that opening it neither creates a cache nor
takes one over before the locks are held. When a step before `orange.toml` fails, the cache is put back and
`workspace.new_id_failed` says that the folder keeps its id. When the process is killed there, the command
finishes the change that the log already has when it is run again: the same new id, no second event. A copy made
of such a half-changed folder gets another one.

A folder or an `orange.toml` that cannot be read is `config.unreadable` (`has_config`, `read_toml`);
`discover_workspace` passes over parent folders that cannot be read. `orange doctor` in a folder that the server
refuses shows only the general checks, since the server's rows about open projects would describe the original;
outside a project each of these rows names its project.

## 7. API

| Method & path | Purpose |
|---|---|
| DELETE `/workspaces/{ws}` (`?path=&cancel_jobs=`) | `{id, name, path, missing, home_cache, cancelled_jobs}`; removes only the registry entry (no files touched; when missing, abandons live/orphaned jobs when `cancel_jobs=true` and returns their IDs); 404 `workspace.not_found`, 409 `workspace.path_changed` / `workspace.chat_active` / `workspace.remove_jobs_active` / `workspace.remove_would_cancel_jobs` / `workspace.kb_busy`, 503 `workspace.busy` |
| GET `/workspaces/{ws}/cache` | `{location: workspace|home, path, other_chats: [{path, used_by, opens}], size_bytes, storage_warnings}` |
| POST `/workspaces/{ws}/cache/move` | `{to: home|workspace}` → `{workspace_id, from, to, location, files, bytes, cache: {location, path, other_chats}}`; 409 `workspace.jobs_active` / `workspace.chat_active` / `workspace.kb_busy` / `cache.already_there` / `cache.in_use`, 503 `workspace.busy` |
| GET `/workspaces/{ws}/history?limit=&skip=` | `{status: ok|no_repo|unavailable, items, has_more, hide_git, auto_commit, last_rollback}` |
| GET `/workspaces/{ws}/history/{version}` | rollback preview: `changed_files` (max 500), `changed_total`, `jobs_active`, `blockers`, `can_rollback`; changes nothing |
| POST `/workspaces/{ws}/history/{version}/rollback` | `{confirm: true}` (required) → `{to_commit, before_commit, after_commit, jobs_marked, changed_total, last_seq, …}`; 409 `workspace.jobs_active` / `workspace.chat_active` / `workspace.kb_busy`, 503 `workspace.busy` |

Events: `workspace.imported`, `workspace.id_changed`, `workspace.migrated`, `workspace.rolled_back`. The web
invalidates every query of the workspace on each of them.

## 8. Tests

* core: `tests/foundation/test_workspace.py`, `test_archive.py`, `test_migrations.py`, `test_sample_workspaces.py`,
  `test_cache_location.py`, `test_new_id_chats.py`, `test_storage_external.py`, `test_history.py`,
  `test_rollback_projection.py`, `test_rollback_idempotency.py`, `test_workspace_identity.py` (copies, moves, new ids);
* server: `orange-server/tests/core/test_workspaces_api.py`, `test_maintenance_api.py`,
  `orange-server/tests/jobs/test_explore_demo.py`, `test_chat.py` (chat runs block maintenance);
* CLI: `orange-cli/tests/cli/test_cli_workspace.py`, `test_cli_maintenance.py`,
  `test_cli_workspace_identity.py` (against the real server app);
* web: `web/app/src/__tests__/workspaces.test.tsx`, `history.test.tsx`, `storage.test.tsx`, `live.test.ts`,
  `errors.test.tsx` (reason labels), `web/sdk/test/sse.test.ts` (reconnect after the server ends a stream).
