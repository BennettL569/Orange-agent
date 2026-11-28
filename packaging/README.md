# Packaging and installation (plan §5.16)

This folder holds the installer and the release checks. The release build itself is
`scripts/build_release.sh`.

| File | Purpose |
|---|---|
| `install.sh` | One-line installer for users (POSIX `sh`, shellcheck-clean) |
| `smoke_test.sh` | Installs built wheels as a uv tool in a throw-away sandbox and runs a demo-mode session |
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
| `ORANGE_UV` | use this uv binary |
| `ORANGE_UV_VERSION` (0.13.9), `ORANGE_UV_MIN` (0.8.0) | pinned uv to download / oldest uv on `PATH` that is used |
| `ORANGE_UV_DOWNLOAD_URL` | mirror of `https://github.com/astral-sh/uv/releases/download` |
| `UV_DEFAULT_INDEX` / `UV_INDEX_URL` | PyPI mirror (read by uv), e.g. `https://pypi.tuna.tsinghua.edu.cn/simple` |
| `UV_PYTHON_INSTALL_MIRROR` | Python build mirror (read by uv), e.g. `https://registry.npmmirror.com/-/binary/python-build-standalone` |
| `UV_TOOL_DIR`, `UV_TOOL_BIN_DIR` | where uv puts tool environments and the `orange` executable |

What it does:

1. Uses `uv` from `PATH` if it is at least 0.8.0. Otherwise it downloads uv 0.13.9 (the CI pin),
   checks it against the published `.sha256` and puts it in `~/.orange/runtime/bin/`. Nothing else
   on the system is touched, and shell profiles are not edited.
2. Installs `orange-cli` as a uv tool with Python 3.12 and the pins of §2.3. For release sources it
   checks every file against `SHA256SUMS` first.
3. Prints the next steps in English or Chinese, including the `PATH` line if `uv tool dir --bin`
   is not on `PATH`.

**No automatic updates.** The installer creates no background job and never upgrades on its own.
An existing installation is left alone unless you pass `--force`. `orange self update` only prints
instructions. To upgrade, run the installer again with `--force --version X.Y.Z`, or with
`--force --source …`.

Users in mainland China: set `UV_DEFAULT_INDEX` and `UV_PYTHON_INSTALL_MIRROR` as above. GitHub
downloads (uv itself, release wheels) can be slow there. Install uv from the PyPI mirror instead
(`pip install -i https://pypi.tuna.tsinghua.edu.cn/simple uv==0.13.9`), and host the release files
on a reachable server, then pass its URL as `--source`.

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

## 6. Open items

* `orange self update` prints `uv tool upgrade orange-cli`. For installer-based installs (pinned
  wheel paths or a tag) that command is a no-op. The message should say "re-run the installer with
  `--force --version X.Y.Z`". The CLI owns that message.
* `ORANGE_EXCLUDE_NEWER` in `install.sh` repeats the date in the root `pyproject.toml`. Keep the two in step.
