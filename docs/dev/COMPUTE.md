# Compute servers, runs and the evidence ledger

Plan references: D7 (experiment execution and sandbox), §5.1 (`experiments/`, `data/`, `results/`), §5.9
(providers), §5.10 (RunSpec, run.json, evidence ledger, dataset registry, reproduction packages), §5.17
(security baseline), §5.18 (privacy), §5.19 (schema versions).

## 0. Scope of this release

The user decided on 2026-11-28 **not** to build an experiment executor. Orange does not run experiments on
this computer or on a server: no sandbox, no GPU runner, no job submission. What exists are the
interfaces an executor could plug into, a real connection check for servers, and a bridge for
results computed elsewhere:

| Built | Deferred (and why) |
|---|---|
| `RunSpec` (fixed now, per D7) and `run.json` (`RunRecord`) with the §5.10 provenance fields, exported as JSON Schema | Running a `RunSpec`: needs the sandbox decision of D7 (srt blocks Metal on macOS; GPU access under a sandbox is untested on Linux) and a user-approval flow |
| `ComputeBackend` protocol, the `local` and `ssh` backends with a real `check()` | `submit` / `status` / `logs` / `fetch` / `cancel`: they raise `compute.execution_not_available` |
| Plugin discovery (`orange.compute_backends` entry points) | Docker, Slurm, SkyPilot, Modal backends (M2/M3 in the plan) |
| `[compute.backends.<id>]` in the app config, `[executors] default` naming a backend | Syncing code and data to a server, remote working directories (`remote_workdir` is stored, not used) |
| `orange run import`: copy a results folder into `experiments/E…/runs/R…/`, metrics into `results/ledger.jsonl`, marks (`for_paper` / `void`); papers print ledger values as `\ov{}` and `orange lint-numbers` checks them (`docs/dev/WRITING.md`) | Analysis scripts that write the ledger |
| Dataset registry (§11): `orange data import / register`, `data/MANIFEST.sha256`, `data/DATASHEET.md`, the run ↔ data-manifest check | Fetching data from a URL (Orange never downloads data; `source` is text) |
| Figures and tables from the ledger (`orange figure chart`, `orange table generate`, provenance registration of figures made elsewhere; `docs/dev/WRITING.md` §7) | Charts other than bar / line; running the user's own plotting scripts (that needs the executor) |
| Reproduction packages for a paper or chosen runs (§12, `orange repro export`) | Re-running a package (needs the executor) |
| Self-hosted model servers as first-class providers (`self_hosted`) | — |

The verify pipeline's `standard` depth still falls back to reasoning verification
(`mve_fallback_reasoning`): there is no MVE runner.

## 1. Packages

```
orange_core.hosts        validation of host / user / jump host / key path, loopback test (pure)
orange_core.compute      RunSpec, RunRecord, ComputeBackend, local + ssh backends, registry, config helpers
orange_core.experiments  slice "experiments", ExperimentService (import, marks), ledger
orange_core.datasets     slice "datasets", DatasetService (import, register, manifest, datasheet)  (§11)
orange_core.results      figures and tables from the ledger, figure provenance (WRITING.md §7)
orange_core.repro        reproduction packages (§12)
orange_server.routes.compute / .runs / .datasets / .results / .repro   REST
orange_cli.commands.compute            orange compute …, orange run …
orange_cli.commands.results            orange data …, orange figure …, orange table …, orange repro …
web: Settings → Compute servers; Experiments (runs: list / filter / compare / curves / mark / import,
     experiments, the evidence ledger) and the run page; point detail → Runs (read-only, links to the
     run page and Experiments); Data & figures (datasets, figures, tables, reproduction packages)
```

`orange_core.compute`, `orange_core.experiments`, `orange_core.datasets`, `orange_core.results` and
`orange_core.repro` are framework-free (no FastAPI, no pydantic-ai). Import rules (import-linter):
`datasets` imports none of `experiments`, `papers`, `results`, `repro` (experiments reads the data
manifest); `papers` imports neither `results` nor `repro` (they build on it).

## 2. RunSpec (`orange_core.compute.spec`)

```python
RunSpec(
    argv=["uv", "run", "python", "train.py", "--config", "configs/base.yaml"],  # a list, never a shell string
    cwd="code",                                  # relative to the experiment directory
    env_lock=EnvLock(path="env/uv.lock", sha256="…"),   # or pixi.lock
    inputs=["configs/base.yaml"],                # read-only, relative to the experiment directory
    workspace_inputs=["data/processed"],         # read-only, relative to the workspace root
    outputs=["runs/R0003"],                      # the only writable places (experiment directory)
    network_allowlist=["huggingface.co"],        # empty = no network
    resources=Resources(cpus=8, memory_gb=32, gpus=1, gpu_type="A100"),
    timeout_s=7200,
    budget=RunBudget(max_cost=20, currency="CNY", max_gpu_hours=2),
    labels={"seed": "1"},
)
```

Two roots. `cwd`, `env_lock.path`, `inputs` and `outputs` are relative to the experiment directory
(`experiments/E…/`: `code/`, `env/`, `configs/`, `runs/`). `workspace_inputs` are read-only paths
relative to the workspace root: plan §5.1 keeps the shared data there (`data/raw/`,
`data/processed/`, `data/MANIFEST.sha256`), not inside an experiment, and
`provenance.data_manifest_sha256` hashes that workspace file. Writable outputs exist only inside
the experiment. `workspace_inputs` may not start with `.orange`, `.orange-cache` or `.git`. An
executor resolves every path against its root again (links included) and refuses what leaves it.

Validation (`parse_run_spec` raises `compute.invalid_spec` with per-field errors): `argv` non-empty,
strings only, no NUL; every path relative to its root, no `..`, no absolute paths (`/x`, `C:\x`),
no `~`, `/` as separator; allowlist entries are DNS names (`*.` wildcard allowed).
D7's warning applies: a domain allowlist does not prevent exfiltration (huggingface.co accepts
uploads), so projects with sensitive data should use an empty list once execution exists.

## 3. run.json (`orange_core.compute.record.RunRecord`)

`experiments/E<NNNN>-<slug>/runs/R<NNNN>/run.json` is the authoritative record of a run; it is
written by Orange only. Schema: `schemas/compute/run.schema.json` (generated, see §9).

| Field | Content |
|---|---|
| `schema_version`, `run_id`, `experiment_id`, `point_id`, `origin` (`import` / `executor`), `status` | identity |
| `provenance.contract_sha256` | hash of the experiment plan (`contract.yaml`, §7) the run was made under, when its `run.json` says so; optional, never required |
| `provenance.git_commit`, `git_dirty`, `git_dirty_sha256` | code commit; whether the tree was dirty; hash of `git diff HEAD` |
| `provenance.config_sha256`, `env_lock_sha256` (+ `env_lock_path`), `data_manifest_sha256` | config, environment lock, the workspace's `data/MANIFEST.sha256` |
| `provenance.seeds` | `{name: int}` |
| `provenance.hardware` | hostname, OS, arch, CPU, CPUs, memory, GPUs (name, vendor, memory), driver, CUDA, Python |
| `provenance.trace_id` | Orange trace (runs Orange starts) |
| `started_at`, `ended_at`, `exit_code`, `cost` (`amount`, `currency`, `gpu_hours`) | execution facts |
| `backend` (`id`, `kind`, `host`), `metrics_summary`, `labels`, `notes` | where it ran, final metric values |
| `files` | every stored file: path, bytes, SHA-256 (`run.source.json` included) |
| `source` | `kind`, `imported_at`, `original_name` (folder name, not its path), `run_json_sha256` (of `run.source.json`, the imported `run.json` kept byte for byte), `content_sha256` (fingerprint of the imported files) |
| `provenance_status`, `missing_provenance` | `complete` / `partial` |
| `extra` | keys of an imported `run.json` Orange does not know (kept, never interpreted) |

**Provenance completeness.** `PROVENANCE_FIELDS` = git commit, git dirty state (clean,
or dirty *with* the diff hash), config hash, env-lock hash, data-manifest hash, seeds, hardware
(at least one fact about the machine: OS, arch, CPU, CPUs, memory, GPUs, driver or CUDA; `{}` or a
host name alone does not count), start, end, exit code. A run missing any of them is accepted and marked `partial`; every list
(CLI, web) shows it. `cost` and `trace_id` are recorded when known but not required: a run on the
user's own server has no metered cost, and only runs Orange starts have a trace.

The contract hash used to be required. Older events and `run.json` files therefore list
`contract_sha256` in `missing_provenance`; nothing is rewritten. One shared function,
`current_provenance(status, missing)` (`orange_core.compute.record`), corrects a stored list **when
read**: it drops `RETIRED_PROVENANCE_FIELDS` (`contract_sha256`), and a `partial` run left with no
missing name becomes `complete` (a `partial` run with an empty list stays `partial` — the reason is
unknown). The `experiments` reducer (`_on_run_imported`) and `ExperimentService.run_record` both call
it, so lists, the run page, the CLI and every package agree.

## 4. Backends (`orange_core.compute.backend`)

```python
class ComputeBackend(Protocol):
    id: str; kind: str
    def describe(self) -> BackendInfo          # no I/O
    def check(self) -> CheckReport             # reachable, latency, OS, python, CPUs, memory, GPUs
    def submit(self, spec, *, run_id) -> RunHandle
    def status(self, handle) -> RunStatusReport
    def logs(self, handle, offset=0) -> LogChunk
    def fetch(self, handle, dest) -> FetchResult
    def cancel(self, handle) -> None
```

`check()` never raises for connection problems; it returns `ok: false` with an error `code`. The
built-in backends derive from `DescriptorBackend`, whose execution methods raise
`ExecutionNotAvailable` (`compute.execution_not_available`, HTTP 501, `details.command =
"orange run import"`). `BackendInfo.execution` is `"planned"` for every built-in backend.

### `local`

This computer, always present, cannot be configured or removed. `check()` reports OS, arch, the
Python Orange runs on, `os.cpu_count()`, memory (`sysconf`, `sysctl hw.memsize` fallback), an Apple
GPU on Apple silicon (`machdep.cpu.brand_string` → "Apple M3 Max GPU", shared memory) and NVIDIA
GPUs when `nvidia-smi` is on PATH.

### `ssh`

`check()` runs the system `ssh` with an argv list:

```
ssh -o BatchMode=yes -o ConnectTimeout=<n> [-p <port>] [-i <key> -o IdentitiesOnly=yes]
    [-o ProxyCommand=<jump hops>] [-l <user>] -- <host> sh -s
```

Jump hosts are **not** passed as `-J`: OpenSSH starts the hop's `ssh` with only `-F` / `-v` / `-W`
(`ssh -v … -J bastion …` logs `Executing proxy command: exec ssh -F /dev/null -v -W '[%h]:%p'
bastion` with OpenSSH 10.5), so the hop would run without `BatchMode` and `ConnectTimeout`. Orange
builds the chain itself (`orange_core.compute.ssh.proxy_command`): every hop is
`ssh -o BatchMode=yes -o ConnectTimeout=<n> [-o ProxyCommand=<earlier hops>] [-p port] [-l user]
-W [%h]:%p -- <hop>`. ProxyCommand runs through `$SHELL -c`, so `SHELL=/bin/sh` is set for the
child, every value is `shlex`-quoted and `%` is escaped once per nesting level (each `ssh`
token-expands its own ProxyCommand). Jump hops use the agent / `~/.ssh/config` for keys, as with
`ssh -J`; `identity_file` is for the server. The chain was checked against OpenSSH 10.5 with a
logging wrapper (two hops: every level got `BatchMode=yes` / `ConnectTimeout` and the right
`-W [host]:port`). The child also runs in a new session (no controlling terminal), so no `ssh` in the
chain can open `/dev/tty` to prompt, and a timeout kills the whole process group.

Time bound: `check_time_limit` = `connect_timeout_s` × (1 + number of jump hops) + 20 s for the
probe; at most `MAX_CHECK_SECONDS` = 120 × 5 + 20 = 620 s. The CLI waits up to 660 s for
`POST …/test` (`orange_cli.sdk.COMPUTE_TEST_TIMEOUT`), so it sees the server's answer and hint.

and sends the fixed probe script `orange_core.compute.probe.PROBE_SCRIPT` on stdin (no user input
is ever part of it): `uname -sm`, `uname -r`, `python3 --version`, `nproc`, `MemTotal` /
`hw.memsize`, `nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader`.
The output is parsed defensively (markers, line and count caps, control characters stripped,
numbers by regex; a login banner before the marker is skipped).

Security rules (§5.17):

* host, user, jump host and key path are validated by `orange_core.hosts` (no leading `-`, no
  whitespace or control characters; host names, IPv4, IPv6 with a zone id of letters, digits, `.`,
  `-`, `_` only, ssh-config aliases; user names take `$` only as the last character, jump users
  never), again when the argv is built, and `--` ends the options before the host. No shell
  metacharacter can pass: OpenSSH puts `-J` values into `sh -c` and the destination into `%h` of a
  user's ProxyCommand / `Match exec`, and OpenSSH before 9.6 does not refuse such names itself;
* `BatchMode=yes` on the connection and every hop, and no controlling terminal: ssh never prompts;
  Orange never passes `StrictHostKeyChecking=no` and never touches `known_hosts`;
* the child gets a clean environment (`PATH`, `HOME`, locale, user, `TMPDIR`, and `SSH_AUTH_SOCK`
  so the user's agent works); Orange's own secrets are never passed on;
* no password and no private key is ever stored: `identity_file` is a path, and a value that looks
  like key material is refused (`key_material`). The `PUT /compute/backends/{id}` body forbids
  unknown fields, so a `password` field is a 422.

Failure codes (each message carries a hint, with `details.ssh_command` = the command to try by
hand): `compute.ssh_host_key_unknown` ("connect once with `ssh user@host`, check the fingerprint"),
`…_host_key_changed`, `…_auth_failed`, `…_timeout`, `…_dns_failed`, `…_connection_refused`,
`…_unreachable`, `…_identity_missing`, `…_not_installed`, `…_probe_failed` (connected, answer
unreadable), `…_failed` (anything else; `details.stderr` has the last lines).

Tests use a fake `ssh` program on PATH (`packages/orange-core/tests/compute/test_ssh_backend.py`).

## 5. Plugin contract (`orange_core.compute.registry`)

```toml
[project.entry-points."orange.compute_backends"]
slurm = "orange_slurm:create_backend"
```

```python
def create_backend(backend_id: str, config: ComputeBackendConfig) -> ComputeBackend: ...
```

* the entry-point name is the kind (`[a-z][a-z0-9_-]*`); plugin-specific keys of
  `[compute.backends.<id>]` are in `config.model_extra`;
* built-in kinds (`local`, `ssh`) can never be replaced by a plugin;
* a plugin that fails to import is reported (`KindInfo.error`, `GET /compute/backends` → `kinds`)
  and never breaks Orange; building or returning a non-backend raises `compute.plugin_failed`;
* discovery happens once per process (`available_kinds(refresh=True)` re-reads);
* a plugin is code you install: only install plugins you trust. Orange will ask the user before the
  first run on any backend once execution exists.

The test registers a fake plugin through a `*.dist-info/entry_points.txt` on `sys.path`.

## 6. Configuration

Machine level, like providers (`~/.orange/config.toml`, `AppConfig.compute`):

```toml
[compute.backends.gpu-box]
kind = "ssh"
host = "gpu-box.lab.example.edu"     # or an alias from ~/.ssh/config
user = "alice"
port = 22
identity_file = "~/.ssh/id_ed25519"  # optional; agent / ssh config otherwise
jump_host = "alice@bastion.example.edu"
remote_workdir = "/scratch/alice/orange"
connect_timeout_s = 10
label = "Lab A100"
notes = "4x A100 80GB"
```

Project level: the existing `[executors] default` (default `"local"`) keeps working and may name a
backend id. Any value an older version (or a hand edit) wrote still loads; `orange compute default`
and `PUT /workspaces/{ws}/compute/default` only write `local` or ids of configured servers, and a
value that names no server simply marks none. Both are optional keys with
defaults, so `schema_version` stays 1 (config rule: adding optional keys is not a format change;
unknown keys survive round trips). `GET /compute/backends?workspace=` marks the project default;
`PUT /workspaces/{ws}/compute/default` sets it (unknown id → 404).

## 7. Experiments, runs and the ledger (`orange_core.experiments`)

Slice `experiments` (event log + projection, ARCHITECTURE.md §4):

```
experiment.created  subject=E0001  {display_id, slug, title, point_id, dir}
run.imported        subject=R0003  {display_id, experiment_id, point_id, dir, folder, import_id, status,
                                    exit_code, started_at, ended_at, backend, provenance,
                                    missing_provenance, seeds, labels, metrics,
                                    cost?: {amount?, currency?, gpu_hours?}, ledger_count, …}
run.marked          subject=R0003  {mark: none|for_paper|void, previous, reason, experiment_id, point_id}
```

`E` and `R` ids are workspace-wide and come from the foundation counters, which a rollback does not turn back: no id is
given twice. `folder` is the name of the imported folder (not its path), so that somebody recognises the run; runs of an
older Orange have it only in `run.json`. Both imports and marks trigger a git snapshot.

**The experiment plan of a point** (slice `plans`, `orange_core.plans`) lies in the folder of its experiment:
`contract-v<n>.yaml` for every locked version and `contract.yaml` for the one in force
(`schemas/experiments/contract.schema.json`). The first lock takes the point's only experiment, else it creates one. An
import with a point but without experiment and title goes there too. The files are rendered from the log and written by
`plans.files.subscribe_plan_files`; Orange does not read changes made in them, and a file with other content is never
overwritten (`plans.file.changed`). What a run is in the plan comes from the user, else from the labels `plan` and
`dataset` of its `run.json`.

### Import (`ExperimentService.import_run`, `POST …/runs:import`, `orange run import`)

Accepted folder layout: `run.json` (Orange's format or a flat object with the same keys; aliases
such as `seed`, `commit`, `argv`, `start_time` are understood), `metrics.jsonl` (long lines
`{"name", "value", "step"?, "split"?, "seed"?, "unit"?}` or wide lines `{"step": 10, "loss": 0.3}`),
`metrics.json` (final values), `stdout.log`, `stderr.log`, `cmd.sh`, `artifacts/…`; every other file
ends up under `artifacts/`. At least one of `run.json`, `metrics.jsonl`, `metrics.json`,
`stdout.log` must exist.

Steps: validate and list the folder, plan the destination names (outside the lock) → copy into
`.orange-cache/staging/` while hashing (the source `run.json` becomes `run.source.json`), parse that
copy and the metrics → in one transaction refuse a duplicate, allocate ids, move the staging folder
to `experiments/E…/runs/R…/`, write Orange's `run.json`, append the ledger, commit the events. A
failure before the commit removes what was copied.

**Names.** `metrics.jsonl`, `metrics.json`, `stdout.log`, `stderr.log`, `cmd.sh` keep their names;
`run.json` → `run.source.json`; `artifacts/…` stays; every other file goes under `artifacts/`. Files
that keep their name are placed first; a later file whose destination is taken (`x.txt` next to
`artifacts/x.txt`, a file `ckpt` next to a folder `artifacts/ckpt/`, names that differ only in case
or Unicode normalisation, which collide on APFS / NTFS) goes to `artifacts/_renamed/<path>`
(`_renamed-2/` … if needed) with the warning `renamed:<new path>`.

**Environment lock.** `env_lock_fields` (`orange_core.experiments.importer`, using
`orange_core.compute.envlock`) adds what the imported files say to what `run.json` records; what
`run.json` says is never changed, and `run.source.json` stays byte for byte. If `run.json` already
names a lock — `env_lock_sha256` (even an invalid one, later dropped), an `env_lock` value Orange does
not understand (e.g. a plain string), an `env_lock` object without `sha256` but
with keys Orange does not know, or `spec.env_lock` — nothing is detected, and neither when `run.json` is
unreadable or not an object. An explicit `null` says nothing. If it names only
`env_lock_path`, the hash of exactly that file is filled in (a string that passes `check_relative_path`
and exists in the scan; any file name, no pinned check); a path that is not in the folder adds nothing.
Otherwise Orange looks at files directly in the folder, `env/`, `artifacts/`, `artifacts/env/` (in that
order): all files named in `LOCK_NAMES` (`uv.lock`, `pixi.lock`, `pylock.toml`, `poetry.lock`,
`pdm.lock`, `Pipfile.lock`, `conda-lock.yml` / `.yaml`, `Manifest.toml`, `renv.lock`); if there are
none, the `requirements.txt` files that pass `is_pinned_requirements` (every package pinned to an exact
`==` / `===` version, or `pkg @` an `http(s)://` URL or a `git+https://` / `git+http://` / `git+ssh://` URL
ending in `@<40 hex>` with an optional `#…` fragment, schemes case-insensitive; a branch, a relative path,
`file:` / `git+file:`, `-r` / `-c` / `-e`, `${NAME}` and every line Orange does not fully understand are not pinned; lines are split
and joined as pip does; a source option alone on its line, e.g. `--index-url URL`, is ignored; read at most 1 MiB,
UTF-8 with or without a BOM, larger or undecodable is not a lock).
`environment.yml` / `.yaml` are never detected — they need not pin anything; name them in `run.json`.
No candidate, or candidates with more than one distinct SHA-256, adds nothing (Orange does not guess;
the run lists the environment lock as missing). Otherwise the first candidate (folder order, then name)
is recorded as `env_lock_path` (relative to the run folder, e.g. `artifacts/uv.lock`) and
`env_lock_sha256`, with the information warning `env_lock_detected:<path>` (CLI dim, web run-import
warning).

**Start time.** `start_check` of `run.imported` (`experiments.model.check_start`) says what the start in `run.json` is worth:
`zoned` (Unix time, or a time with its zone), `no_zone` (read as UTC), `date_only` (no minutes), or `impossible` (before
2000, or start or end more than 10 minutes after the import, in whatever zone). Warnings: `time_without_zone`,
`start_without_time`, `start_too_early`, `start_after_import`. Runs of an older Orange have none. Only the experiment plan
uses it (`docs/dev/EVIDENCE.md`).

**Duplicates.** `content_sha256` = SHA-256 over the sorted (path, size, SHA-256) of the stored files.
An import whose fingerprint matches a run that is not void is refused with 409
`run.already_imported` (`details.run`, `details.experiment`), so a retry after a client timeout or a
second copy of the folder cannot add the same evidence twice; `allow_duplicate` (`orange run import
--allow-duplicate`) imports it anyway with the warning `duplicate_of:<run>`. A void run's files may
be imported again (that is how a void is undone). The import request has no read timeout in the
CLI (`orange_cli.sdk.IMPORT_TIMEOUT`): the server answers when the copy is done.

Path safety: absolute paths only; the folder may not contain the workspace or lie inside its
`.orange/`, `.orange-cache/` or `experiments/`; the walk does not follow links; a link that points
outside the folder aborts the import (`run.import_symlink_escape`); links inside it, special files
and `.git` / `__pycache__` are skipped with a warning. Each file is opened with `O_NOFOLLOW |
O_NONBLOCK` and must be the scanned file (same device and inode, regular, scanned size); at most the
scanned size is read and one more byte must not exist. A file swapped for a link or another file, or
still being written, aborts the import (`run.import_path_invalid`, reason `changed`); an unreadable
file or folder aborts it with reason `unreadable` (`details.path`). Writing into the workspace that
fails raises `run.import_storage_failed` (HTTP 507, reason `no_space` / `write_failed`). Limits
(`ImportLimits`): 10 000 files, 4 GiB in total, 1 GiB per artifact, 64 MiB per `run.json` / metrics
/ log file, 10 000 distinct metrics (`run.import_too_large`, HTTP 413). Invalid `run.json` values
are dropped with a warning (`invalid_field:<name>`), never trusted; the run is then `partial`.
Oversized values are cut or dropped the same way (`notes` cut at 20 000 characters with
`notes_truncated`, a `command` of more than 4096 arguments or 256 KiB dropped, at most 64 labels
with `labels_truncated`, JSON nested too deeply → `run_json_unreadable`), and a field that still
fails validation is dropped: no `run.json` content turns into an HTTP 500.

`experiments/*/runs/*/artifacts/` is git-ignored (the import adds the line to `.gitignore` if it is
missing; new workspaces have it): artifacts can be checkpoints of many GB. `run.json` lists each of
them with size and SHA-256, so they can be verified. `orange export` still includes them.

### Ledger (`results/ledger.jsonl`)

One JSON object per line (`schemas/compute/ledger-entry.schema.json`):

```json
{"schema_version": 1, "id": "led_01…", "run_id": "R0003", "experiment_id": "E0001", "point_id": "P0007",
 "import_id": "imp_01…", "name": "bleu", "value": 31.5, "unit": "BLEU", "split": "test", "seed": 7,
 "step": 200, "origin": "import",
 "source": {"file": "experiments/E0001-mt/runs/R0003/metrics.jsonl", "line": 2, "sha256": "…"},
 "imported_at": "2026-11-28T12:00:00Z"}
```

* append-only, written only by Orange code paths (this import now, analysis scripts later); the
  module has no function that edits or rewrites a line; appends happen under the workspace lock and
  are fsynced; a partial last line left by a crash is never glued to a new entry;
* one entry per (metric, split, seed): the `metrics.json` value if present, else the last value
  logged in `metrics.jsonl` (training curves stay in `metrics.jsonl`); NaN / infinite / boolean
  values are skipped;
* `seed` comes from the metric line; a value without one gets the run's seed when `run.json` names
  exactly one seed value (`seed: 3`, or `{"torch": 3, "numpy": 3}`); with several different seeds it
  stays empty;
* entries carry their run's `import_id`; readers (`ExperimentService.ledger`) drop entries whose
  run was never committed or whose `import_id` does not match.
* a file that is there but cannot be read (permissions, a folder in its place) → `run.ledger_unreadable` (HTTP 500).

### Marks

`for_paper`, `none`, `void`. `void` needs a reason (`run.void_reason_required`) and is final
(`run.void_final`); a void run can never be cited (`assert_citable` → `run.not_citable`;
`ledger(citable_only=True)` leaves its entries out). A run cannot be imported as void. Voiding a run used as experiment
evidence invalidates that evidence and updates the point's conclusion in the same transaction, from the web page, the
CLI and the Python service alike (`EVIDENCE.md`).

## 8. Self-hosted model servers (§5.9, §5.18)

A model server the user runs (vLLM, Ollama, LM Studio, SGLang on a lab or cloud machine) is a
provider with its own `base_url` and the user-set flag `self_hosted = true`:

```toml
[providers.lab]
kind = "local"                         # or "openai-compatible"
base_url = "http://gpu-box:8000/v1"
self_hosted = true
self_hosted_host = "gpu-box"           # written with the flag; the flag holds for this host only
key_ref = "lab"                        # optional: vLLM --api-key, stored in the keyring
```

One locality rule (`orange_core.models.presets.provider_locality`) serves routing
(`[privacy] local_models_only`), pricing and the data-flow display:

| `locality` | When | `local_models_only` | Shown as |
|---|---|---|---|
| `this_machine` | `kind = "local"` with no `base_url` or a loopback one (`localhost`, `127.0.0.0/8`, `::1`) | accepted | "This computer" |
| `own_server` | `self_hosted = true`, `self_hosted_host` = the host of `base_url`, not a cloud preset's host, and `https://` or `http://` to a private / LAN host | accepted | "Your server <host>" |
| `remote` | everything else | refused | region / "Server on the network (not marked as yours)" |

**The flag is bound to its host.** `orange provider add --self-hosted`, `orange provider
self-hosted` and the settings toggle write `self_hosted_host` together with the flag. If `base_url`
later points elsewhere (`PATCH /config`, a hand edit), the flag no longer counts: the provider is
`remote` and its status says `self_hosted_issue: "stale"` until the user confirms it again. A
hand-written config sets both keys; `self_hosted = true` without `self_hosted_host` is `stale`.
Other issues: `vendor_host` (a cloud preset's host) and `plain_http_public` (`http://` to a public
address: prompts would cross the internet unencrypted; use https, a VPN address or an SSH tunnel).
`self_hosted_refusal` refuses to set the flag in those cases (`models.self_hosted_invalid`, reasons
`no_base_url`, `kind`, `vendor_host`, `plain_http_public`). `ProviderStatus.can_self_host` is the
same rule for UIs (the web shows the toggle for preset-based providers such as vLLM too).
Private / LAN means loopback, private, link-local (Python's `ipaddress`, which also counts the
documentation ranges such as `203.0.113.0/24`), `.local` / `.internal` / `.lan` / `.home.arpa`, and
single-label names (`gpu-box`, e.g. a Tailscale MagicDNS short name).

**Refusals name the fix.** `models.local_only` carries `details.provider` and `details.hint`:
`self_hosted` when the provider is a server on the network that could be marked as the user's own,
`none` otherwise; the message then suggests `orange provider self-hosted <id>`.

**Behaviour change:** before this release a `kind = "local"` provider on a private-network address
(`10.x`, `192.168.x`, `gpu-box`, `*.local`) counted as local. It no longer does unless flagged: a
shared university endpoint is somebody else's server. `self_hosted` requires a `base_url`, is
refused for Gemini, cloud vendor hosts and public plain-http addresses (`models.self_hosted_invalid`),
and does not count at resolution time if a hand-edited config points it to such a host or to
another host than `self_hosted_host`. API keys still never travel over plain `http` to a public host
(`validate_base_url`).

SSH port forwarding is the recommended way to reach a server that is not exposed:
`ssh -N -L 8000:localhost:8000 alice@gpu-box` and `base_url = "http://127.0.0.1:8000/v1"`. That URL
is loopback, so it counts as `this_machine`; Orange cannot see what the tunnel leads to.

## 9. Schemas

`uv run python scripts/export_schemas.py` writes `schemas/compute/{run,run-spec,ledger-entry}.schema.json` (and the
reproduction package's `schemas/repro/manifest.schema.json`, §12)
from the Pydantic models; `--check` fails when they are stale
(`packages/orange-core/tests/compute/test_local_registry_schemas.py` runs it).

## 10. REST

| Method & path | Purpose |
|---|---|
| GET `/compute/backends?workspace=` | `{items: [local, …servers], kinds, default?}` |
| PUT `/compute/backends/{id}` | create / replace (`replace: false` → 409 `compute.backend_exists`); unknown fields → 422 |
| DELETE `/compute/backends/{id}` | 204; `local` → 422 `compute.builtin_backend` |
| POST `/compute/backends/{id}/test` | `CheckReport` (problems are `ok: false`, not HTTP errors); up to `check_time_limit` (≤ 620 s) |
| PUT `/workspaces/{ws}/compute/default` | `{backend}` → `{default}` (`[executors] default`) |
| GET `/workspaces/{ws}/experiments` | experiments with run counts |
| GET `/workspaces/{ws}/runs?experiment=&point=&mark=` | run summaries (newest first), each with `cost` when the import recorded one; a filter that is not an id → 404 (`experiment.not_found` / `experiment.point_not_found`) |
| GET `/workspaces/{ws}/runs/{rid}` | summary + `record` (run.json) + `ledger` + `data_manifest` `{recorded, current, status}` (§11) |
| GET `/workspaces/{ws}/runs/{rid}/curves?metric=` | metric curves of the run's own `metrics.jsonl` (read-only; §10.1); `metric` optional, repeatable |
| GET `/workspaces/{ws}/ledger?experiment=&point=&run=&metric=&citable=&mark=&limit=&offset=` | the evidence ledger oldest first (`ExperimentService.ledger_view`): `{items: [entry + citable, mark, experiment_id, point_id], total}`; `limit` default 200, max 2 000; `mark` (`for_paper`/`none`/`void`) only entries of runs with that mark |
| POST `/workspaces/{ws}/runs:import` | `{path, experiment?, title?, point?, backend?, labels?, mark?, mark_reason?, allow_duplicate?}` → 201; `point` without `experiment` and `title` uses the experiment of its locked experiment plan, and `plan` in the answer says how far that plan is; same files again → 409 `run.already_imported`; warning `data_manifest_differs` (§11) |
| POST `/workspaces/{ws}/runs/{rid}/mark` | `{mark, reason?, revision?}` (stale `revision` → 409 `conflict`) |
| POST `/providers` `{…, self_hosted}`, PUT `/providers/{id}/self_hosted` | the self-hosted flag |
| `…/datasets`, `…/datasets:import`, `…/datasets/{did}`, `…/datasets/{did}/rehash`, `…/data/manifest`, `…/data/manifest:check` | the dataset registry (§11) |
| `…/figures`, `…/charts`, `…/tables` | figures and tables from the ledger (`docs/dev/WRITING.md` §7) |
| POST `…/repro`, GET `…/repro/{name}` | reproduction packages (§12) |

### 10.1 Metric curves (`orange_core.experiments.curves`, `ExperimentService.curves`)

`GET …/runs/{rid}/curves` reads **only** the run's own `metrics.jsonl` (the copy made at import, kept at
the run root by `destination_name`) — never the source folder, never another run's files. It is a
read-only view: it appends no event and writes no file, and works in a read-only workspace. The file is
opened like the importer opens its files (`O_NOFOLLOW`, regular-file check via `fstat`, real path inside
the run directory); a symlink or a special file planted after the import is treated as *absent*
(`series: []`, `source: null`), never followed.

Each line is interpreted exactly like the import (`metrics_of_line`, shared with `parse_metrics`): the
`{"name", "value", …}` row form and the wide form, with `split` / `seed` / `unit` / `step` and the run's
single seed (`single_seed` of the record) as the default. One series per `(name, split, seed)`; `x` is
`"step"` when every point of the series logged one (points sorted by step, stable), else `"index"` (the
1-based position). Non-finite values are skipped as at import. Limits: bytes ≤
`ImportLimits.max_meta_file_bytes` (a bigger file is read up to the limit, `truncated`), lines ≤
`max_metric_lines`, ≤ 100 series (first seen, then `truncated`), ≤ 2 000 points per series (first and last
kept, the rest downsampled into min/max buckets so spikes survive, `downsampled`). Two passes over the
file keep at most the cap per series in memory. `source.sha256` is the ledger's hash of the file when an
entry names it, else computed while reading. A void run can be viewed — void only forbids citing.

**Cost in summaries.** `run.imported` carries `cost: {amount?, currency?, gpu_hours?}` from the record
(omitted when absent / empty), and the projection reads it tolerantly (a missing key, a non-dict or an
invalid value → `None`, never dropping the run). Runs imported **before** this change have no cost in
their summary; their `run.json` still has it, and the run page shows the record's cost.

## 11. Datasets (`orange_core.datasets`, plan §5.10 "数据集登记", §5.1 `data/`)

The workspace keeps its data in `data/raw/` (as received: read-only), `data/processed/` (derived) and two
generated files, `data/MANIFEST.sha256` and `data/DATASHEET.md`. Slice `datasets`:

```
dataset.created   subject=D0001  {display_id, slug, name, kind: raw|processed, path, source, license, version,
                                  description, citation, files, bytes, sha256, imported, original_name}
dataset.updated   subject=D0001  {changed: {name?, source?, license?, version?, description?, citation?}}
dataset.rehashed  subject=D0001  {sha256, files, bytes, previous}
dataset.removed   subject=D0001  {path}            (unregistered; the files stay)
```

`D` ids come from the foundation counters (`dataset.created` is a `*.created` event). A dataset's
`sha256` is a fingerprint: SHA-256 over the sorted (path, size, SHA-256) of its files, like a run's
`content_sha256`. `license` is free text (an SPDX id recommended); empty, `unknown`, `NOASSERTION` …
make `license_known` false, which the CLI and the web show as "licence unknown". `source` is text (a URL,
a DOI, "lab instrument …"): Orange never fetches it. Every `dataset.*` event triggers a git snapshot.

**Import** (`DatasetService.import_dataset`, `POST …/datasets:import`, `orange data import`): an absolute
local file or folder (or `~…`) is copied into `data/<kind>/<slug>/` (a single file keeps its name inside
that folder; the slug comes from the name, `-2`, `-3` … when taken; a CJK name gives `dataset`). The
same path rules as a run import: the source may not contain the workspace or lie inside its internal
folders; the walk does not follow links; a link that leaves the source aborts the import
(`data.import_symlink_escape`), links inside it, special files and `.git` / `__pycache__` are skipped
with a warning; so are hidden files and folders (`.gitattributes`, `.zenodo.json`, `.cache/`: warning
`hidden_skipped:<path>`, a hidden folder is not entered), because the fingerprint, the status and the manifest
never count hidden names — one rule, so a dataset is `ok` right after its import (a folder holding only hidden
files → `data.path_invalid` reason `empty`); each file is opened with `O_NOFOLLOW | O_NONBLOCK` and must still be the scanned file
(`data.path_invalid`, reason `changed`). Limits (`DataImportLimits`): 100 000 files, 64 GiB, plus 256 MiB
that must stay free (`data.import_too_large`, 413; the free space is checked before copying). The copy goes
into a hidden staging folder inside `data/` (same file system: the final step is a rename) while hashing,
outside the workspace lock; then one transaction allocates the id, renames the folder into place, commits
`dataset.created` and regenerates the manifest and the datasheet. A failure removes what was copied
(`data.storage_failed`, 507, for a full disk). The files of a `raw` dataset are made read-only (write bits
removed; folders stay writable so git, rollback and the next import keep working). The CLI and the web send
the request without a read timeout: the server answers when the copy is done.

**Register** (`register`, `POST …/datasets`, `orange data register`): a file or folder already under
`data/raw/` or `data/processed/` (workspace-relative; a path that is or passes a link below `data/` →
`data.path_invalid` reason `link`; overlapping a registered dataset → 409 `data.already_registered`). It is hashed, committed with
`imported: false`, and a `raw` one made read-only.

**Edits.** `update` (`PATCH`, `orange data edit`) changes the metadata (`revision` checked, stale → 409
`conflict`); `rehash` hashes the files again after processed data changed (`dataset.rehashed` only when the
fingerprint changed); `remove` unregisters (the files stay). `status` of a dataset: `ok`, `changed` (its files
no longer give the registered fingerprint: a file's size, modification time or inode changed since it was
hashed, or the file count or total size differs), `unchecked` (a file was never hashed on this computer — the
workspace was copied here or the cache deleted — and nothing is known to have changed) or `missing`. A status
**reads no data file**: `GET …/datasets` and `GET …/data/manifest` are reads, and hashing files the cache does
not know could mean reading tens of GB inside a request (and a client timeout). `rehash` and the check below
read them.

**`data/` linked to another disk.** `data/` itself may be a symbolic link (a data folder on another disk is the
user's choice); every dataset path is resolved below the real `data/` folder (`data_root`), so statuses, hash-cache
keys (always the path relative to `data/`, e.g. `raw/<slug>/README.txt`), registration, rehash, the manifest and
the reproduction package work through it. `raw/`, `processed/` and everything below must not be links.

**Manifest.** `data/MANIFEST.sha256` is in `sha256sum` format: one `<hex>  <path relative to data/>` line per
regular file below `data/`, sorted, LF endings, so `cd data && sha256sum -c MANIFEST.sha256` checks it without
Orange. Left out: the manifest and the datasheet themselves, hidden files and folders (`.DS_Store`, the staging
folders), links (never followed; listed in the status) and names a manifest line cannot carry. A hash cache
(`<cache>/data-hashes.json`, keyed by path, size, mtime and inode; rebuildable) avoids reading unchanged files.
`GET …/data/manifest` reports `{exists, sha256, files, files_on_disk, bytes_on_disk, stale, added, changed,
removed, unchecked (≤ 50 each), counts, links, unsafe_names}` without reading any file: `changed` comes from stat
against the cache; a listed file the cache never saw is `unchecked` (neither changed nor making the manifest
`stale`). `POST …/data/manifest:check` (`orange data manifest --check`, the web's "Check files") hashes every file
the cache cannot vouch for, fills the cache and returns the status; it writes neither the manifest nor any
workspace state (so no lock, and it works in a read-only workspace) and costs one read of each such file — after
copying a project with tens of GB of data, minutes. Clients send it without a read timeout. The manifest is
regenerated after every import, registration and rehash (they hash files anyway) and with `POST …/data/manifest`
(`orange data manifest --refresh`); a metadata edit or an unregistration changes no file and rewrites only the
datasheet (naming the current manifest), so it reads no data file under the workspace lock. A manifest that
cannot be written after a committed change is the warning `manifest_not_written`, not a failure.

**Datasheet.** `data/DATASHEET.md` is a generated view in the workspace's UI language: one section per dataset
(name, id, kind, path, source, licence, version, citation, description, files, size, SHA-256, registered date)
and the manifest's SHA-256. Its first line says it is generated; hand edits are overwritten (edit with
`orange data edit` or the web page).

**Git.** `data/raw/`, `data/processed/` and `data/.orange-staging-*/` are git-ignored (new workspaces; an
existing workspace gets the lines before its first import or registration copies or hashes anything): data can
be many GB and the workspace is committed after every change. `MANIFEST.sha256` and `DATASHEET.md` stay tracked:
the history keeps the integrity record of what the data were. `orange export` still includes `data/` (not
`data/.orange-staging-*/`); the backups Orange makes itself (before an update or a migration,
`migrations.backup_workspace`) leave `data/raw/`, `data/processed/`, `results/repro/` and `papers/packs/` out
(`archive.BACKUP_EXCLUDED_PATTERNS`, listed in the archive manifest's `excluded`).

**Runs and data.** A run records the SHA-256 of the manifest it used as `provenance.data_manifest_sha256`
(`run.json`). `GET …/runs/{rid}` returns `data_manifest: {recorded, current, status}` with `status` `match`,
`differs`, `not_recorded` (the run has none) or `no_manifest` (the workspace has none); `orange run show` prints
it. An import of a run whose recorded hash differs from the current manifest succeeds with the warning
`data_manifest_differs`; `GET …/datasets` lists those runs as `runs_data_differs`.

## 12. Reproduction packages (`orange_core.repro`, plan §5.10 "导出复现包")

`orange repro export --paper W1 | --run R… [--out PATH] [--zip] [--no-code] [--no-plan]` (`POST …/repro`, the web's
Data & figures page and the paper page) writes, for one paper or for chosen runs, what someone needs to
reproduce the results. Default destination `results/repro/` (git-ignored; derived data), as a zip by default
(`GET …/repro/{name}` downloads it); `out` is an absolute folder or file. The writer is the writing package's
(`papers/pack.py`: assembled under a temporary name, renamed when complete, never overwrites → 409
`repro.destination_exists`).

**Scope.** A paper: the runs and ledger entries behind the `\ov` / `\ovn` keys its sections use
(`lint-numbers` → the paper's values), plus the runs and entries named by the provenance of the figures and
tables the paper includes (the sanitizer's graphics and inputs), plus explicit runs. Runs: those runs. A void
run is never included (named explicitly → 409 `run.not_citable`; behind a paper → listed as excluded). Nothing
selected → 422 `repro.nothing_to_export`.

**Contents** (`<name>/`):

* `README.md` — what is inside and, per run, the command, the code commit and its dirty state, the environment
  lock (the included file and its status: `match`, `differs`, `missing`, `not_recorded`, or `unchecked` when a
  file was included without a recorded hash), the experiment plan (its file, whether the run recorded its hash, which
  version was in force when the run started, and whether the user left the run out), the versions of the plans with their
  dates, the data manifest, seeds and artifacts, with honesty notes (partial provenance, data that changed since the run,
  files that changed since the import, code snapshots that could not be made). Catalog strings in the workspace's agent language.
* `manifest.json` — `schemas/repro/manifest.schema.json` (`ReproManifest`): scope, per run its provenance,
  `data_manifest` (`match|differs|not_recorded|no_manifest`), `env_lock`
  (`match|differs|missing|not_recorded`) and `env_lock_file` (the included lock's package path, optional),
  `contract` (`match|differs|missing|not_recorded|excluded`: the recorded hash beside every version of the plan; absent
  without a plan and a hash), `contract_file` (the plan's path in the package, optional), `plan_at_start` (the versions
  that may have been in force at the start by `plans.rules.PlanCheck.in_force`; 0: none yet; optional) and
  `plan_left_out` (optional), code (`commit`, `dirty`, `snapshot`: `included|no_repo|missing_commit|
  too_large|excluded|failed|not_recorded`), `files_changed`, artifacts (path, size, SHA-256); the paper's values
  (key, entry, run), figures, tables, the number of datasets, the paper's last build (engine, image digest,
  `sources_sha256`, PDF SHA-256), what was left out and why, and the SHA-256 of every file.
* `CHECKSUMS.sha256` — `sha256sum -c` format over every other file.
* `runs/<R>/` — `run.json` byte for byte, `run.source.json`, `cmd.sh`, `metrics.json(l)`, `stdout.log`,
  `stderr.log` when present, and the run's `ledger.jsonl`. **No `artifacts/`** (listed with size and SHA-256 so
  they can be verified). A file whose hash no longer matches `run.json` is copied and flagged (`files_changed`).
  The copied `run.json` stays byte for byte and may still list `contract_sha256` in `missing_provenance` (an
  older import); `manifest.json`, `README.md` and the writing package's `evidence/runs.json` show the corrected
  list (`current_provenance`, §3) — nothing is rewritten.
* `experiments/<E>/` — the experiment plans of the runs' research points, unless `--no-plan` / `include_plan: false` (they
  hold the hypothesis, notes and budget): `contract.yaml` (the version in force) and `contract-v<n>.yaml` (each earlier
  one), in the folder of the plan's experiment, which may hold none of the runs. The text comes from the log; the files in
  the project may be edited or old. Listed in `plans` of the manifest. A `contract.yaml` that is no plan of Orange goes in
  for the runs of its experiment when their point has no plan, or when a run recorded its hash, and is named as such;
  `configs/**` (≤ 500 files, 20 MiB), the experiment's own `env/uv.lock` /
  `env/pixi.lock` / `pixi.lock` (copied **before** the runs, so a run whose lock is the experiment's points at
  this copy), and,
  when `experiments/<E>/code/` is a git repository that has the run's commit, `code-<commit12>.tar` unless
  `--no-code` (≤ 200 MiB of file contents, checked from `git ls-tree -l` before any file is read; made once per
  experiment and commit, however many runs share it). **Not `git archive`**: it converts files as a checkout
  does, which runs the smudge filter (`filter.<name>.smudge`) a `.gitattributes` names — a command taken from
  the code repository's own `.git/config` (verified: a filter command runs during `git archive`). Orange reads
  the commit's tree and blobs with plumbing that converts nothing (`git ls-tree -r -z -l --full-tree`, `git
  cat-file --batch` without `--filters`; clean environment, hooks and fsmonitor off) and writes the tar itself:
  the files exactly as stored in git (an LFS pointer stays a pointer; `export-ignore` / `export-subst` do not
  apply), sorted by path, mtime = the commit's committer time, uid / gid 0 without names, mode 0644 / 0755
  from git, symbolic links as links; submodules and paths with `.` / `..` / `.git` parts are left out. The
  same commit gives the same bytes. The commit must be a hex id (as `run.json` validates).
* `env/<sha12>/` — the environment lock included for a run (`_Builder.find_env_lock`, `finalize_locks`), stored once per SHA-256
  (`env/<first 12 hex>/<file name>`); a lock several runs share is one file, and a run whose lock is the
  experiment's own points at `experiments/<E>/…` instead. Candidates, in order without repeats: at
  `env_lock_path` (when it passes `check_relative_path`) the run folder, the imported `artifacts/` name
  (`destination_name`), the experiment folder and the workspace root; then, when `env_lock_sha256` is recorded,
  the run's `files` with that hash (sorted by path). Each is read with the usual no-link, inside-workspace,
  ≤ 5 MiB check (`_hash_copy`); a reason other than `missing` (`link`, `outside_workspace`, `too_large`,
  `unreadable`, `not_a_file`) is a problem, as is a resolved path under `.orange/`, `data/`, `references/pdf|parsed`
  or a `.git/` (`script_not_shared` → `not_shared`; letter case and Unicode look-alikes do not matter, and a folder
  that `data/` or another private folder links to is private under its own name too). A file is never included when
  any part of its path inside the workspace starts with `.`, whatever its hash (`hidden_file`; `.env`, `.aws/` hold
  secrets). Both rules hold for everything the path passes, link by link, and for the experiment's own locks. A hard
  link is never packed (`link`): the same file may be a data file or lie outside the workspace. A file that is not the
  run's own must have a name locks go by (`looks_like_env_lock`: the known names, `*.lock`, `*.freeze`, `*-lock.txt`,
  `requirements*.txt`, `environment*.yml` …), whatever its hash, else it is `not_a_lock`: `run.json` may come from
  anyone and must not be able to name `keys/credentials` or a data file. A path `check_relative_path` refuses is a
  problem `runs/<R>: <path>` (control characters and backticks replaced by `?`, cut to 200 characters):
  `outside_workspace` when it is absolute, starts with `~`, a backslash or a drive letter, or has a `..` part, else
  `unreadable`.
  A readable lock whose hash equals the recorded one is `match`. Without a match among the
  candidates, the lock found for another run or an experiment's own lock with the recorded hash is `match` too.
  This is decided once all runs are known, so the order of the runs does not matter. Otherwise the first readable candidate that has a known
  lock name (`is_env_lock_name`) or is a file of the run itself is included: `differs` when a hash was
  recorded, else `not_recorded` (included but unchecked). Nothing to include: `missing`, and
  only the **first** problem of the run is listed in `excluded`.
* `data/` — `MANIFEST.sha256`, `DATASHEET.md` and `datasets.json` (the registry). **Never the data files**
  (licences, size): the manifest says which files a run needs.
* `paper/` (paper scope) — `paper.toml`, `values.json`, `orange-values.tex`, `build.json`.
* `figures/`, `tables/` — the figures and tables the paper includes with their provenance, an Orange chart's
  spec and SVG, and the plotting script when the provenance names a workspace file (`figures/scripts/<path>`).

Never included: third-party PDFs, `references/pdf|parsed`, `.orange-cache`, `.orange`, `.git`, secrets. A figure's
script in one of these folders or under `data/` (`papers.figures.script_not_shared`) is refused when the figure is
registered (`results.invalid`, reason `not_shared`) and, when a provenance file names one anyway, left out with
reason `not_shared`. Every
file is read without following links and must lie inside the workspace (else it is listed in `excluded` with the
reason; `data/MANIFEST.sha256` and `DATASHEET.md` must lie inside the real `data/` folder, which may be a link to
another disk). The README gives each reason in the workspace's language (`repro.readme.reason_<code>`).
Warnings (`provenance_partial`, `data_manifest_differs`, `files_changed`, `env_lock_differs` (detail: the
included lock's package path), `env_lock_missing`, `code_<snapshot>`, `file_excluded`) are returned with the
result and printed by the CLI; the web builds the message key from the code.

**Memory.** The export is a stream: gathering keeps only each member's source (a path to copy, a generator for
generated text, a code snapshot written to a temporary tar file), its size and its SHA-256 — never its bytes.
The manifest and `CHECKSUMS.sha256` are computed from those hashes, then every member is written one at a time
through a bounded buffer (1 MiB), so peak memory does not grow with the package size; the per-file limits above
still apply (run files ≤ 50 MiB each, code ≤ 200 MiB per commit, figures ≤ 100 MiB). A zip is written straight
into its temporary file, not built in a second buffer; a commit shared by several runs is snapshotted once, and
each blob streams from `git cat-file --batch` straight into the tar (a blob shared by several paths is re-read
from the object database rather than buffered). A file that changes between gathering and writing is refused
(`repro.write_failed`), so the written package always matches its checksums. `build_repro` still materialises
the whole package in memory for callers that need the in-memory view (a preview, tests); the export path does
not use it for file contents.

## 13. What an executor will add

`submit` builds the per-backend command from a `RunSpec` (local: uv/pixi in a sandbox; SSH: rsync of
`code/` at a commit + `env/` lock, remote `uv sync --frozen`, the run under a process supervisor),
`status` / `logs` / `fetch` poll and copy `runs/R…/` back, and the run is recorded through new
`run.*` events with `origin = "executor"` and a `trace_id`. `RunSpec`, `run.json`, the ledger and
the marks stay as they are.
