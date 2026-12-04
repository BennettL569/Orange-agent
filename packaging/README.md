# Packaging and installation (plan §5.16)

This folder holds the installer and the release checks. The release build itself is
`scripts/build_release.sh`.

| File | Purpose |
|---|---|
| `install.sh` | One-line installer for users (POSIX `sh`, shellcheck-clean) |
| `smoke_test.sh` | Installs built wheels as a uv tool in a throw-away sandbox and runs a demo-mode session |
| `install_test.sh` | The M0 P1-7 installation test: runs `install.sh` as a new user (fresh home under a Chinese path with a space), times it, measures the installed size (§6) |
| `measure_install.py` | Installed-size report used by `install_test.sh` (stdlib only) |
| `verify_wheels.py` | Checks the contents of the five wheels (called by `build_release.sh`) |

## 1. What a release is

`scripts/build_release.sh` writes to `dist/` (git-ignored):

```
orange_core-0.1.0-py3-none-any.whl          domain layer + bundled content (orange_core/_content/**)
orange_capabilities-0.1.0-py3-none-any.whl
orange_runtime-0.1.0-py3-none-any.whl
orange_server-0.1.0-py3-none-any.whl        server + built web UI (orange_server/static/**)
orange_cli-0.1.0-py3-none-any.whl           the `orange` command
constraints.txt                             every third-party package pinned to its uv.lock version
SHA256SUMS                                  checksums of the six files above
```

The steps are:

1. `uv lock --check`: the lock file matches the pyproject files.
2. `scripts/build_web.sh`: `pnpm install --frozen-lockfile` and `vite build`, then copies
   `web/app/dist/` to `packages/orange-server/src/orange_server/static/`. It refuses a build that
   contains the in-browser mock backend. Skip this step with `--skip-web` to reuse an existing build.
3. `uv build --all-packages --wheel --out-dir dist`.
4. `uv export --frozen --no-dev --all-packages --no-emit-workspace --no-hashes` creates `constraints.txt`.
5. `packaging/verify_wheels.py dist` checks that:
   * there is one wheel per package and all versions match the pyproject files;
   * every file under `content/{prompts,locales,kb-venues,catalog,skills,templates}` is in
     `orange_core/_content/`, including the `en` and `zh-CN` locales;
   * `orange_server/static/index.html` and `static/assets/*.js` are present and the mock backend is not;
   * the console script is `orange = orange_cli.main:app`;
   * no wheel contains `__pycache__`, `*.pyc`, tests or `.DS_Store`.
6. `SHA256SUMS` is written.
7. With `--smoke`, `packaging/smoke_test.sh dist` runs (see §5).

Versions: all five `packages/*/pyproject.toml` carry the same version (0.1.0), and
`verify_wheels.py` fails if they don't. To make a release, bump the five versions, add a
`CHANGELOG.md` entry, run `scripts/build_release.sh --smoke`, tag `vX.Y.Z` and attach every file in
`dist/` to the GitHub release (`gh release create vX.Y.Z dist/*`).

## 2. Decisions

### 2.1 The web UI ships inside the orange-server wheel and is not committed to git

Users get a working web board without Node (plan §5.16) because the built UI goes into the wheel:
hatchling includes every file under `src/orange_server/`, including the `static/` folder filled by
`build_web.sh`. `verify_wheels.py` checks that `index.html` is present.

The built files (about 1.4 MB, content-hashed names) are **not committed**. Committing them
would make `git+…` installs include the UI, but:

* every web change would also need a rebuild and a commit of minified bundles;
* a stale bundle in git would pair an old UI with a newer API, which goes wrong without any warning;
* there would be noisy diffs and a growing history.

Release wheels avoid all of this, and `install.sh` installs them by default. So:

| Install path | Web UI included? |
|---|---|
| Release wheels (`install.sh`, default or `--source <dist dir or URL>`) | yes |
| Local checkout through `install.sh --source <checkout>` | only if `scripts/build_web.sh` was run in that checkout |
| `uv tool install git+…#subdirectory=packages/orange-cli` | no; `orange web` shows a "web UI not built" page. CLI and API work fully |

Recommended hardening (optional; it needs edits to files the integrator does not own). Stop the
build output from being committed by accident while keeping it in the wheel:

```gitignore
# .gitignore
packages/orange-server/src/orange_server/static/*
!packages/orange-server/src/orange_server/static/.gitkeep
```

```toml
# packages/orange-server/pyproject.toml — hatchling skips git-ignored files, so list them as artifacts
[tool.hatch.build.targets.wheel]
packages = ["src/orange_server"]
artifacts = ["src/orange_server/static/**"]
```

Make both changes together: the `.gitignore` lines alone would drop the UI from the wheel, and
`verify_wheels.py` would then fail the release.

### 2.2 Bundled content: wheels only, no sdists

`packages/orange-core/pyproject.toml` force-includes `../../content` as `orange_core/_content`.
`orange_core.resources.content_root()` looks there first, so an installed Orange never depends
on a checkout. The `smoke_test.sh` check runs from a folder outside the repository and asserts that
the content root is inside the tool environment.

The force-include path sits outside the package folder, so **an sdist of orange-core cannot be
turned back into a wheel**: `uv build` (sdist, then wheel) fails with
`FileNotFoundError: Forced include not found: …/content`. The release build therefore makes
wheels only (`--wheel`). uv builds git and path sources straight from the source tree, so those
installs are not affected. If sdists are ever needed (for example for PyPI), replace the
force-include with a hatch build hook. This is a pyproject change (not made, report only):

```toml
# packages/orange-core/pyproject.toml
[tool.hatch.build.targets.wheel.hooks.custom]          # hatch_build.py next to pyproject.toml
[tool.hatch.build.targets.sdist.force-include]
"../../content" = "content"
# and remove [tool.hatch.build.targets.wheel.force-include]
```

with a `packages/orange-core/hatch_build.py` whose `initialize()` adds
`build_data["force_include"][<content dir>] = "orange_core/_content"`. It should use `../../content`
when that exists (checkout or git build) and `./content` otherwise (unpacked sdist).

### 2.3 Dependency pins: constraints from uv.lock

`uv tool install` does not read `uv.lock`. Left alone, it resolves the newest releases. A test
install from git on 2026-11-27 picked httpx 0.29.0, anthropic 2.14.0 and packages only 2 days old,
which breaks the 7-day rule of §5.16. So:

* **wheels**: `constraints.txt` (exported from `uv.lock`) is passed with `-c`. The tool receipt stores the
  constraints, so a later `uv tool upgrade orange-cli` stays on the same pins.
* **git sources**: no lock is available before the build, so `install.sh` passes
  `--exclude-newer 2026-11-20T00:00:00Z`. That is the same date as `[tool.uv] exclude-newer` in the
  root `pyproject.toml`, and it resolved exactly the `uv.lock` versions (checked with `uv pip list`).
  Update `ORANGE_EXCLUDE_NEWER` in `install.sh` whenever that date changes.

### 2.4 The Orange wheels are installed by path

`orange-cli` depends on `orange-core`, `orange-server` and the others without version pins. If the
wheels were offered through `--find-links` next to PyPI, someone who registered `orange-core` on PyPI
with a higher version could take over the install (dependency confusion). None of the five names
exists on PyPI today. The installer therefore passes the wheels as paths
(`uv tool install … --with dist/orange_core-….whl … dist/orange_cli-….whl`), and uv never looks
these names up on an index. The wheels are copied to `~/.orange/runtime/wheels/<version>/`, so the
paths recorded in the tool receipt stay valid.

### 2.5 git installs and workspace dependencies

Verified with uv 0.10.9 and 0.13.9 against a local git copy of the repository:

```sh
uv tool install --python 3.12 --exclude-newer 2026-11-20T00:00:00Z \
  "git+https://github.com/BennettL569/Orange-agent@v0.1.0#subdirectory=packages/orange-cli"
```

uv finds the workspace root of the checkout, applies its `[tool.uv.sources] … { workspace = true }`
and installs all five packages from the same commit (`direct_url.json` shows the same commit id for
each). Content is bundled because the wheels are built from the source tree. The web UI is not
included (§2.1). While the repository is private, git needs credentials (a git credential helper or
SSH: `git+ssh://git@github.com/BennettL569/Orange-agent@v0.1.0#subdirectory=packages/orange-cli`).

Avoid `uv tool install ./packages/orange-cli` from a checkout: uv installs the workspace siblings
**editable** (they point into the checkout), so the tool breaks when the checkout moves or changes.
`install.sh --source <checkout>` builds real wheels instead.

## 3. `install.sh`

```sh
sh packaging/install.sh                                   # GitHub release v0.1.0 (default)
sh packaging/install.sh --source dist                     # wheels built locally
sh packaging/install.sh --source ~/src/Orange-agent       # build from a checkout (uv only, no Node)
sh packaging/install.sh --source "git+ssh://git@github.com/BennettL569/Orange-agent@v0.1.0"
curl -LsSf <host>/install.sh | sh -s -- --source <SOURCE>
```

| Option / variable | Meaning |
|---|---|
| `--source` / `ORANGE_SOURCE` | release URL folder, local `dist/` folder, checkout, or `git+…` URL |
| `--version` / `ORANGE_VERSION` | release version for the default source (0.1.0) |
| `--python` / `ORANGE_PYTHON` | Python for the tool environment (3.12; uv downloads it if needed) |
| `--force` | reinstall or upgrade an existing installation (otherwise left alone) |
| `--lang en\|zh` / `ORANGE_INSTALL_LANG` | language of the messages (default: from `LANG`) |
| `--dry-run` | print the commands without downloading or installing |
| `--mirror cn` / `ORANGE_MIRROR=cn` | the mainland-China preset below (PyPI, Python builds, uv) |
| `--mirror none` / `ORANGE_MIRROR=none` | no preset, and do not reuse the remembered mirror settings |
| `--pypi-mirror URL` / `ORANGE_PYPI_MIRROR` | PyPI "simple" index; uv's own `UV_DEFAULT_INDEX` / `UV_INDEX_URL` count too. The installer passes it to uv as `UV_DEFAULT_INDEX` (and unsets `UV_INDEX_URL`: uv refuses both) |
| `--python-mirror URL` / `ORANGE_PYTHON_MIRROR` | python-build-standalone mirror; `UV_PYTHON_INSTALL_MIRROR` counts too |
| `--uv-mirror URL\|pypi` / `ORANGE_UV_DOWNLOAD_URL` | mirror of `https://github.com/astral-sh/uv/releases/download`, or `pypi`: the uv wheel from the PyPI index |
| `ORANGE_UV` | use this uv binary |
| `ORANGE_UV_VERSION` (0.13.9), `ORANGE_UV_MIN` (0.8.0) | pinned uv to download / oldest uv on `PATH` that is used |
| `UV_TOOL_DIR`, `UV_TOOL_BIN_DIR` | where uv puts tool environments and the `orange` executable |

What it does:

1. Creates `~/.orange` with mode 0700 if it is missing, and makes an existing one private (plan §5.17;
   the previous installer created it with the umask's 0755 through `mkdir -p runtime/bin`, and
   `orange doctor` warned about it).
2. Uses `uv` from `PATH` if it is at least 0.8.0. Otherwise it downloads uv 0.13.9 (the CI pin) and
   puts it in `~/.orange/runtime/bin/`. Nothing else on the system is touched, and shell profiles are
   not edited.
3. Installs `orange-cli` as a uv tool with Python 3.12 and the pins of §2.3. For release sources it
   checks every file against `SHA256SUMS` first.
4. Writes `~/.orange/runtime/install.toml` (§3.1) after a successful installation.
5. Prints the next steps in English or Chinese, including the `PATH` line if `uv tool dir --bin`
   is not on `PATH`.

Every variable in a message is written `${name}`: in a UTF-8 locale bash (macOS `/bin/sh`) read the
full-width "（" after `$ORANGE_UV_VERSION` as part of the name, and `set -u` stopped the old installer
for every user with Chinese messages (`ORANGE_UV_VERSION�: unbound variable`, found by
`install_test.sh` on 2026-11-28). `test_install_script.py` keeps this fixed.

### 3.1 Mirrors

`--mirror cn` fills in whatever the run does not set itself (each URL fetched on 2026-11-28; the same
values are `orange_core.mirrors.PRESETS["cn"]`, and a test keeps the two in step):

| Download | Mirror | Why this one |
|---|---|---|
| PyPI | `https://pypi.tuna.tsinghua.edu.cn/simple` (Tsinghua TUNA) | the usual choice; on 2026-11-28 a macOS arm64 install got all 84 packages from it, and every pin that applies to Linux x86_64 / Python 3.12 (81) resolved to a wheel there (`uv pip compile --no-build --python-platform x86_64-manylinux_2_28`). `https://mirrors.aliyun.com/pypi/simple/` is a good alternative (`--pypi-mirror`) |
| Python builds | `https://registry.npmmirror.com/-/binary/python-build-standalone` | holds the `20261110` builds uv 0.13.9 installs (all macOS and Linux targets) in GitHub's layout, which is what `UV_PYTHON_INSTALL_MIRROR` needs |
| uv | `pypi`: the uv wheel from the PyPI mirror | no mainland mirror keeps the pinned uv release in GitHub's layout (USTC's `github-release/astral-sh/uv/` only has the newest release) |

Integrity is the same with and without mirrors:

* **uv**: the sha256 of the pinned uv 0.13.9 is in the script for the six targets, both for the GitHub
  tarballs and for the PyPI wheels (from the GitHub release asset digests and PyPI, 2026-11-28). A
  download from any mirror must match. Another `ORANGE_UV_VERSION` falls back to the release's
  published `.sha256`; `--uv-mirror pypi` refuses it. The wheel is unpacked with `unzip` or `python3`
  (fresh Ubuntu has no `unzip`).
* **Python**: uv checks the interpreter download against the hashes compiled into uv, whatever
  `UV_PYTHON_INSTALL_MIRROR` says (verified: a bogus mirror makes uv request
  `<mirror>/20261110/cpython-3.12.16+20261110-…`).
* **Orange wheels**: `SHA256SUMS`, as before; they never come from a package index (§2.4).
* **Third-party packages**: versions are pinned by `constraints.txt`, hashes are **not** checked.
  `uv tool install` ignores `--hash` entries in both `-c` and `--with-requirements` files (tested with
  uv 0.13.9 and a wrong hash on 2026-11-28: it installed anyway, also with a cold cache). A mirror is
  therefore trusted like PyPI. Closing this would need a different install path (a venv filled with
  `uv pip install --require-hashes`), not just a flag.

**Remembered settings.** After a successful installation the installer writes
`~/.orange/runtime/install.toml` (flat TOML; read by `orange_core.mirrors.read_install_record`):
`orange_version`, `installed_at`, `source_kind`, `python`, `uv_version`, `uv_origin`, `mirror`,
`pypi_mirror`, `python_mirror`, `uv_mirror`. A later run that gets no mirror option and no mirror
variable uses those mirrors again (it says so); `--mirror none` drops them. `orange self update` prints
the upgrade command with the same options (`orange_core.mirrors.installer_args`), so a fresh copy of
the installer behaves the same. URLs are validated (http(s), host, no spaces, quotes or `$`). A URL with
a user name or password is used for the run, printed as `https://***@…` and never written down.
`orange doctor` lists the mirrors in effect ("Download mirrors").

**Optional components.** `[mirrors]` in `~/.orange/config.toml` (`orange_core.config.MirrorsSection`):
`preset`, `pypi_index`, `python_downloads`, `hf_endpoint`, `modelscope_endpoint`, `model_source`.
`orange_core.mirrors.effective_mirrors` merges a config key > the installer's record > the preset, and
`component_env` turns the result into `UV_DEFAULT_INDEX`, `UV_PYTHON_INSTALL_MIRROR`, `HF_ENDPOINT`,
`MODELSCOPE_ENDPOINT` (plus `MODELSCOPE_DOMAIN` for older ModelScope SDKs) and `MINERU_MODEL_SOURCE`
for the subprocess of an optional component: every install step of `orange component install` runs
with them (`docs/dev/COMPONENTS.md` §3). Unlike Orange's own install, component packages **are**
hash-checked (`uv pip sync --require-hashes` against `content/components/locks/<id>.txt`), and only the
pinned files of the Qwen models are downloaded, each checked against its pinned SHA-256 (an extra file
fails too), so a mirror cannot substitute them. MinerU's own models (`mineru-kit models download`) are
hashed into `component.json` at install but not pinned in advance (`docs/dev/COMPONENTS.md` §8). The cn preset adds
`https://hf-mirror.com` (a community mirror) and `https://modelscope.cn` with
`model_source = "modelscope"`. Removing `~/.orange/runtime/` at uninstall removes the installed
components too; the GROBID / TeX Live Docker images stay until `orange component remove <id>` (run it
first) or `docker image rm`.

**No automatic updates.** The installer creates no background job and never upgrades on its own.
An existing installation is left alone unless you pass `--force`. `orange self update` only prints
instructions. To upgrade, run the installer again with `--force --version X.Y.Z`, or with
`--force --source …`.

Users in mainland China: `--mirror cn` (§3.1). Orange's own release files still come from `--source`
(GitHub by default, about 1.4 MB); if GitHub is hard to reach, download them into a folder or host
them on a reachable server and pass that as `--source`.

Uninstall: `uv tool uninstall orange-cli`, then remove `~/.orange/runtime/` (keep the rest of
`~/.orange`: it holds your settings and the workspace registry).

## 4. Developer installs

* Day-to-day work: `uv sync --all-packages`, then `uv run orange …` from the repository. Content
  comes from `content/` and the web UI from `orange_server/static/` once `scripts/build_web.sh` has run.
* A tool install that follows your checkout: `sh packaging/install.sh --source . --force` after
  every change you want to try as an installed tool.

## 5. Smoke test

`packaging/smoke_test.sh [dist]` (or `scripts/build_release.sh --smoke`) runs everything in a
sandbox: temporary `UV_TOOL_DIR`, `UV_TOOL_BIN_DIR`, `ORANGE_HOME` and workspace,
`ORANGE_RUNTIME=demo` (scripted models, offline literature) and `ORANGE_SECRETS_BACKEND=memory`
(the keyring is never touched). It installs the wheels exactly like `install.sh` and then checks:
`orange --version`; content and web root resolve inside the tool environment; `init`; `doctor`;
`direction set/show/scan/select`; a one-round exploration; `point list`; `explore report`; the
web UI being served at `/`. It stops the server on exit. `KEEP_SMOKE=1` keeps the sandbox, and
`ORANGE_SMOKE_DIR` chooses its location.

## 6. Installation test (M0 P1-7)

`packaging/install_test.sh --dist DIR [--mirror cn] [--python managed|any] [--keep]` installs like a new
user and checks the exit criterion of P1-7 (plan §6): **download to a finished `orange init` within 10
minutes**. It also measures and reports the installed size; there is no size limit (the 300 MB target of
§5.16 was dropped on 2026-11-29). `.github/workflows/install-test.yml` runs it monthly
on ubuntu-24.04, macos-latest and Windows + WSL2 (docs/dev/CI.md §2); it also runs on any Mac or Linux
machine:

```sh
scripts/build_release.sh --out /tmp/orange-dist
bash packaging/install_test.sh --dist /tmp/orange-dist --keep            # direct downloads
bash packaging/install_test.sh --dist /tmp/orange-dist --mirror cn       # through the mainland mirrors
```

The environment is clean: `HOME` is `ROOT/测试用户 张三` (Chinese characters and a space), every
`UV_*`, `XDG_*` and `ORANGE_*` variable is removed, so is every `PATH` entry that holds a uv (the
installer must download its pinned uv), `UV_PYTHON_PREFERENCE=only-managed` makes uv download Python
(a fresh Mac has no Python 3.12; `--python any` allows an installed one), `ORANGE_RUNTIME=demo` and
`ORANGE_SECRETS_BACKEND=memory`. Messages are in Chinese by default (`--lang en`). Steps: `install`
(timed), `home_private` (`~/.orange` is 0700), `version`, `init` in `我的 研究/检索增强生成` (timed),
`doctor`, `demo` (direction set / scan / select, a one-round exploration, the report must contain
`[DEMO]` points), `web` (the UI is served), `self_update` (with `--mirror cn`: it must repeat
`--mirror cn`, and `install.toml` must remember it), and the size right after the installation and after
the demo session. Output in `ROOT/report` (or `--out`): `report.json`, `report.md` (also appended to
`$GITHUB_STEP_SUMMARY`), `size-*.json|md`, `logs/<step>.log`. The time measured starts with
`install.sh` (uv, Python and every third-party package are downloaded) and ends when `orange init`
returns; Orange's own release files come from the local `--dist`, so their download (about 1.4 MB) is
not part of it.

A step fails when its command exits non-zero or runs past its timeout. Step functions (`demo`, `web`,
`self_update`) run with `set -e`, so the first failing command inside one fails the step; the timeout
stops the whole process tree below the step (uv under `install.sh` included), so a hung download ends
the step at its limit instead of holding the log pipe open. The demo session waits for the scan and
the exploration by the job ids the server returns (`direction set` starts an `analyze` job first).

**What "core" means** (`measure_install.py`): the uv tool environment of `orange-cli` (Orange and every
third-party package it pulls in: server, CLI, web UI, model access, literature connectors, which is the
content §5.16 gives the core) plus `~/.orange/runtime` (uv, release wheels). The Python interpreter is
reported separately (uv shares it between tools; it is absent when a system Python is used), and
"footprint" adds it. uv's download cache is not part of the installation. Apparent sizes in MiB,
symlinks not followed, every inode once; the gate uses the size after first use (Python has written its
bytecode caches by then), which is what a user sees on disk.

**Measured on 2026-11-28** on this repository's development Mac (macOS 27.2.1 arm64, uv 0.13.9 downloaded
by the installer, managed CPython 3.12.16, `--lang zh`, home under a Chinese path with a space):

| run | download → `orange init` | core after install | core after first use | footprint (+ Python) | uv cache |
|---|---|---|---|---|---|
| direct (PyPI, GitHub, python-build-standalone) | 27 s and 25 s (two runs; install 26 / 24 s, init 1 s) | 445.6 MiB | 465.0 MiB | 532.3 MiB | 440.3 MiB |
| `--mirror cn` (TUNA, npmmirror, uv from TUNA) | 53 s and 57 s (two runs; install 52 / 56 s, init 1 s) | 445.6 MiB | 465.0 MiB | 532.3 MiB | 439.7 MiB |
| review re-run, old script, direct | 28 s (install 27 s, init 1 s) | 445.6 MiB | 465.0 MiB | 532.3 MiB | 440.3 MiB |
| review re-run, fixed script, direct | 39 s (install 38 s, init 1 s) | 445.6 MiB | 465.0 MiB | 532.3 MiB | |
| review re-run, fixed script, `--mirror cn` | 58 s (install 57 s, init 1 s; every package page came from TUNA) | 445.6 MiB | 465.0 MiB | 532.3 MiB | 439.7 MiB |

Every step passed in all seven runs (the size gate that existed then aside), and in the last five `orange doctor` reported no problems and no
warnings (before the installer's 0700 fix it warned that `~/.orange` was readable by others). This machine reaches pypi.org at about 9 MB/s, so neither run measures
a mainland-China network; the second only shows that the mirror path works end to end. The core is
465 MiB. The largest distributions (after first
use): lancedb 0.41.0 152.1 MiB, pyarrow 26.0.1 124.1 MiB, numpy 2.5.5 19.8 MiB, cryptography 10.5,
pydantic-ai-slim 10.5, psycopg-binary 9.7, SQLAlchemy 9.7, openai 9.3, anthropic 7.9,
pydantic-ai-harness 6.2, google-genai 5.8 MiB; uv itself is 28.7 MiB of `runtime/`.

**Possible split (not planned; there is no size target any more).** lancedb and pyarrow are used only by
`orange_core.kb.retriever.LanceRetriever`, and numpy only comes in through lancedb. Moving them into an
optional component (§5.16 already lists "本地嵌入模型" as optional; a `kb-index` component with its own
uv environment, or an `orange-core[lance]` extra) and using the existing pure-Python BM25 fallback
(`orange_core.kb.bm25`, `fts_backend="python"`, CJK bigrams) behind the `Retriever` protocol in the core
removes, from the uv.lock closure with these measured sizes: lancedb 152.1, pyarrow 124.1, numpy 19.8,
lance-namespace-urllib3-client 2.8, packaging 0.5, tqdm 0.2, lance-namespace 0.1 MiB, i.e. **299.5 MiB,
leaving about 165 MiB**. A persistent full-text index in the core could use SQLite FTS5 from the
standard library instead of LanceDB. The next candidates are much smaller: DBOS's psycopg-binary and
SQLAlchemy (19.4 MiB, unused with SQLite but hard dependencies of `dbos`), and the three provider SDKs.

## 7. Open items

* `ORANGE_EXCLUDE_NEWER` in `install.sh` repeats the date in the root `pyproject.toml`. Keep the two in step.
* Third-party packages are not hash-checked by `uv tool install` (§3.1).
