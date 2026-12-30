# Packaging and installation (plan §5.16)

This folder holds the installer and the release checks. The release build itself is
`scripts/build_release.sh`; `.github/workflows/release.yml` runs it for a version tag and makes a draft
GitHub release (§1.1). Updates (`orange self check|update|backup`) are §8.

| File | Purpose |
|---|---|
| `install.sh` | One-line installer for users (POSIX `sh`, shellcheck-clean); every release ships its own copy |
| `smoke_test.sh` | Installs built release files with their own `install.sh` into a throw-away sandbox and runs a demo-mode session |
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
requirements.txt                            every third-party package of uv.lock: exact version + sha256
install.sh                                  packaging/install.sh (its default version is this release)
SHA256SUMS                                  checksums of the seven files above
```

The steps are:

1. `uv lock --check`: the lock file matches the pyproject files.
2. `scripts/build_web.sh`: `pnpm install --frozen-lockfile` and `vite build`, then copies
   `web/app/dist/` to `packages/orange-server/src/orange_server/static/`. It refuses a build that
   contains the in-browser mock backend. Skip this step with `--skip-web` to reuse an existing build.
3. `ORANGE_VERSION` in `packaging/install.sh` must equal the package version (a
   `curl …/install.sh | sh` without `--version` installs that default); the build stops otherwise.
4. `uv build --all-packages --wheel --out-dir dist`.
5. `uv export --frozen --no-dev --all-packages --no-emit-workspace --no-annotate --no-header --format
   requirements-txt` creates `requirements.txt` **with hashes** (the sha256 of every wheel and sdist
   uv.lock records for each pinned package). The build checks that it pins `pydantic-ai-slim`, carries
   `--hash=sha256:` entries and lists no Orange package or local path. `install.sh` is copied next to it.
6. `packaging/verify_wheels.py dist` checks that:
   * there is one wheel per package and all versions match the pyproject files;
   * every file under `content/{prompts,locales,kb-venues,catalog,csl,skills,templates}` is in
     `orange_core/_content/`, including the `en` and `zh-CN` locales;
   * `orange_core/papers/word_filter.lua` is present for the one-way Word export;
   * `orange_server/static/index.html` and `static/assets/*.js` are present and the mock backend is not;
   * the console script is `orange = orange_cli.main:app`;
   * no wheel contains `__pycache__`, `*.pyc`, tests or `.DS_Store`.
7. `SHA256SUMS` is written (wheels, `requirements.txt`, `install.sh`).
8. With `--smoke`, `packaging/smoke_test.sh dist` runs (see §5).

Versions: all five `packages/*/pyproject.toml` carry the same version (0.1.0), and
`verify_wheels.py` fails if they don't; a test keeps `ORANGE_VERSION` in `install.sh` equal to it.

### 1.1 Publishing a release

1. Bump the five versions and `ORANGE_VERSION` in `install.sh`, add a `CHANGELOG.md` entry, and run
   `scripts/build_release.sh --smoke` locally.
2. Push the tag `vX.Y.Z`. `.github/workflows/release.yml` checks out the tag, fails unless the tag is
   `v<version of packages/orange-cli/pyproject.toml>`, runs `scripts/build_release.sh --smoke` (the build,
   then `install.sh` into a sandbox and a demo session) and creates a **draft** GitHub release with the
   seven files (`gh release create --draft --verify-tag`). A version with `a`, `b`, `rc` or `dev`
   (`0.2.0b1`) is marked as a pre-release: only the beta channel of `orange self update` offers it (§8).
   The workflow can also be started by hand for an existing tag (`workflow_dispatch`, input `tag`).
3. A human checks the draft (files, notes) and publishes it on GitHub (or `gh release edit vX.Y.Z
   --draft=false`). The workflow never publishes: publishing, like the repository's visibility, is the
   owner's decision. Without the workflow: `gh release create vX.Y.Z --draft --verify-tag dist/*`.

Once a release is published in a public repository, the one-line install is

```sh
curl -LsSf https://github.com/BennettL569/Orange-agent/releases/latest/download/install.sh | sh
```

(`releases/latest` skips drafts and pre-releases), and `orange self check` / `orange self update` find it.
While the repository is private, GitHub answers release downloads and the release list with 404 without a
login: the installer then explains the alternatives (§1.2), and `orange self check` reports
`updates.feed_not_found` with the same hint.

### 1.2 Installing without a published release

Until a release is public (on 2026-12-04 no release exists and the repository is private), install with
`--source`:

| Source | Command | Needs |
|---|---|---|
| A source checkout | `sh packaging/install.sh --source .` (in the checkout) | uv only (the installer downloads it); the web UI only if `scripts/build_web.sh` ran in the checkout (Node + pnpm) |
| Release files you were given | `sh install.sh --source <folder, or https URL of a folder>` | the files `scripts/build_release.sh` makes (with `SHA256SUMS` and `requirements.txt`) |
| git, with access to the repository | `sh install.sh --source git+ssh://git@github.com/BennettL569/Orange-agent[@ref]` | git and your git login (SSH key, or a credential helper for `git+https://…`); no web UI |

The checkout and git sources build the wheels with uv and export `requirements.txt` with hashes from the
checkout's `uv.lock`, so they are installed exactly like a release (§2.3). When the default release cannot
be downloaded, `install.sh` stops and lists these alternatives; when the script itself sits inside a
checkout it prints the exact command for that checkout, and through a pipe (`curl … | sh`) it suggests a
`git clone`.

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

Release files avoid all of this, and `install.sh` installs them by default. So:

| Install path | Web UI included? |
|---|---|
| Release files (`install.sh`, default or `--source <dist dir or URL>`) | yes |
| Local checkout through `install.sh --source <checkout>` | only if `scripts/build_web.sh` was run in that checkout |
| `install.sh --source git+…` | no (a fresh clone has no web build); `orange web` shows a "web UI not built" page. CLI and API work fully |

The `.gitignore` keeps the build output out of git (`packages/orange-server/src/orange_server/static/*`
except `.gitkeep`), and `packages/orange-server/pyproject.toml` lists `src/orange_server/static/**` as wheel
artifacts, because hatchling would otherwise skip git-ignored files.

### 2.2 Bundled content: wheels only, no sdists

`packages/orange-core/pyproject.toml` force-includes `../../content` as `orange_core/_content`.
`orange_core.resources.content_root()` looks there first, so an installed Orange never depends
on a checkout. The `smoke_test.sh` check runs from a folder outside the repository and asserts that
the content root is inside Orange's environment.

The force-include path sits outside the package folder, so **an sdist of orange-core cannot be
turned back into a wheel**: `uv build` (sdist, then wheel) fails with
`FileNotFoundError: Forced include not found: …/content`. The release build therefore makes
wheels only (`--wheel`). The installer builds checkout and git sources straight from the source tree
(`uv build --all-packages --wheel`), so those installs are not affected. If sdists are ever needed (for
example for PyPI), replace the force-include with a hatch build hook. This is a pyproject change (not
made, report only):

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

### 2.3 A hash-checked install: requirements.txt from uv.lock

All dependencies are hash-locked (plan §5.15 "依赖统一哈希锁定", §7 "供应链投毒"): `uv.lock` records the
sha256 of every file, development and CI install with `uv sync --frozen`, and user installs check the
same hashes.

* `requirements.txt` of a release is `uv export` of `uv.lock` **with hashes**: every third-party package
  at its locked version, with the sha256 of each of its locked wheels and its sdist.
* `install.sh` creates Orange's own virtual environment (`uv venv --relocatable`) and fills it with
  `uv pip sync --require-hashes install-requirements.txt` (that file is `requirements.txt` plus the five
  Orange wheels, §2.4). With `--require-hashes` uv refuses any file whose sha256 is not listed, whether it
  comes from PyPI, a mirror or uv's cache, and `pip sync` installs exactly the listed set: no resolution,
  nothing newer, nothing extra.
* Why not `uv tool install` (what installers before 2026-12 used): it does not read `uv.lock`, and it
  ignores `--hash` entries in both `-c` and `--with-requirements` files (tested with uv 0.13.9 and a wrong
  hash on 2026-11-28: it installed anyway, also with a cold cache). Versions were pinned by a
  `constraints.txt`, but a mirror or a poisoned cache could have substituted a file.
* The 7-day rule (§5.16) holds because `uv.lock` itself is resolved with `[tool.uv] exclude-newer`;
  `scripts/check_release_age.py` checks it in CI (docs/dev/CI.md §4).

Checked on 2026-12-04 with uv 0.10.9: a wrong hash of one third-party package stops `uv pip sync
--require-hashes` ("Hash mismatch"), also when the right file is already in uv's cache.

### 2.4 The Orange wheels are installed by path

`orange-cli` depends on `orange-core`, `orange-server` and the others without version pins. If the
wheels were offered through `--find-links` next to PyPI, someone who registered `orange-core` on PyPI
with a higher version could take over the install (dependency confusion). None of the five names
exists on PyPI today. The installer therefore lists the wheels by path, each with its sha256, at the end
of `install-requirements.txt` (`./orange_core-0.1.0-py3-none-any.whl --hash=sha256:…`), and uv never looks
these names up on an index. The wheels are copied to `~/.orange/runtime/wheels/<version>/` and `uv pip
sync` runs in that folder: relative paths are read from the current folder, which also avoids
percent-encoding a home folder with spaces or Chinese characters.

### 2.5 git installs and workspace dependencies

A `git+URL[@ref]` source is cloned (`git clone --depth 1 [--branch ref]`; a commit id that is not a branch
or tag gets a full clone and a checkout) into a temporary folder and then built like a checkout: the
wheels with `uv build --all-packages --wheel`, `requirements.txt` with hashes from the clone's `uv.lock`.
A `#subdirectory=` suffix is ignored. A git install is therefore hash-checked like a release and needs no
`--exclude-newer` of its own (installers before 2026-12 ran `uv tool install git+…` with
`--exclude-newer`, because uv then resolved without the lock). The web UI is not included (§2.1). While
the repository is private, git needs your credentials (`git+ssh://git@github.com/…` with an SSH key, or a
credential helper for `git+https://…`); a user name or password in the URL is never printed or written
down.

Avoid `uv tool install ./packages/orange-cli` from a checkout: uv installs the workspace siblings
**editable** (they point into the checkout), so the tool breaks when the checkout moves or changes.
`install.sh --source <checkout>` builds real wheels instead.

## 3. `install.sh`

```sh
sh packaging/install.sh                                   # GitHub release v0.1.0 (default; §1.2 until it exists)
sh packaging/install.sh --source dist                     # release files built locally
sh packaging/install.sh --source ~/src/Orange-agent       # build from a checkout (uv only, no Node)
sh packaging/install.sh --source "git+ssh://git@github.com/BennettL569/Orange-agent@v0.1.0"
curl -LsSf <release folder>/install.sh | sh -s -- [options]
```

| Option / variable | Meaning |
|---|---|
| `--source` / `ORANGE_SOURCE` | release URL folder, local `dist/` folder, checkout, or `git+…` URL (§1.2) |
| `--version` / `ORANGE_VERSION` | release version for the default source (0.1.0) |
| `--python` / `ORANGE_PYTHON` | Python of Orange's environment (3.12; uv downloads it into `runtime/python`) |
| `--force` | reinstall or upgrade an existing installation (otherwise it is left alone) |
| `--lang en\|zh` / `ORANGE_INSTALL_LANG` | language of the messages (default: from `LANG`) |
| `--dry-run` | print the commands without downloading or installing |
| `--mirror cn` / `ORANGE_MIRROR=cn` | the mainland-China preset below (PyPI, Python builds, uv) |
| `--mirror none` / `ORANGE_MIRROR=none` | no preset, and do not reuse the remembered mirror settings |
| `--pypi-mirror URL` / `ORANGE_PYPI_MIRROR` | PyPI "simple" index; uv's own `UV_DEFAULT_INDEX` / `UV_INDEX_URL` count too. The installer passes it to uv as `UV_DEFAULT_INDEX` (and unsets `UV_INDEX_URL`: uv refuses both) |
| `--python-mirror URL` / `ORANGE_PYTHON_MIRROR` | python-build-standalone mirror; `UV_PYTHON_INSTALL_MIRROR` counts too |
| `--uv-mirror URL\|pypi` / `ORANGE_UV_DOWNLOAD_URL` | mirror of `https://github.com/astral-sh/uv/releases/download`, or `pypi`: the uv wheel from the PyPI index |
| `ORANGE_HOME` | Orange's home (default `~/.orange`); everything installed goes to `$ORANGE_HOME/runtime` |
| `ORANGE_BIN_DIR` (then `XDG_BIN_HOME`) | folder of the `orange` link (default `~/.local/bin`; a later run keeps the folder of the first) |
| `UV_PYTHON_INSTALL_DIR`, `UV_PYTHON_PREFERENCE` | where the managed Python goes (default `runtime/python`) and which Pythons uv may use (default `only-managed`); set either to use another Python |
| `ORANGE_UV` | use this uv binary |
| `ORANGE_UV_VERSION` (0.13.9), `ORANGE_UV_MIN` (0.8.0) | pinned uv to download / oldest uv on `PATH` that is used |
| `ORANGE_INSTALL_CALLER=orange-self-update` | set by `orange self update`: the final message leaves out the "stop the server, migrate" steps that command does itself |

Layout (everything below `~/.orange/runtime/`, nothing else on the system is touched and shell profiles
are not edited):

```
~/.orange/runtime/
  env/                     Orange's environment (relocatable venv); env/bin/orange is the command
  python/                  the uv-managed Python it runs on (checked by uv against the hashes built into uv)
  bin/uv, bin/uvx          the pinned uv, when none was on PATH
  wheels/<version>/        the five Orange wheels, requirements.txt, install-requirements.txt
  install.toml             the installer's record (§3.1)
  components/              optional components (orange component install; docs/dev/COMPONENTS.md)
~/.local/bin/orange        symbolic link to ~/.orange/runtime/env/bin/orange
```

What it does:

1. Creates `~/.orange` with mode 0700 if it is missing, and makes an existing one private (plan §5.17;
   an earlier installer created it with the umask's 0755 through `mkdir -p runtime/bin`, and
   `orange doctor` warned about it).
2. Uses `uv` from `PATH` if it is at least 0.8.0. Otherwise it downloads uv 0.13.9 (the CI pin) and
   puts it in `~/.orange/runtime/bin/`.
3. Leaves an existing installation alone unless `--force` is given: `runtime/env/bin/orange` exists, or an
   installation of the old layout (a uv tool `orange-cli`, listed by `uv tool list`).
4. Gets the release files: for a URL it downloads `SHA256SUMS` and every file it lists, each checked
   against it; a local folder is checked the same way; a checkout or git source is built (§1.2, §2.5). A
   folder without `requirements.txt` (release files made before 2026-12 had `constraints.txt`) is refused.
   The files go to `runtime/wheels/<version>/`.
5. Writes `install-requirements.txt` (§2.4), creates `runtime/env.new` with `uv venv --relocatable --python
   3.12` and runs `uv pip sync --require-hashes` in it (§2.3). It then checks that `env.new/bin/orange
   --version` runs, and only then switches: `env` → `env.old`, `env.new` → `env` (moved back if the second
   step fails), `env.old` removed. A failure anywhere before the switch removes `env.new` and leaves the
   installed Orange exactly as it was; this is what lets `orange self update` run while the old Orange
   is the program running it (§8). The wheels of other versions are removed after the switch. After the
   switch nothing stops the script any more: a step that fails (removing `env.old` or old wheels, the
   uninstall in step 6, the link in step 7, the record in step 8) only prints a note and the script still
   exits 0, because a non-zero exit would tell `orange self update` that nothing changed.
6. With `--force` and an installation of the old layout: `uv tool uninstall orange-cli` (Orange now lives in
   `runtime/env`).
7. Links `orange` into the bin folder. An existing link into `runtime/` or into an old uv tool is replaced;
   any other file at that path is left alone (the message says so and names the full path of the command).
   If the link cannot be made (for example the bin folder is read-only), a note names the full path of the
   command and the `ln -sf` to run.
8. Writes `~/.orange/runtime/install.toml` (§3.1) after a successful installation.
9. Prints the next steps in English or Chinese: after a first installation the demo walkthrough and the
   `PATH` line if the bin folder is not on `PATH`; after an upgrade or reinstall `Orange X -> Y`, then
   "stop the server, run `orange migrate --all`" (left out under `orange self update`, which does both).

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
* **Orange's release files**: `SHA256SUMS`; the wheels never come from a package index (§2.4) and are
  installed with their sha256.
* **Third-party packages**: hash-checked. Every file is checked against the sha256 recorded in `uv.lock`
  (`uv pip sync --require-hashes`, §2.3), so a mirror (or uv's cache) cannot substitute one: it only
  decides where the identical files come from.

**Remembered settings.** After a successful installation the installer writes
`~/.orange/runtime/install.toml` (flat TOML; read by `orange_core.mirrors.read_install_record`):
`orange_version`, `installed_at`, `source_kind` (`release`, `wheels`, `checkout`, `git`), `source` (as
given; left out when it carries a user name or password), `layout = "env"`, `env_dir`, `bin_dir`,
`python`, `uv_version`, `uv_origin`, `mirror`, `pypi_mirror`, `python_mirror`, `uv_mirror`. A later run
that gets no mirror option and no mirror variable uses those mirrors again (it says so); `--mirror none`
drops them. `orange self update` passes the same options to the release's installer it runs
(`orange_core.mirrors.installer_args`), so a fresh copy of the installer behaves the same. URLs are
validated (http(s), host, no spaces, quotes or `$`). A URL with a user name or password is used for the
run, printed as `https://***@…` and never written down. `orange doctor` lists the mirrors in effect
("Download mirrors").

**Optional components.** `[mirrors]` in `~/.orange/config.toml` (`orange_core.config.MirrorsSection`):
`preset`, `pypi_index`, `python_downloads`, `hf_endpoint`, `modelscope_endpoint`, `model_source`.
`orange_core.mirrors.effective_mirrors` merges a config key > the installer's record > the preset, and
`component_env` turns the result into `UV_DEFAULT_INDEX`, `UV_PYTHON_INSTALL_MIRROR`, `HF_ENDPOINT`,
`MODELSCOPE_ENDPOINT` (plus `MODELSCOPE_DOMAIN` for older ModelScope SDKs) and `MINERU_MODEL_SOURCE`
for the subprocess of an optional component: every install step of `orange component install` runs
with them (`docs/dev/COMPONENTS.md` §3). Component packages are hash-checked like Orange's own
(`uv pip sync --require-hashes` against `content/components/locks/<id>.txt`), and only the pinned files
of the Qwen models are downloaded, each checked against its pinned SHA-256 (an extra file fails too), so
a mirror cannot substitute them. MinerU's own models (`mineru-kit models download`) are hashed into
`component.json` at install but not pinned in advance (`docs/dev/COMPONENTS.md` §8). The cn preset adds
`https://hf-mirror.com` (a community mirror) and `https://modelscope.cn` with
`model_source = "modelscope"`. Removing `~/.orange/runtime/` at uninstall removes the installed
components too; the GROBID / TeX Live Docker images stay until `orange component remove <id>` (run it
first) or `docker image rm`.

**No automatic updates.** The installer creates no background job and never upgrades on its own.
An existing installation is left alone unless you pass `--force`. `orange self update` (§8) checks for a
new release, asks, backs up, runs that release's `install.sh --force` and migrates the workspaces. By
hand: run the installer again with `--force --version X.Y.Z`, or with `--force --source …`, then
`orange migrate --all`.

Users in mainland China: `--mirror cn` (§3.1). Orange's own release files still come from `--source`
(GitHub by default, about 3 MB); if GitHub is hard to reach, download them into a folder or host
them on a reachable server and pass that as `--source`.

**Uninstall.** Remove `~/.orange/runtime/` and the `orange` link (`rm ~/.local/bin/orange`). Keep the rest
of `~/.orange`: it holds your settings, the workspace registry and the backups. An installation of the old
layout (before 2026-12) is removed with `uv tool uninstall orange-cli`; `install.sh --force` does that
for you when it moves Orange to `runtime/env`.

## 4. Developer installs

* Day-to-day work: `uv sync --all-packages`, then `uv run orange …` from the repository. Content
  comes from `content/` and the web UI from `orange_server/static/` once `scripts/build_web.sh` has run.
  Such an Orange is not "installer-managed": `orange self update` only explains how to update (§8).
* An installed Orange that follows your checkout: `sh packaging/install.sh --source . --force` after
  every change you want to try as an installed program.

## 5. Smoke test

`packaging/smoke_test.sh [dist]` (or `scripts/build_release.sh --smoke`) runs everything in a
sandbox: temporary `ORANGE_HOME` (so `runtime/env` too), `ORANGE_BIN_DIR` and workspace,
`ORANGE_RUNTIME=demo` (scripted models, offline literature) and `ORANGE_SECRETS_BACKEND=memory`
(the keyring is never touched). It installs the release with the release's own `install.sh --source
<dist>` (the checkout's `packaging/install.sh` if the folder has none), using the uv on `PATH` and the
Python 3.12 uv already manages (`UV_PYTHON_INSTALL_DIR`, `UV_PYTHON_PREFERENCE=managed`, so no interpreter
download each time), and then checks: `runtime/env` exists and the `orange` link points into it;
`orange --version`; content and web root resolve inside `runtime/env`; `init`; `doctor`;
`direction set/show/scan/select`; a one-round exploration; `point list`; `explore report`; the web UI
being served at `/`. It stops the server on exit. `KEEP_SMOKE=1` keeps the sandbox, and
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
installer must download its pinned uv), `UV_PYTHON_PREFERENCE=only-managed` makes uv download Python into
`~/.orange/runtime/python` (a fresh Mac has no Python 3.12; `--python any` sets `managed`, which allows an
installed one), `ORANGE_RUNTIME=demo` and `ORANGE_SECRETS_BACKEND=memory`. Messages are in Chinese by
default (`--lang en`). Steps: `install` (timed; `~/.local/bin/orange` must be the link to
`~/.orange/runtime/env/bin/orange`), `home_private` (`~/.orange` is 0700), `version`, `init` in
`我的 研究/检索增强生成` (timed), `doctor`, `demo` (direction set / scan / select, a one-round
exploration, the report must contain `[DEMO]` points), `web` (the UI is served), `self_update` (a local
release list that offers the tested files as 99.0.0, through `ORANGE_UPDATE_FEED`: `orange self check`
must offer 99.0.0, `orange self update --dry-run` must show the release's installer with `--source <dist>`
and, with `--mirror cn`, repeat `--mirror cn`, which `install.toml` must remember; `orange self backup`
must write a backup with `manifest.json`; nothing is downloaded or installed), and the size right after
the installation and after the demo session. Output in `ROOT/report` (or `--out`): `report.json`,
`report.md` (also appended to `$GITHUB_STEP_SUMMARY`), `size-*.json|md`, `logs/<step>.log`. The time
measured starts with `install.sh` (uv, Python and every third-party package are downloaded) and ends when
`orange init` returns; Orange's own release files come from the local `--dist`, so their download (about
3 MB) is not part of it.

A step fails when its command exits non-zero or runs past its timeout. Step functions (`demo`, `web`,
`self_update`) run with `set -e`, so the first failing command inside one fails the step; the timeout
stops the whole process tree below the step (uv under `install.sh` included), so a hung download ends
the step at its limit instead of holding the log pipe open. The demo session waits for the scan and
the exploration by the job ids the server returns (`direction set` starts an `analyze` job first).

**What "core" means** (`measure_install.py`): Orange's environment `~/.orange/runtime/env` (Orange and
every third-party package it pulls in: server, CLI, web UI, model access, literature connectors, which is
the content §5.16 gives the core) plus the rest of `~/.orange/runtime` (uv, release wheels, the record),
each file counted once. The Python interpreter (`runtime/python`) is reported separately (it is absent when
a system Python is used), and "footprint" adds it. Optional components (`runtime/components`) are reported
separately and are part of neither. uv's download cache is not part of the installation. Apparent sizes in
MiB, symlinks not followed, every inode once; the report uses the size after first use (Python has written
its bytecode caches by then), which is what a user sees on disk.

**Measured on 2026-11-28** (installer of that time: uv tool environment) on this repository's development
Mac (macOS 27.2.1 arm64, uv 0.13.9 downloaded by the installer, managed CPython 3.12.16, `--lang zh`, home
under a Chinese path with a space):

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

**Measured on 2026-12-04** with the hash-checked installer (`runtime/env`, same Mac, uv 0.13.9 downloaded,
managed CPython 3.12.16 into `runtime/python`, `--lang zh`, direct downloads): every step passed,
download → `orange init` 26 s (install 26 s), core 455.7 MiB after install and 472.6 MiB after first use
(environment 442.4 + rest of `runtime/` 30.3), footprint 540.2 MiB, uv cache 444.2 MiB. The environment
holds the same 84 distributions as the uv tool environment of 2026-11-28.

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

* **No public release yet.** No version tag exists and the repository is private, so the installer's
  default source and the release list of `orange self check` answer 404 (§1.2). Publishing a release
  (§1.1) and the repository's visibility are the owner's decision.
* `release.yml` and the `self_update` step of the installation test have not run on GitHub yet (both are
  new on 2026-12-04; actionlint and zizmor pass, and the same steps pass locally).

## 8. Updates

Plan §5.16: "`orange self update` has stable and beta channels. It never updates silently in the
background; it only reminds the user. An update backs up first and then runs the schema migrations." The
logic is in `orange_core.updates`, the commands in `orange_cli.commands.selfcmd`, the server side in
`orange_server.routes.updates`.

**Release list (feed).** GitHub's "list releases" answer,
`https://api.github.com/repos/BennettL569/Orange-agent/releases?per_page=30` (`DEFAULT_FEED_URL`; a test
keeps the repository equal to `ORANGE_REPO_URL` in `install.sh`). Another list in the same JSON shape
(`tag_name`, `draft`, `prerelease`, `published_at`, `html_url`, `assets[].name`,
`assets[].browser_download_url`) can be set with `[updates] feed_url` or `ORANGE_UPDATE_FEED` (the
variable wins): an `https://` URL, a `file://` URL or an absolute path, for example a copy on a server
that is easier to reach than GitHub, or a hand-written file for tests (asset URLs may then be local paths,
also relative to the file). Plain `http://`, URLs with a user name or password, and redirects to a
non-https address are refused. Drafts and tags that are not versions are skipped. A release can be
installed by `orange self update` when its assets include `SHA256SUMS` and `install.sh`; its files are in
the folder of the `SHA256SUMS` asset. The request is one GET with a generic `User-Agent:
orange-update-check` (no version, no identifiers, no cookies, no authorization header), a 10-second
timeout and a size limit.

**Channels.** `stable`: releases that are neither marked as pre-releases on GitHub nor pre-release
versions. `beta`: every release (the newest wins, stable or beta). Versions are compared as in PEP 440
(`0.2.0.dev1 < 0.2.0a1 < 0.2.0b1 < 0.2.0rc1 < 0.2.0 < 0.2.0.post1`; a leading `v` is ignored). Default:
`[updates] channel` (`stable`); `--channel beta` or `--beta` for one command.

**Commands** (all accept `--json`):

| Command | What it does | Exit |
|---|---|---|
| `orange self check [--channel stable\|beta] [--beta]` | reads the release list now; shows the installed version, the newest release of the channel with its date and release page, and whether an update is available; caches the result | 0; 1 when the list cannot be read (`updates.feed_not_found`: no published release or a private repository; `updates.feed_unavailable`; `updates.feed_invalid`) or, in demo mode, is not a local file (`updates.offline`), with a hint |
| `orange self update [--channel …] [--beta] [--version X.Y.Z] [--yes] [--dry-run] [--skip-workspace-backup]` | the update below | 0 when updated or nothing to do; 1 on a refusal or failure (also `updates.release_file_unavailable`, `updates.installer_unverified`, and an installer that failed after installing the new version) |
| `orange self backup [--skip-workspaces]` | the backup below, on demand (reason `manual`) | 0; 1 when it failed or the server runs |

`orange self update`:

1. Reads the release list and picks the newest release of the channel, or exactly `--version` (any
   channel). Nothing newer → "Orange is up to date" (also when the newest release of the channel is older
   than an installed beta). An older `--version` is refused: the workspaces may already be in a newer
   format. If the list cannot be read it shows the error and how to update by hand.
2. Only an Orange that `install.sh` installed can replace itself: the running Python must be
   `~/.orange/runtime/env` and `install.toml` must exist. Otherwise (a checkout run with `uv run`, an
   installation of the old uv-tool layout) it shows what is new and the manual way: `orange server stop`,
   `orange self backup`, the release's installer command with `--force` (which also moves an old uv-tool
   installation to `runtime/env`) or, for a checkout, `git pull` and (in the checkout) `sh packaging/install.sh
   --source . --force`, then `orange migrate --all`. Nothing runs.
3. Shows the plan: installed → target version and channel, the release page, what the backup contains and
   where it goes, the installer command, the migration. `--dry-run` stops here.
4. Refuses while the local server runs (`orange server stop` first: it writes the files the backup copies),
   and asks (default No). `--yes` skips the question; without it, `--json` or a non-interactive terminal is
   refused.
5. Backs up (reason `update`). If the backup fails, nothing is installed.
6. Downloads the target release's `SHA256SUMS` and `install.sh`, checks `install.sh` against it (a
   missing entry or a mismatch stops before anything runs: `updates.installer_unverified`) and runs
   `sh install.sh --force --version X.Y.Z --source <release folder> <remembered mirror options> --lang
   en|zh`. Each version is thus installed by the installer that knows it. The installer builds the new
   environment next to the running one and switches only once it works (§3, step 5): if it fails, the
   installed Orange is unchanged and the command says so and names the backup. What decides is the
   version `runtime/env/bin/orange --version` reports afterwards, not only the installer's exit status: an
   installer that fails after the switch (an older release's installer, which still stopped there, e.g. on
   the `orange` link) has installed the new version, so the command says so
   (`cli.self.installer_incomplete`), migrates as in step 7 and exits 1. A release file that cannot be
   downloaded (after the backup) is `updates.release_file_unavailable`, not a release-list error.
7. Runs `orange migrate --all` of the **new** version (`runtime/env/bin/orange`), which migrates every
   registered workspace in an older format, each backed up first. A failed migration is reported with the
   backup folder. Every message after step 6 is prepared before the installer starts, because the running
   process is still the old version while `runtime/env` already holds the new one.

**Backup.** One folder `~/.orange/backups/<UTC time>-<update|manual>-<version>[-to-<target>]/` (mode
0700) with `orange-home.tar.gz` and `manifest.json` (schema
`schemas/updates/backup-manifest.schema.json`, format 1: time, reason, versions, channel, archive size and
file count, skipped entries, one row per workspace with `ok` / `missing` / `error` and its archive).
`orange-home.tar.gz` holds the Orange home without what can be re-created or is not state: `runtime/`,
`cache/`, `backups/`, `workspaces/` (relocated workspace caches), `server.json`, `server.sock`,
`server.lock` and top-level `*.lock` files. So it keeps `config.toml`, `workspaces.json`, `durable.sqlite`
(the job database), user-level skills, knowledge, memory, prompt overrides, imported ranking lists,
external reviews and the passphrase-encrypted secrets file of headless Linux (keys in the system keyring
are not files and stay where they are). Symbolic links, sockets and other special files are not followed;
the manifest lists them. Each registered workspace whose folder exists is exported (`orange export`
format) into its own cache's `backups/` folder, like before a migration; a missing folder (a drive that is
not connected) is recorded, a workspace that cannot be archived fails the backup. Restore: stop the
server, `tar -xzf orange-home.tar.gz -C ~/.orange`, and `orange import <archive>` for a workspace (or
unpack the archive over its folder).

**Retention.** Right after its backup (before the installer runs, since the old process cannot import
anything once the environment is switched), `orange self update` keeps the newest `[updates] keep_backups`
(default 3; `0` keeps all) backups of reason `update`, the new one always among them, and removes older
ones with the workspace archives their manifests list (only regular files named `*.orange.zip` in a
`backups/` folder; never through a link) — `orange_core.updates.prune_update_backups`. Backups of reason
`manual`, folders without a readable `manifest.json` and anything else in `backups/` are never removed;
any backup folder may be deleted by hand.

**Reminders, never installs.** `<ORANGE_HOME>/cache/update-check.json` keeps the last check's result
(and a failed check's error next to the last good result). After any command except `orange self …`,
in a terminal and without `--json`, the CLI prints one line on stderr when that cached result offers a
newer version of the configured channel (at most once per 24 hours and version), or, when automatic
checks are off and the last check (or the installation) is more than 30 days old, a suggestion to run
`orange self check` (at most once a week). It reads local files only and never fails a command. The web
UI shows a banner from the same file (dismissed per version) and an "Updates" section in Settings:
installed version, channel, automatic checks, reminders, the last result, "Check now" (disabled in demo
mode unless the release list is a local file) and, when an update exists, the release page and the command `orange self update` (the web UI never
installs).

**Settings** (`[updates]` in `~/.orange/config.toml`; `orange config set --app updates.<key> <value>`):

| Key | Default | Meaning |
|---|---|---|
| `channel` | `stable` | `stable` or `beta` |
| `auto_check` | `false` | the local server reads the release list about once a day while it runs (first look two minutes after start, then hourly wake-ups that check when the last attempt is a day old; the setting is re-read each time). Off by default: Orange makes no network request on its own. Never in demo mode |
| `remind` | `true` | the reminder line and the web banner |
| `feed_url` | unset | another release list (see above) |
| `keep_backups` | `3` | update backups kept (see Retention); `0` keeps all |

**Demo mode** (`ORANGE_RUNTIME=demo`) never touches the network: there a release list or release folder is
read only from a local file (`orange_core.updates.ensure_feed_allowed`). `orange self check`, `orange self
update` (the list, and the release files before the backup) and `POST /api/updates/check` refuse anything
else with `updates.offline`; the automatic check never runs. The installation test uses a local list in
demo mode.

Server API: `GET /api/updates` (the settings and the cached result; no network) and `POST
/api/updates/check` (reads the list now; 409 `updates.offline` in demo mode unless the list is a local
file, 502 for feed errors, 422 for a bad `feed_url`). Tests never reach the network: the test fixtures point `ORANGE_UPDATE_FEED` at a local
file, HTTP is mocked with respx, and the installer and `orange migrate` are fakes.
