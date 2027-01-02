# CI, license policy and dependency upgrades

Plan references: D2 (library dependencies, weekly upstream trial, at most monthly upgrades), D12 and
D1′ (Apache-2.0-compatible dependencies, porting rules), §5.14 (tests, regression gate), §5.15
(import boundaries), §5.16 (hash-locked dependencies, 7-day delay).

## 1. Gates

One local command runs the same checks as CI:

```sh
scripts/check_all.sh              # Python gate + web gate (web skipped if web/node_modules is missing)
scripts/check_all.sh --no-web     # Python only            --web-only   web only
scripts/check_all.sh --install    # pnpm install --frozen-lockfile first (needs network)
scripts/check_all.sh --slow       # also the slow tests (nightly set)
scripts/check_all.sh --fail-fast
```

It runs every step, prints a PASS/SKIP/FAIL summary and exits 1 if any step failed. It only checks:
it never edits `pyproject.toml`, `uv.lock` or `pnpm-lock.yaml`.

| Gate | Command | CI job | Plan |
|---|---|---|---|
| lock matches pyproject | `uv lock --check` | python | §5.16 |
| env matches lock (local) / frozen install (CI) | `uv sync --all-packages --frozen [--check]` | python | §5.16 |
| 7-day rule: uv `exclude-newer` ≥ 7 days old, `uv.lock` resolved with it (every upload time before it), component locks, pnpm `minimumReleaseAge` ≥ 10080 (§4) | `uv run --frozen python scripts/check_release_age.py` | python | §5.16, §7 |
| lint | `uv run --frozen ruff check .` | python | |
| package boundaries | `uv run --frozen lint-imports` | python | §5.15 |
| i18n catalogs + error-code messages + untranslated keys | `uv run --frozen python -m orange_core.i18n.check --error-codes` | python | §5.13 |
| hard-coded user-facing strings (CLI / server / core report output) | `uv run --frozen python scripts/check_ui_strings.py` | python | §5.13 |
| built-in venue profiles match `content/kb-venues/SHA256SUMS.json` (regenerate with `uv run python -m orange_core.venues.manifest` after editing a profile) | `uv run --frozen python -m orange_core.venues.manifest --check` | python | §5.8 |
| venue profile expiry: lists expired and soon-expiring fields as run annotations, **never fails** (`docs/dev/VENUES.md` §1) | `uv run --frozen python -m orange_core.venues.expiry --github` | python (ubuntu), nightly | §5.21, §7 |
| exported JSON Schemas (compute, papers, venues, components, updates, repro, **events, config, kb**), `schemas/index.json` and **`web/sdk/src/events.generated.ts`** are current (stale extra files fail too) | `uv run --frozen python scripts/export_schemas.py --check` (run by the test suite: `test_exported_schemas_are_up_to_date`) | python | §5.19 |
| gate self-tests (license policy table, eval-gate decision, weekly-eval, nightly-smoke and install-test helpers) | `uv run --frozen python scripts/check_licenses.py --self-test`, `… .github/scripts/eval_gate.py --self-test`, `… .github/scripts/evals_weekly.py --self-test`, `… .github/scripts/nightly_smoke.py --self-test`, `… .github/scripts/install_report.py --self-test` (`check_all.sh` does not run the last three yet) | python | D12, §5.14 |
| licenses (Python deps + vendored / ported material) | `uv run --frozen python scripts/check_licenses.py --only python` | python | D12, D1′ |
| tests | `uv run --frozen pytest -m "not slow and not live"` | python (ubuntu + macOS) | §5.14 |
| egress assertion: a demo flow (exploration, verification, knowledge base, doctor, data-flow report, chat) in a fresh interpreter under the socket-level egress guard may contact only hosts of the data-flow allow-list (`docs/dev/PRIVACY.md` §2) | part of the tests step: `packages/orange-server/tests/privacy/test_egress.py` (+ `packages/orange-core/tests/kb/test_telemetry.py` for native code) | python (ubuntu + macOS) | §5.18 |
| TeX compiles (every `needs_tex` / `uses_tex` test, none may skip; biber installed) + provenance evals on built PDFs, after writing and after the review's revisions | `ORANGE_REQUIRE_TEX=1 uv run --frozen pytest -m "(needs_tex or uses_tex) and not live"`, `uv run --frozen python evals/run.py provenance provenance-review --runtime demo --offline` (`check_all.sh` does not run it: with TeX installed its tests step compiles already) | tex (ubuntu) | §5.14 |
| paper builds in the TeX Live Docker image (every `needs_docker_tex` test, none may skip) | `docker pull <image>`, then `ORANGE_REQUIRE_DOCKER_TEX=1 uv run --frozen pytest -m needs_docker_tex` | tex-docker (weekly, build changes) | D10 |
| Word export with a real pandoc (`needs_pandoc`) | not run in CI: no job installs pandoc, so these tests are skipped there; run them locally with `ORANGE_REQUIRE_PANDOC=1` | — | M2-09 |
| web install (pnpm also checks every locked version against `minimumReleaseAge`) | `pnpm --dir web install --frozen-lockfile` | web | §5.16 |
| web typecheck / lint / test | `pnpm --dir web typecheck` / `lint` / `test`. Lint includes the local rule `orange/no-hardcoded-ui-text` (hard-coded UI text in TSX, §5.13); `test` runs the rule's `node:test` suite (`test:rules`) before the workspace tests | web | §5.13 |
| web build, mock backend and pseudo-locale never shipped | `pnpm --dir web build` + grep of `web/app/dist` for `createMockBackend\|orange\.mock\|en-XA` | web | |
| licenses (web deps) | `python3 scripts/check_licenses.py --only web` | web | D12 |
| web layout screenshots (pseudo-locale `en-XA` + `zh-CN`, two viewports; fails on overflow / clipped text / raw message keys) | `pnpm --dir web screens` (Playwright; locally `ORANGE_SCREENS_CHANNEL=chrome`, CI installs chromium) | web-screens | §5.13 |
| eval regression gate (compares rule-based metrics with the base today, can evaluate prompts in replay mode once recordings are committed) | `python evals/run.py all --runtime demo --offline [--baseline …]` + `.github/scripts/eval_gate.py` | eval-gate (PRs) | §5.14 |
| real-model regression gate (small sample, real models, live literature; blocks only what got worse than the base beyond the tolerance). Routing comes from the configured models (Orange has no built-in routing): catalog/preset setting changes take effect, but a change of which model a role uses is measured only by changing the config variable | `python evals/run.py $SETS --runtime real --limit $LIMIT [--baseline … --tolerance …]` + `.github/scripts/eval_gate.py --tolerance` | evals-pr (PRs, same gated paths) | §5.14 |
| weekly full eval (real models, live literature, monthly budget guard) | `python evals/run.py all --runtime real [--baseline …]` + `.github/scripts/evals_weekly.py` | evals-weekly (weekly, manual) | §5.14 |
| nightly real-model smoke (init → direction → verify one point with a cheap real model) | `.github/scripts/nightly_smoke.py run --runtime real` + `.github/scripts/evals_weekly.py` (preflight `--profile smoke`, budget, ledger) | real-model-smoke (nightly, manual) | §5.14 |
| slow tests (DBOS crash recovery P0-2, subprocess servers; includes the offline demo smoke end-to-end test) | `uv run --frozen pytest -m "slow and not live"` | nightly | §5.14 |
| next upstream pydantic-ai-slim + harness | trial lock + runtime contract tests (P0-3) | upstream-canary (weekly) | D2 |

`ruff format --check` is not a gate yet (35 files would be reformatted on 2026-11-27); turn it on
after one repo-wide `ruff format` commit.

### Hard-coded UI text (§5.13): allow-lists and exceptions

Every user-facing string goes through `content/locales/{en,zh-CN}` (`msg()`/`t()` in Python, `t()` in
the web). Two checks enforce it, with the **same token allow-list**: after removing Rich markup and
`{…}`/`%s` placeholders, a token is allowed when it has no letter (numbers, punctuation, symbols,
emoji), is code-like (contains one of `/ \ = _ ~ @ $ # < > { } | ``, a digit, or a `.`/`:` between
word characters — `rank=8`, `~/.ssh/id_ed25519`, `v1.2`, `cli.json`, `provider:model`), or is a
product/standard name (Orange, JSON, CSV, PDF, URL, DOI, ORCID, BibTeX, LaTeX, TeX, Python, HTTP, API,
ID, R, arXiv, OpenAlex, Crossref …). A text is a violation when any token is not allowed.

* **Python** (`scripts/check_ui_strings.py`): scans the CLI/server output sinks (`state.text/note`,
  `*.print`, `typer.echo/…`, Rich `Text/Table/Panel/Rule/Prompt`, server `message/detail/hint/title/
  summary` dict values without a `code` key) and the core report builders (`lines/out/parts/md/buf`
  `.append/.extend`, `fh.write`) of modules that import `t`/`error_message`. Not sinks: logging,
  exception constructors (the catalog `errors.<code>` is shown), FastAPI/Pydantic `description/help`,
  docstrings, `msg()/t()/label()/error_message()` args. Exception: `# i18n: allow — <reason>` on the
  line (a pragma without a reason is itself a violation); on a function's `def` line it exempts the
  whole function — used for English prompt-input builders (prompts are English by design, plan §5.13).
  TeX source (`%` comments, `\section` commands) is not UI text.
* **Web** (`orange/no-hardcoded-ui-text`, `web/eslint-rules/`): literal JSX text, literal children
  (incl. `?:` branches and the right of `&&`/`||`) and user-visible props (`title`, `placeholder`,
  `alt`, `label`, `aria-*`, `hint`, `legend`, `description`, `message`, `heading`, `subtitle`,
  `caption`, `emptyText`, `valueText`). Exempt: text in `<code>/<pre>/<kbd>/<samp>/<var>` and in an
  `aria-hidden="true"` element (decorative glyphs). Exception:
  `// eslint-disable-next-line orange/no-hardcoded-ui-text -- <reason>`; avoid it.

Prefer moving the text to the catalog over an exception. Server messages shown in the UI render the
catalog key (`tryT('errors.'+code) ?? message`, `tryT('venues.import.'+code, params) ?? message`), not
the server's English fallback.

## 2. Workflows (`.github/`)

* **`workflows/ci.yml`**: on push to `main`, every pull request and manual dispatch.
  * `python`: matrix `ubuntu-latest` + `macos-latest` (the two M1 platforms, §5.16). Python comes from
    `.python-version` (3.12) via uv. Uploads the license report as an artifact.
  * `tex` (`tex (ubuntu-latest)`): the real TeX compiles. The `python` job installs no TeX, so there
    every `needs_tex` test is skipped and every `uses_tex` test takes its branch without TeX (markers:
    `orange_core.testing_tex`, `docs/dev/WRITING.md` §6). Before this job those compiles had only
    ever run on the development Mac (TeX Live 2026). Steps:
    1. checkout and setup-uv as in `python` (pinned, `persist-credentials: false`, uv cache keyed on
       `uv.lock`);
    2. TeX Live from the runner's Ubuntu archive, the packages as they are that day (`TEX_PACKAGES` in
       the job's `env`): `apt-get install --no-install-recommends latexmk texlive-latex-base
       texlive-latex-recommended texlive-latex-extra lmodern texlive-xetex texlive-luatex
       texlive-lang-chinese texlive-bibtex-extra texlive-fonts-recommended texlive-publishers cm-super unicode-data biber
       latex-cjk-common latex-cjk-chinese-arphic-gbsn00lp latex-cjk-chinese-arphic-bsmi00lp` (before
       biber: 45 .deb files, 415 MB to download, 984 MB installed). Since 2026-12-10 the **.deb files
       are cached**; the cache never decides what is installed.
       * Why: the archive mirror (`azure.archive.ubuntu.com`, from the runner's
         `/etc/apt/apt-mirrors.txt`) is fast on one run and very slow on the next. The same 415 MB took
         36 s (11.5 MB/s; run 47341807875, 2026-12-04 13:14 UTC), 24 min 19 s (284 kB/s; run
         46718446932, 2026-12-01: 29.5 of the job's 40 min) and had not arrived after 40 min (about
         65 kB/s; run 47257630191, 2026-12-04 03:14, cancelled at the job's limit while fetching
         `texlive-lang-chinese`, 129 MB). Unpacking and the triggers (`tex-common`: `mktexlsr`,
         `updmap-sys`, the formats; fontconfig) took about 70 s in every run, and the man-db trigger
         nothing (its `auto-update` flag is removed first). So the time goes into the download: a smaller
         dpkg footprint (e.g. a `path-exclude` for `/usr/share/doc`) would save seconds, not minutes, and
         the package list cannot shrink without losing what the tests load.
       * How (steps `tex-plan`, `tex-cache`, `tex-install` and the save step): `apt-get update`; then
         `apt-get install --print-uris -o Acquire::ForceHash=SHA256` (without the option apt prints
         MD5 sums) lists the .deb files the install will fetch, with size and SHA256 from the index that
         `apt-get update` has just checked against the archive's signature (`$RUNNER_TEMP/tex-debs.list`).
         The cache key is `tex-debs-v1-<codename>-<arch>-` plus 16 hex digits of that list's SHA256.
         `actions/cache/restore` restores the entry with that key, or else the newest one with the prefix
         (an older list: the unchanged files still serve). Each listed file found in the cache is copied
         into `/var/cache/apt/archives` and the root-owned copy's SHA256 is compared with the list; a
         mismatch is removed with a warning and downloaded (symbolic links are ignored). This check is
         ours because apt takes a file already in its archive folder when only its **size** matches
         (`pkgAcqArchive::QueueNext` in apt's `acquire-item.cc`), and dpkg checks no signature. Then
         `apt-get install --download-only` fetches the rest (apt checks every download against the
         index); for a new key the listed files are copied to `$RUNNER_TEMP/tex-debs` and
         `actions/cache/save` stores them at once, before the tests, so a failing test does not lose
         them; then `apt-get install`. The two cache steps are `continue-on-error` with a 10-minute
         limit, and a stalled cache download is cut after 5 minutes per 128 MB segment
         (`SEGMENT_DOWNLOAD_TIMEOUT_MINS`): a cache problem only means the job downloads, as before.
         The log and the job summary say how many files came from the cache and whether the key hit.
       * What the cache can and cannot do: it only changes where the bytes come from. A corrupted or
         poisoned entry (whoever can write this repository's Actions cache) can at most make the job
         download again; it cannot change a package. Pull requests read `main`'s entry and write their
         own (GitHub's cache scopes); one entry is about 415 MB; an entry unused for 7 days is evicted.
         To start over, bump `v1` in the key or delete the entry (`gh cache list`, `gh cache delete`).
       * Time: with the cache the job takes about 6 minutes (install about 1.5 min, TeX tests about
         3 min, provenance evals about 20 s). Without it (first run, a changed archive state with no
         older entry, or after 7 days without a CI run) it is the download plus that, so the job's
         limit is 45 minutes (40 before): the 2026-12-01 mirror (24 min) fits with margin; a mirror at
         65 kB/s (about 1 h 45 min for 415 MB) fits in no sensible limit, only the cache avoids it.
       Why each package:
       `lmodern` is what `article-en` loads and only a *Recommends* of `texlive-base`; `texlive-xetex`
       + `texlive-lang-chinese` (pulls `texlive-lang-cjk`: xeCJK) give ctex and the Fandol fonts of
       `article-zh-cn`; `texlive-bibtex-extra` holds `gbt7714`, the Chinese template's BibTeX fallback;
       `texlive-fonts-recommended` holds ZapfDingbats (`pzdr.tfm`), which hyperref loads under XeTeX
       (without it every XeLaTeX build stops in `mktextfm pzdr`); `unicode-data` holds
       `ScriptExtensions.txt`, which luaotfload reads when it loads (without it `lualatex` stops with
       "Failed to load luaotfload module multiscript"); both were found missing by the job's first run;
       `texlive-publishers` (since 2027-01-02) holds the classes of journals and conferences that the tests of official
       templates import; they compile without the fonts of `texlive-fonts-extra`, `acmart` then with those of
       `cm-super` (a package of its own in Ubuntu);
       `texlive-luatex` brings luaotfload, without which Debian's `lualatex` link (shipped by
       `texlive-latex-base`) cannot run the LuaLaTeX test; `biber` (added 2026-12-04) runs the Chinese
       template's first choice, `biblatex-gb7714-2015` with biber — Debian's `texlive-bibtex-extra` holds
       biblatex and biblatex-gb7714-2015, and the archive's `biber` matches its biblatex — so the biber
       pass (and its recorder check) is compiled somewhere: the development Mac's biber does not start, and
       there the `gbt7714` fallback is used. With biber working, every Chinese paper of this job (the
       provenance evals' zh-CN papers included) takes biblatex-gb7714-2015, unlike local runs on the
       development Mac; the `gbt7714` BibTeX fallback that users without a working biber get is compiled
       here by `test_tex_build.py::test_a_chinese_paper_falls_back_to_gbt7714_when_biber_does_not_run`,
       which makes biber count as broken (`engine._program_works`) and asserts the fallback style and a
       clean build. `latex-cjk-common` + `latex-cjk-chinese-arphic-gbsn00lp` / `-bsmi00lp` give CJKutf8
       and the Arphic Type 1 fonts (`gbsn` simplified, `bsmi` traditional) that an English paper with
       Chinese characters loads (`docs/dev/WRITING.md` §5); Debian ships these apart from
       `texlive-lang-chinese`, so they are named explicitly. Not installed: poppler-utils (nothing calls
       `pdftotext`; PDF text is read with pypdf, CID fonts without
       `/ToUnicode` — Fandol — through Orange's tables of the Adobe collections, `docs/dev/WRITING.md`
       part 3 §2);
    3. a check that `latexmk pdflatex xelatex lualatex luaotfload-tool bibtex biber kpsewhich` are on `PATH`
       and `kpsewhich` finds the template files (`lmodern.sty`, `natbib.sty`, `ctexart.cls`, the Fandol
       fonts, `gbt7714.sty`, `pzdr.tfm`, `ScriptExtensions.txt`, `biblatex.sty`, `gb7714-2015.bbx` /
       `.cbx`, and the CJK files `CJKutf8.sty`, `c70gbsn.fd`, `gbsnu4e.tfm`, `gbsnu4e.pfb`, `c70bsmi.fd`,
       `bsmiu4e.tfm`, `bsmiu4e.pfb`). It prints the versions (`biber --version` must succeed: a biber that does not start
       would make the biber test fail under `ORANGE_REQUIRE_TEX=1`, `orange_core.testing_tex`) and the TeX
       trees the recorder check accepts;
    4. `luaotfload-tool --update`: the font name database is built here, not inside a test's 120 s
       timeout;
    5. `uv sync --all-packages --frozen`, then
       `ORANGE_REQUIRE_TEX=1 uv run --frozen pytest -m "(needs_tex or uses_tex) and not needs_pandoc and not live" -q -rs`
       (pandoc is never installed on CI):
       only the marked tests (67 cases on 2026-11-29, with the Fandol and Japanese CID-font tests). `ORANGE_REQUIRE_TEX=1` makes a marked test whose
       programs are missing fail, reports a marked test skipped for any other reason as failed, and
       turns a test module skipped as a whole into a collection error; no test selected is pytest exit
       code 5. So the job cannot pass by not compiling;
    6. `uv run --frozen python evals/run.py provenance provenance-review --runtime demo --offline`, then a
       check of its `summary.json` for **both** sets: every paper built (`builds_ok` = `papers`, no
       `papers_failed`, `papers_unbuilt`, `builds_without_tex`) and measured on its PDF
       (`printed_from_pdf` = `papers`), and for `provenance-review` every paper revised by the review job
       (`papers_unrevised` = 0). The harness already fails on the two `unsourced_numbers` gates.

    `ubuntu-latest` was Ubuntu 26.04 with TeX Live 2025 (Debian packaging) at the job's first run on
    2026-11-29, not 24.04 with TeX Live 2023 as first assumed; the notes below were written for TeX Live
    2023 and hold for 2025 where they concern `openin_any` and the Debian layout. It differs from TeX Live 2026 in ways the
    tests take into account: `openin_any=p` is still honoured (absolute and `..` names are refused
    before they are opened; the recorder tests run TeX with `openin_any=a`, WRITING.md §6), and the
    Debian tree layout (`/usr/share/texlive`, `/usr/share/texmf`, `/var/lib/texmf`, `/etc/texmf`,
    fonts in `/usr/share/fonts`) was read from the noble packages and needs no change of the recorder's
    rules (WRITING.md §6). When GitHub moves `ubuntu-latest` to a newer Ubuntu, the job gets that
    release's TeX Live; the packages keep their names.

    **First run (2026-11-29, run 46299723148): 8 of 65 failed**, all XeLaTeX and LuaLaTeX compiles, because
    `texlive-fonts-recommended` and `unicode-data` were missing (see step 2); the pdfLaTeX compiles and the
    recorder rules passed on the Debian layout. Before that, on the development Mac
    on 2026-11-29: its two check scripts (steps 3 and 6, taken from the YAML) and the test selection of
    step 5 passed against TeX Live 2026; the apt steps were not run, because Docker Desktop is installed
    there but its engine was not running, so no `ubuntu:24.04` container was available. To check the job
    locally once Docker runs, mount a copy of the repository, never the original or the home folder
    (`mkdir /tmp/orange-tex && git archive HEAD | tar -x -C /tmp/orange-tex`, plus uncommitted changes
    if they are what you check), then in `docker run --rm -it -v /tmp/orange-tex:/src -w /src
    ubuntu:24.04 bash`: `apt-get update && apt-get install -y --no-install-recommends ca-certificates
    curl git` and the job's step 2 as root (only `apt-get install -y --no-install-recommends` of
    `TEX_PACKAGES`; the cache steps need GitHub's cache service); then a non-root user like the
    runner's (`useradd -m runner`, `chown -R runner /src`, so that file-permission tests behave as
    there), uv `UV_VERSION` for it
    (`curl -LsSf https://astral.sh/uv/<UV_VERSION>/install.sh | sh`) and steps 3–6 as that user.
  * `web`: Node `NODE_VERSION` + pnpm from `"packageManager"` in `web/package.json` (12.18.0).
  * `web-screens` (plan §5.13 "用伪语言构建后截图，检查中文的换行和排版"): ubuntu, 20 min. A **gating**
    job (no `continue-on-error`). Same pinned actions as `web`; frozen install; `pnpm --dir web
    --filter @orange/app exec playwright install --with-deps chromium` plus `fonts-wqy-zenhei` (a CJK
    font, so the zh-CN shots are not tofu); `pnpm --dir web screens`; uploads `web/app/screens/` as the
    artifact `web-screens` (`if: always()`, 14 days). The only new dependency is `@playwright/test`
    (Apache-2.0, exact-pinned, ≥7 days old).
    **Run locally:** `ORANGE_SCREENS_CHANNEL=chrome pnpm --dir web screens` uses the installed Google
    Chrome (no browser download); without the channel it uses Playwright's bundled chromium (install
    once with `pnpm --dir web --filter @orange/app exec playwright install chromium`). It is opt-in in
    `scripts/check_all.sh --screens`, never part of `pnpm --dir web test` or `pytest`.
    The spec (`web/app/e2e/screens.pw.ts`) starts the mock dev server with `VITE_ORANGE_PSEUDO=1`,
    sets `localStorage['orange.locale']` and screenshots every top-level route plus the explore job
    detail (`explore/J0003`) in `en-XA` and `zh-CN` at 1280×800 and 1024×768
    (`screens/<locale>/<width>/<page>.png`). After the page settles it asserts `<html lang>` equals the
    requested locale and, for `en-XA`, that the body actually contains `⟦` — so a reused dev server
    started without `VITE_ORANGE_PSEUDO=1` fails loudly instead of producing English screenshots that
    pass. `settle()` also awaits `document.fonts.ready` (the CJK font on CI). The in-page detector
    (`web/app/e2e/detector.ts`) **fails** on: (a) horizontal page overflow
    (`documentElement.scrollWidth > innerWidth + 1`); (b) clipped UI text — a visible
    `button/a/label/th/summary/legend/h1-h3/[role=tab]/[role=menuitem]/nav */.badge` with hidden/clip
    overflow-x or ellipsis (or nowrap in a hidden-overflow parent) and `scrollWidth > clientWidth + 1`,
    unless it or an ancestor has `data-truncate-ok` (only for intentional truncation of **user data**
    such as names, titles, paths and conversation titles — never catalog text); (c) a visible text node
    that is a raw message key (`web.…`, `common.…`, `points.…`, …) = a missing translation.
    **Clipping reported only on Linux is a real layout bug for Linux users: fix it (wrapping, `min-w-0`,
    flexible widths), do not suppress it.** **Report-only** in `en-XA`: visible ASCII words (≥3 letters)
    without pseudo accents — possible hard-coded text, but mostly fixture data. Findings go to
    `screens/report.json` + `summary.txt`.
    The pseudo-locale `en-XA` (`web/app/src/i18n/pseudo.ts`) is generated from `en` at run time (never a
    committed catalog): ASCII letters → accented look-alikes, ~38 % padding, wrapped `⟦ … ⟧`; argument
    names, `#`, plural/select keywords and tags are untouched, so it still formats with the same values.
    It exists only with `VITE_ORANGE_PSEUDO=1`; the production build grep rejects `en-XA`.
* **`workflows/tex-docker.yml`**: paper builds in the TeX Live Docker image (D10's second engine). Orange
  itself never pulls the image (a build only uses one that is present; the user starts the download with
  `orange component install texlive`), so the workflow does: checkout and setup-uv as in `ci.yml` (actions
  pinned by commit SHA, `persist-credentials: false`, `permissions: contents: read`), `uv sync --all-packages
  --frozen`, the image reference from `orange_core.papers.engine.docker_image()` (so the test uses exactly
  the image a user would get), `docker pull`, the digest printed, then `ORANGE_REQUIRE_DOCKER_TEX=1 uv run
  --frozen pytest -m needs_docker_tex -q -rs` (`packages/orange-core/tests/papers/test_tex_docker.py`: the
  English template with pdfLaTeX + BibTeX and the Chinese one with XeLaTeX + biber build, the image digest
  is reported and recorded, two builds give the same PDF). With that variable a skipped `needs_docker_tex`
  test fails (`orange_core.testing_tex`). A tool probe test runs every tool the builds use in the
  sandbox (`test_every_tool_runs_in_the_build_sandbox`); on failure the last lines of stdout and stderr
  pinpoint the tool that broke. Triggers: weekly (Monday 03:41 UTC), manual dispatch, and pushes /
  pull requests that change the build (`papers/{engine,build,_texpass,recorder,sanitize}.py`,
  `components/definitions.py`, `testing_tex.py`, `content/templates/**`, the tests, the workflow).
  The pytest run uses ``--basetemp`` so that build outputs are predictable; on failure an
  ``upload-artifact`` step uploads ``**/build/**`` from that directory (retention 7 days). The image is
  about 2.6 GB and linux/amd64 only. **There is no Docker daemon on the development machine**: the
  workflow's first GitHub run is the first time these builds run against the real image (added
  2026-12-04).
  * `eval-gate` (PRs only): runs when the PR touches `content/{prompts,skills,catalog,kb-venues}/`,
    `orange_core/prompts.py`, `orange_core/points/scoring.py`, `orange_core/models/{presets,roles,routing,catalog}.py`,
    prompt text that lives inline in Python (`orange_core/explore/` incl. `services.py`
    `DEFAULT_USER_PROMPT`, `orange_core/venues/assess.py`, `orange_runtime/{chat,runtime}.py`,
    `orange_server/routes/chat.py` orchestrator instructions), the code the gold sets measure
    (`orange_core/{explore,literature,questions}/`), `evals/`, or the gate's own machinery
    (`.github/scripts/eval_gate.py`, `.github/scripts/evals_weekly.py`, `ci.yml`, `evals-pr.yml`). The
    one authoritative list is `GATED_PATTERNS` in `.github/scripts/eval_gate.py` (both `ci.yml` and
    `evals-pr.yml` classify with it); prefer moving inline prompt text into `content/prompts/`, and a new
    inline prompt elsewhere must be added to `GATED_PATTERNS` in `.github/scripts/eval_gate.py`.
    `UNGATED_PATTERNS` excludes `evals/human/` (the monthly blind-review records are committed every
    month and nothing measures them, so they must not start a paid run). A change to the gate's own
    machinery runs **both** gates (the offline demo gate and the real-model PR gate).
    How it decides (plan §5.14 "worse than main"): it runs
    `uv run python evals/run.py all --runtime demo --offline --out DIR` on the PR's base commit (in a
    `git worktree`), then on the PR with `--baseline <base summary.json>`. The harness exits 1 for *any*
    failing gate or erroring set, including ones the base fails just the same, so that exit code is not
    the verdict. `.github/scripts/eval_gate.py` compares the two `summary.json` files and fails the job
    only for:
    1. a regression reported by the harness (a gated metric worse than on the base);
    2. a gate that passed on the base and fails (or can't be computed) on the PR;
    3. a set that ran on the base and errors or disappears on the PR;
    4. no PR summary although the base produced one (the PR broke the harness).

    Warnings, not enforced: gates that fail on the base too, sets that error on the base too, new sets
    or gates, skipped sets, and every `baseline_not_compared` entry of the PR's `summary.json` (the
    harness could not compare a set, because the gold-set version, the item sample or the literature
    mode differs, because the PR's fixture header acknowledges that it replaces the base's recording
    (`replaces`: digest → why; a re-recording without it is compared, `evals/README.md`), or an
    LLM-judged metric got worse under the demo runtime). Without a baseline (base
    has no harness, can't be installed, or produced no summary) nothing is enforced. The job summary
    always shows the PR's eval report and the decision, also when the job fails.

    **What the gate measures, and what not.** All three literature sets (`citation-fake`,
    `novelty-prior`, `novelty-fresh`) replay recorded HTTP fixtures (`evals/fixtures/http/`), and the
    LLM calls go to the scripted demo runtime: no network, no keys, no cost. The demo outputs don't
    depend on prompt text, so the LLM-judged metrics (`novelty-fresh` `false_refutation_rate`,
    `ask-or-not` `ask_recall`, the four `score-stability` spreads) are reported as `info` and are
    **never compared with the base**. **A prompt change is therefore not evaluated by the PR gate.** It
    still runs on prompt changes, because it checks that the pipelines and the harness still work.
    What it enforces is the rule-based gates: the citation gate (`citation-fake` `detection_rate`,
    `false_reject_rate`) and retrieval (`novelty-prior` `recall_at_10`). The PR's `summary.md` says so
    at the top, and the decision repeats it in its notes. Once recordings are committed under
    `evals/fixtures/llm/<set>/`, the gate can run `python evals/run.py all --runtime replay`
    to enforce LLM-dependent metrics offline. Changed requests require fresh recordings. Record
    each set with `python evals/run.py <set> --runtime real --offline --record-llm`
    ([recording instructions](../../evals/README.md)). No LLM recordings are committed yet, so
    the PR gate still uses the demo runtime. Prompts and model defaults are measured with real models:
    `evals-weekly.yml` (below), dispatched on the PR branch if needed, or the manual small-sample run
    in `evals/README.md`.

    State on 2026-11-29 (`uv run python evals/run.py all --runtime demo --offline` on the working tree):
    `citation-fake` passes both gates (detection 1.0, false reject 0.0); `novelty-prior` `recall_at_10`
    is 0.2 offline (gate 0.8; the offline replay has no abstracts, so the local ordering of the novelty
    lookup cannot act — live it is 1.0 on the development set, `docs/dev/NOVELTY-RETRIEVAL.md`), so the
    harness exits 1; `novelty-fresh`, `ask-or-not` and `score-stability` run
    with their gates as `info` (novelty-fresh's replay misses 6 OpenAlex list calls its fixture
    declares as not recorded yet, `docs/dev/NOVELTY-RETRIEVAL.md` §4.4); `provenance` is skipped until
    M1b. The PR that brings this state reports novelty-prior 0.3 → 0.2 as a regression (re-recorded
    fixture, compared on purpose) and needs an explicit acceptance in its review. Once that state is
    on `main`, the recall failure is a warning on every gated PR, and the gate blocks only PRs that
    make a rule-based result worse.
* **`workflows/evals-weekly.yml`**: the weekly full eval of §5.14 ("另外每周跑一次全量评测"),
  Saturdays 02:17 UTC (10:17 Beijing), plus manual dispatch (input `dry_run`: check configuration,
  keys and budget only). It runs `uv run --frozen python evals/run.py all --runtime real` against
  the live literature APIs with the models configured below. This is the run that measures prompts
  and model defaults. The decisions are made by `.github/scripts/evals_weekly.py`:
  1. **Preflight.** The run's `~/.orange/config.toml` (a temporary `ORANGE_HOME`) comes from the
     repository **variable** `ORANGE_EVALS_CONFIG_TOML`. The keys come from repository **secrets**
     `ORANGE_SECRET_<ID>`. The run is **skipped, green, with a notice or warning** when the variable
     is not set, when no key is set, or when a provider routed in `[models.roles]` / `[models.panels]`
     has no key; nothing is installed and nothing is called. The job **fails** on a misconfiguration:
     invalid TOML, a route to a provider that is undefined, disabled or `kind = "local"`, or a key id
     the workflow doesn't pass. Roles the sets need but the config doesn't route
     (`direction_clarifier`, `novelty_critic`, the `judge` panel, `venue_assessor` → venue-tier) are
     warnings: the harness skips those sets.
   2. **Monthly eval budget guard** (§5.14 eval budget) — **one budget shared by all paid eval
      workflows** (`PAID_WORKFLOWS` in `evals_weekly.py`: `evals-weekly.yml`, the `real-model-smoke` job
      of `nightly.yml`, `evals-pr.yml`). It reads every registry workflow's earlier runs in the current
      UTC month through the API (`actions: read`), one collect pass per workflow using that workflow's
      artifact names (`<prefix>-started` / `<prefix>-summary`). Each run's `ledger.json` holds what it
      spent. A run that started the paid step but left no ledger (cancelled, timed out) is charged its
      **own workflow's** estimate: max(registry default, the most expensive measured charge of that
      workflow this month); for the current workflow the configured estimate variable replaces the
      registry default (weekly `ORANGE_EVALS_RUN_ESTIMATE_CNY` 30, nightly
      `ORANGE_SMOKE_RUN_ESTIMATE_CNY` 3, PR `ORANGE_EVALS_PR_RUN_ESTIMATE_CNY` 15). The run starts only
      if spent + estimate ≤ `ORANGE_EVALS_MONTHLY_BUDGET_CNY` (default 300, shared); otherwise it is
      skipped with a warning until next month. If the earlier runs can't be read, the step fails and
      nothing runs (fail closed). A workflow's run list may return 404 (it has never run, or is not yet
      on this branch): that is counted as zero runs, but accepted only if at least one other registry
      workflow's run list was read successfully in the same pass (proving the token and endpoint work);
      if every workflow 404s, the guard fails closed. LLM calls without a catalog price are charged at
      least the estimate.
      Limits: the guard sees only these workflows' runs, not real-model evals run by hand (pay those
      from the same budget); **two runs starting at the same moment can overshoot the budget by one
      estimate** (the guard decides only whether a run starts). It also can't stop a run mid-way:
      `evals/run.py` has no cost limit, so the eval step's 150-minute timeout is the only bound on one
      run. Nightly and PR pass `--no-baseline` (the baseline is a weekly concept).
  3. **Baseline and verdict.** `--baseline` is the newest archived `summary.json` of a full real run
     on the default branch, with `--tolerance ORANGE_EVALS_TOLERANCE`. Runs dispatched on other
     branches are compared with it but never become the baseline. The job is **red** when the run
     produced no `summary.json`, a set errored (for example more than 10 % failed calls: a bad key or
     an outage), or the harness reports a regression against the baseline. Failing absolute gates
     (today `novelty-prior` recall) get `::error` annotations from the harness and appear in the job
     summary, but they don't turn the run red. `baseline_not_compared` entries and skipped sets are
     warnings.
  4. **Archive.** Artifact `evals-weekly-summary` (90 days) holds `summary.json` (the next run's
     baseline; `runtime_info` records the models) and `ledger.json` (calls, cost, charge). The job
     summary is rendered from `summary.json`. `summary.md` and the per-set reports are not uploaded:
     they quote gold items, including the fabricated references that must not leave `evals/`. Rerun
     an item locally to see it.

  Setup (repository settings → Secrets and variables → Actions):

  * Variable `ORANGE_EVALS_CONFIG_TOML`: the whole `config.toml`. Use exact snapshot model ids from
    `content/catalog/models.json`. There are no keys in it (Orange stores only key ids), and the job
    summary prints its routing. Example, checked against `orange_core.models.routing` on 2026-12-27
    (choose your own models):

    ```toml
    [providers.dashscope]
    kind = "openai-compatible"
    preset = "dashscope"

    [providers.moonshot]
    kind = "openai-compatible"
    preset = "moonshot"

    [providers.zai]
    kind = "openai-compatible"
    preset = "zai"

    [models.roles]
    direction_clarifier = "dashscope:deepseek-v4.1-flash"
    novelty_critic = "zai:glm-5.1"
    judge = "dashscope:deepseek-v4.1-flash"

    [models.panels]
    judge = ["dashscope:deepseek-v4.1-flash", "moonshot:kimi-k3", "zai:glm-5.1"]   # >= 3 models, >= 2 families
    ```
  * Secrets, one per provider used. The name is `ORANGE_SECRET_` plus the key id upper-cased
    (Orange's default key id is the provider id; use the preset id as provider id). The workflow
    passes exactly these names (the cloud presets of `content/catalog/providers.yaml`):
    `ORANGE_SECRET_OPENAI`, `_ANTHROPIC`, `_GOOGLE`, `_DEEPSEEK`, `_MOONSHOT`, `_DASHSCOPE`, `_ZAI`,
    `_MINIMAX`, `_VOLCENGINE`, `_SILICONFLOW`, `_OPENROUTER`, `_XAI`, `_MISTRAL`. Another provider id
    or a custom `key_ref` needs a line in both secret lists of the workflow; the self-test checks that
    the two lists match.
  * Optional variables: `ORANGE_EVALS_MONTHLY_BUDGET_CNY` (default 300, the low end of §5.14's
    300–800 RMB; 0 pauses the run), `ORANGE_EVALS_RUN_ESTIMATE_CNY` (default 30),
    `ORANGE_EVALS_USD_TO_CNY` (default 7.2, as `[budget] usd_to_cny`), `ORANGE_EVALS_TOLERANCE`
    (default 0.05, the sampling-noise allowance of `evals/README.md`).
   * Check the setup with a manual run with `dry_run: true`.

  The nightly smoke and the PR gate have their own config variables (same secret list as above):
  `ORANGE_SMOKE_CONFIG_TOML` (nightly) and `ORANGE_EVALS_PR_CONFIG_TOML` (PR, falling back to
  `ORANGE_EVALS_CONFIG_TOML`). The smoke needs the direction-analysis and quick-verification roles
  routed (`direction_clarifier`, `literature_scout`, `novelty_critic`, the `judge` panel,
  `venue_assessor`); the PR gate needs the PR-set roles (`direction_clarifier`, `novelty_critic`, the
  `judge` panel). Orange's judge panel needs **at least 3 models from at least 2 families**, so the smoke
  config is "the cheapest models that satisfy the panel rule" — one cheap model routed to every
  single-model role, plus a 3-model panel of cheap models. It is not literally one model. Example
  `ORANGE_SMOKE_CONFIG_TOML` (passes `evals_weekly.py preflight --profile smoke`):

  ```toml
  [providers.dashscope]
  kind = "openai-compatible"
  preset = "dashscope"

  [providers.moonshot]
  kind = "openai-compatible"
  preset = "moonshot"

  [models.roles]
  direction_clarifier = "dashscope:deepseek-v4.1-flash"
  literature_scout = "dashscope:deepseek-v4.1-flash"
  novelty_critic = "dashscope:deepseek-v4.1-flash"
  venue_assessor = "dashscope:deepseek-v4.1-flash"
  judge = "dashscope:deepseek-v4.1-flash"

  [models.panels]
  judge = ["dashscope:deepseek-v4.1-flash", "moonshot:kimi-k3", "dashscope:qwen3.8-flash"]  # >= 3, >= 2 families
  ```

  Shared optional variables: `ORANGE_EVALS_MONTHLY_BUDGET_CNY` (default 300, one budget for all paid
  workflows), `ORANGE_EVALS_USD_TO_CNY` (default 7.2). Per-workflow estimate variables:
  `ORANGE_EVALS_RUN_ESTIMATE_CNY` (weekly, 30), `ORANGE_SMOKE_RUN_ESTIMATE_CNY` (nightly, 3),
  `ORANGE_EVALS_PR_RUN_ESTIMATE_CNY` (PR, 15). PR-gate variables: `ORANGE_EVALS_PR_SETS`,
  `ORANGE_EVALS_PR_LIMIT` (8), `ORANGE_EVALS_PR_TOLERANCE` (0.15), `ORANGE_EVALS_PR_GATE_REQUIRED`
  (`true`, case-insensitive, enables strict mode; any other value or none = non-strict).
  venue-tier now joins the weekly run: its gold set is committed (the CCF half, 2026-12-11), so
  `evals/run.py all` includes it. It runs when `venue_assessor` is routed in `ORANGE_EVALS_CONFIG_TOML`
  (a weekly role; if unrouted the preflight warns and the harness skips the set) and records the CCF
  tier baseline. Its OpenReview half is still pending (needs a logged-in OpenReview session), so the
  OpenReview metrics are `null` with `n_openreview = 0` until that half is built; the set is baseline
  only, so it never blocks the run. The guard charges a run without a
  ledger the larger of the estimate and the month's most expensive measured weekly run, so the estimate
  only needs raising if the first real weekly ledger shows a cost above `ORANGE_EVALS_RUN_ESTIMATE_CNY`
  (the default 30 stays).

  Live literature: anonymous use (no contact address, no API key), under the rate limits of
  `orange_core.literature.http` (arXiv 1 request per 3 s and so on). The concurrency group means one
  run at a time, and a run is never retried automatically. A full run sends about the requests of a
  fixture recording, roughly 430 OpenAlex credits (`evals/README.md`). Keyless OpenAlex allows 1000
  credits per day per IP, and GitHub-hosted runners share IPs, so a run can still hit HTTP 429. Those
  source errors show up in the set's notes and failed units, and a set with too many becomes `error`
  (red). A full run makes about 100 LLM calls (the demo run's count). The first ledgers show what
  that costs with the configured models, and from then on the estimate follows the most expensive
  measured run. In a public repository GitHub disables the schedule after 60 days without
  repository activity.
* **`workflows/nightly.yml`**: daily 18:23 UTC (02:23 Beijing). Two independent jobs:
  * `slow-tests`: the slow tests on ubuntu (DBOS crash recovery, subprocess servers), including the
    offline demo smoke end-to-end test (`evals/tests/test_nightly_smoke_demo.py`, marked `slow`). A
    manual dispatch with `live: true` also runs the `live` tests (`ORANGE_LIVE_TESTS=1`, real literature
    APIs, no LLM keys). Never scheduled against live services.
  * `real-model-smoke` (plan §5.14 测试分层 item 4): one cheap real-model end-to-end flow —
    `nightly_smoke.py run --runtime real` drives the installed CLI through init → set a fixed
    well-specified direction → add one fixed point → verify it at `--depth quick` → read it back (it must
    be in a terminal verified-family status with scores) → budget report; finally it cancels jobs still
    waiting for input and stops the server. It fails on a non-zero command, a wait timeout, a failed job,
    a non-terminal point, or (real runtime) no recorded LLM usage / a demo model (a silent demo fallback).
    A clarifier question on the direction is recorded ("asked N questions"), not a failure. It reuses
    `evals_weekly.py` preflight (`--profile smoke`, config from `ORANGE_SMOKE_CONFIG_TOML`) and the shared
    monthly budget guard (`budget --workflow nightly.yml --no-baseline`), and writes its own ledger
    (artifact `nightly-smoke-summary`: `smoke.json` + `ledger.json`, 90 days; started marker
    `nightly-smoke-started`). Missing `ORANGE_SMOKE_CONFIG_TOML` or keys → green skip with a notice.
    Manual dispatch input `smoke_dry_run` checks configuration/keys/budget only. Secrets reach only the
    smoke step; live literature with the default `keywords_only` privacy. Job timeout 45 min.
* **`workflows/evals-pr.yml`**: the real-model regression gate (plan §5.14 回归门禁), job `real-gate`,
  check name **"real-model regression gate (§5.14)"**. On `pull_request`
  (opened / synchronize / reopened / ready_for_review), **no `paths` filter** (a required check always
  reports); never `pull_request_target`. Concurrency `evals-pr-<PR number>`, `cancel-in-progress: false`
  (never cancel a paid run). It classifies with the authoritative `GATED_PATTERNS` in `eval_gate.py`
  (`--changed-since`). Decision order, each a green skip with a notice + summary line: not gated →
  draft → fork/Dependabot (the PR **author**, `github.event.pull_request.user.login`, not `github.actor`,
  which changes when a human re-runs) → preflight not configured → over budget. **Strict mode**
  (`ORANGE_EVALS_PR_GATE_REQUIRED` takes `true`, case-insensitive; any other value or no value means
  non-strict) fails a gated non-draft PR that was not evaluated (fork, not configured, over budget).
  Config: `ORANGE_EVALS_PR_CONFIG_TOML` else `ORANGE_EVALS_CONFIG_TOML` (preflight `--profile pr`).
  Routing comes from the configured models (Orange has no built-in routing, `resolve_role` raises
  `models.role_unset`): catalog/preset setting changes take effect in the run, but a change of which
  model a role uses is measured only by changing the config variable; a providers-only config is skipped.
  Run: base commit (`git worktree`) then PR, each with its **own `ORANGE_HOME`**
  (`orange-home-base` / `orange-home-pr`, so the base run's spend/caches cannot change the PR result) and
  `--quiet`, `evals/run.py $SETS --runtime real --limit $LIMIT` (live literature),
  `eval_gate.py --tolerance $TOL` decides; always a ledger
  (`evals_weekly.py ledger --workflow evals-pr.yml --summary <base> --summary <pr>`) and the archive
  `evals-pr-summary` (the two `summary.json` + `ledger.json`; **not** `summary.md`). Secrets only in the
  two eval steps' env. Variables (defaults): `ORANGE_EVALS_PR_SETS` (`ask-or-not score-stability
  novelty-fresh`, each validated against `SET_NAMES`), `ORANGE_EVALS_PR_LIMIT` (8),
  `ORANGE_EVALS_PR_TOLERANCE` (0.15 — with the default `--limit 8` one flipped item moves a set-level rate
  by 0.125, so sampling noise of one item does not block and two items do; provisional, to be calibrated
  from the first real runs (compare base-vs-base noise) and set via `ORANGE_EVALS_PR_TOLERANCE`),
  `ORANGE_EVALS_PR_RUN_ESTIMATE_CNY` (15).
* **`workflows/upstream-canary.yml`**: Mondays 01:41 UTC. See §4.
* **`workflows/venue-refresh.yml`**: monthly on the 2nd, 03:17 UTC, and manual dispatch. Runs
  `orange-venue-builder refresh --all --auto-only --no-llm` (OpenAlex only, CC0; no keys, a throwaway
  `ORANGE_HOME`) and uploads the drafts and review checklists as the artifact `venue-drafts` (30 days).
  It never edits `content/kb-venues`, commits, pushes or opens a pull request: a maintainer reviews the
  drafts and opens the PR by hand (plan §5.21, `docs/dev/VENUES.md` §6–7). The step summary carries
  the log; the job fails when a profile could not be refreshed.
* **`workflows/install-test.yml`**: the installation test of M0 P1-7 (§5.16): monthly on the 1st,
  03:41 UTC (11:41 Beijing), and manual dispatch (input `python`: `managed` | `any`). It checks the
  exit criterion of P1-7, **download to a finished `orange init` within 10 minutes**, on fresh hosted
  runners, and reports the installed size (there is no size limit: the 300 MB target of §5.16 was
  dropped on 2026-11-29):
  1. `build` (ubuntu-24.04): `scripts/build_release.sh` (web UI, five wheels, `requirements.txt` with
     hashes, `install.sh`, SHA256SUMS), packed with `packaging/{install.sh,install_test.sh,measure_install.py}`
     into the artifact
     `orange-install-kit` (a tarball, so LF line endings and modes reach the Windows runner unchanged).
  2. `install` (ubuntu-24.04, macos-latest = macOS 26 arm64): only the kit, no checkout and no
     setup-uv, as a new user would have. `packaging/install_test.sh` (packaging/README.md §6) runs
     `install.sh --source <kit>/dist` with `HOME` under `安装测试/测试用户 张三` (Chinese characters and a
     space), no uv on `PATH` (the installer downloads its pinned uv) and `UV_PYTHON_PREFERENCE=only-managed`
     (uv downloads Python, as on a fresh Mac; on Ubuntu 24.04 a fresh machine would use the system
     Python 3.12.3, so the measured time is an upper bound there), then `orange init` in
     `我的 研究/检索增强生成`, `orange doctor`, a demo session (`ORANGE_RUNTIME=demo`: no keys, no LLM
     calls), the web UI, and `orange self check` / `orange self update --dry-run` / `orange self backup`
     against a local release list (nothing downloaded or installed), and measures the installed size.
     Orange is installed into `~/.orange/runtime/env` (hash-checked) and `~/.local/bin/orange` must link
     to it. Fails on any failed
     step or when download → init exceeds `MAX_SECONDS` (600). The size is reported, never gated. Artifact
     `install-report-<os>` (90 days): `report.json`, `report.md`, size reports, one log per step.
  3. `install-wsl` (windows-latest = Windows Server 2025): `Vampire/setup-wsl` installs Ubuntu-24.04 on
     **WSL2** and the same test runs there as an unprivileged user (`tester`; root only creates it and
     copies the report out). The step fails if the kernel is not a WSL2 kernel. `WSLENV` passes the
     Windows paths of the kit and the report folder, translated (`/p`).
  4. `install-mirror-cn` (ubuntu-24.04, `continue-on-error`): the same test through
     `install.sh --mirror cn` (TUNA PyPI, npmmirror Python builds, uv wheel from TUNA). Informational:
     its time is a warning only (limit 1800 s), because GitHub's runners are outside mainland China. It
     shows that the mirror path works and that the mirrors hold every pin; it does not measure a
     mainland network.
  5. `report`: `.github/scripts/install_report.py` turns all `report.json` files into one table (job
     summary, artifact `install-test-report`).

  **WSL on GitHub's runners (checked 2026-11-28).** The Windows Server 2025 images (`windows-latest`,
  image 20261123/20261124) list "Windows Subsystem for Linux (Default, WSLv2) 3.0.5.0" next to WSLv1,
  and the CI of `Vampire/setup-wsl` installed Ubuntu-24.04 on WSLv2 on windows-2022, windows-2025 and
  windows-latest in its scheduled run of 2026-11-27 (all green; also every day before). So WSL2 works
  there, not only WSL1. Limits of this leg, compared with P1-7's "Windows 11 (WSL2)": it is Windows
  Server 2025, not a Windows 11 desktop; the Windows side has no Chinese user profile (only the Linux
  home inside WSL has a Chinese path: Linux user names cannot contain Chinese characters, so a Chinese
  Windows user name only matters for files under `/mnt/c/Users/<名字>/`); a workspace on the Windows
  drive (`/mnt/c`, the 9p file system of WSL2) is not tested (`orange doctor` warns about it as a
  network file system, `storage.network_fs`). Mainland-China networks are not tested by any leg.

  **State on 2026-11-28** (`packaging/install_test.sh` on the development Mac, macOS 27.2.1 arm64; the
  workflow itself has not run yet, because nothing was pushed): download → init 27 s and 25 s direct,
  53 s and 57 s with `--mirror cn` (two runs each), and after the review fixes below 39 s direct and 58 s
  with `--mirror cn` (one run each; the direct time varies with the network); every step passed; core
  465.0 MiB after first use (445.6 MiB right after the installation); footprint with the Python
  interpreter 532.3 MiB. lancedb (152.1 MiB) and pyarrow (124.1 MiB) are 60 % of it (details in
  packaging/README.md §6).

  How `install_test.sh` decides that a step failed (fixed in review on 2026-11-28; regression tests in
  `test_install_script.py`): a step function (`demo`, `web_ui`, `self_update`) runs with `set -e` and
  stops at its first failing command (before, `step … || true` made bash ignore `set -e` there, so a
  failure in the middle of a step went unnoticed); a step's timeout stops the whole process tree below
  it (before, only the direct child was killed, and a grandchild such as `uv` under `install.sh` kept
  the log pipe open, so a hung download waited for the job timeout and left no report); the demo
  session waits for the scan and exploration jobs by the ids the server returns (`direction set`
  starts an `analyze` job first, so the scan is J0002, not J0001: the old wait returned early and
  `direction select` only worked because the demo scan is fast). The timeouts use `ps`, hence `procps`
  in the WSL distribution. `packaging/smoke_test.sh` had the same J0001 wait (fixed the same way); on
  macOS it also stopped at its content-root check with the default temporary folder (`/var` is a link
  to `/private/var`), so it now uses the physical sandbox path.
  **State on 2026-12-04** (hash-checked installer into `runtime/env`, same Mac, `--lang zh`, direct): every
  step passed, the new `self_update` step included; download → init 26 s; core 472.6 MiB after first use
  (455.7 MiB right after the installation), footprint 540.2 MiB. The workflow has still not run on GitHub.
* **`workflows/release.yml`**: on a pushed tag `v*`, or by hand for an existing tag (input `tag`). It
  makes a **draft** release; publishing it and the repository's visibility stay the owner's decision
  (packaging/README.md §1.1).
  1. `build` (ubuntu-24.04, `contents: read`): checkout of the tag (`persist-credentials: false`); the tag
     must be `v<version of packages/orange-cli/pyproject.toml>`; setup-uv, pnpm/action-setup and
     setup-node pinned like `install-test.yml`, with every cache off (a release starts clean, and zizmor's
     cache-poisoning audit applies to release workflows: `enable-cache: false`,
     `package-manager-cache: false`); `scripts/build_release.sh --smoke` (build, then the release's own
     `install.sh` into a sandbox and a demo session); the seven release files as the artifact
     `orange-release-files`.
  2. `draft` (`contents: write`, the only job with a write token in this repository): downloads the
     artifact, checks `SHA256SUMS`, and runs `gh release create <tag> --draft --verify-tag` with the files;
     a version with `a` / `b` / `rc` / `dev` gets `--prerelease` (offered only by the beta channel of
     `orange self update`). It never publishes, never pushes and creates no tag.
  It has not run on GitHub yet (no tag exists).
* **`dependabot.yml`**: monthly, grouped PR for the SHA-pinned GitHub Actions only, 7-day cooldown.

Toolchain pins live in the workflow `env:` blocks: `UV_VERSION` (0.13.9) and `NODE_VERSION`
(24.22.3), with `UV_VERSION` repeated in `nightly.yml`, `upstream-canary.yml`, `evals-weekly.yml`,
`evals-pr.yml`, `install-test.yml` and `release.yml` (the last two repeat `NODE_VERSION` too). `packaging/install.sh` downloads the same uv
(`ORANGE_UV_VERSION`, with its sha256 pinned in the script); `test_install_script.py` fails when the two
differ. `check_all.sh` reads them from `ci.yml` and prints a note when your local uv differs. The web `engines` field requires Node
`^22.22.2 || >=24.15.0`; older local Node 24 releases are outside that range.

Required status checks (`python (ubuntu-latest)`, `python (macos-latest)`, `web`,
`regression gate (§5.14)`) must be set in the GitHub branch-protection settings; a workflow file can't
enforce them. The regression gate can be required from day one: it passes on PRs that don't touch
gated files and on PRs that leave the eval results as they are on `main`. The real-model gate
(`real-model regression gate (§5.14)`, `evals-pr.yml`) can also be required once the owner has configured
its secrets/variables: it reports on every PR (no `paths` filter) and skips green when not gated, draft,
fork/Dependabot, unconfigured or over budget (unless strict mode). Add `tex (ubuntu-latest)`
once its first run on GitHub is green (it has not run yet, §2).

## 3. License policy (D12, D1′)

Rule: every dependency must be compatible with Orange being distributed under Apache-2.0 later, even
though Orange is used privately for now. `scripts/check_licenses.py` enforces it:

| Verdict | Licenses | Effect |
|---|---|---|
| allow | MIT, MIT-0, X11, Apache-2.0, BSD-2/3-Clause, 0BSD, ISC, PSF-2.0 / Python-2.0 / CNRI-Python, HPND, BSL-1.0 (Boost), Zlib, BlueOak-1.0.0, Unlicense, CC0-1.0, public domain; MPL-2.0 (file-level copyleft: fine as an unmodified dependency) | pass |
| review | LGPL (acceptable only when dynamically linked: a separate shared library or Python import, never vendored or statically linked); GPL with a linking exception; CC-BY / CC-BY-SA (content/data licenses: fine for a data package such as caniuse-lite once signed off as data); proprietary or npm `UNLICENSED`; several license classifiers that disagree (dual or mixed?); anything unknown or unparseable | printed and annotated; exit 0 (`--strict` makes it exit 1) |
| deny | GPL, AGPL, SSPL, Elastic, BUSL, FSL, Commons Clause, CC-BY-NC / other non-commercial, PolyForm, RAIL-type licenses | exit 1 |

How a package is judged:

* Python: `pip-licenses --format=json --from=all --with-system` over the project venv (`.venv`, or
  `--python PATH`). The PEP 639 `License-Expression` wins over the free-form `License` field, which wins
  over trove classifiers. If a lower-priority source says *deny* while the chosen one says *allow*, the
  package goes to review ("conflicting license metadata"). Scope (runtime / dev) and "required by" come
  from `uv export --frozen` (offline).
* Web: `pnpm --dir web -r licenses list --json` (all workspace packages; `--prod` marks runtime ones).
* SPDX expressions: `OR` takes the most permissive branch, `AND` the most restrictive.
* Free-form strings that are not SPDX ids ("GNU GPL v3", "Affero GPL", "MIT License, GPL",
  "CC BY-NC 4.0") also go through an unanchored keyword scan (AGPL/Affero, GPL / GNU General Public,
  LGPL / Lesser General Public, BY-NC / non-commercial, SSPL, Elastic, BUSL, Commons Clause, RAIL,
  PolyForm); the strictest hit wins. This matters most for npm, where the free-form `license` string
  is the only metadata.
* Several trove classifiers (`MIT License` + `GPLv2+`) usually mean a dual license but may mean mixed
  parts: when the OR and AND readings disagree the package goes to review, not deny.
* First-party workspace packages (`orange-*`, `@orange/*`) are skipped.
* Packages locked only for other platforms or Python versions (Windows-only, Python-3.11-only,
  emscripten) are not installed, so they are judged from PyPI's JSON metadata for the exact locked
  version (`https://pypi.org/pypi/<name>/<version>/json`); a version bump in `uv.lock` is therefore
  re-checked automatically. `--offline` skips the lookup (those packages are then listed as not
  checked); if PyPI can't be reached, the same note is printed. On 2026-11-27 these were 10 packages,
  all permissive.
* Vendored and ported material (D1′):
  * `third_party/<project>/`: a LICENSE/COPYING file with a permissive license (GPL/AGPL/RAIL/no license
    means deny: re-implement it, don't copy it) and an `UPSTREAM.md` that records the full 40-hex
    upstream commit (missing means review). If `UPSTREAM.md` records the sha256 of the upstream
    `LICENSE`, the local copy must match it. For Apache-2.0 code, keep the upstream NOTICE (any
    `NOTICE*` file) or say in UPSTREAM.md that there is none.
  * `schemas/third_party/<project>/`: its own LICENSE (same rules) and a matching
    `third_party/<project>/UPSTREAM.md` (name compared case-insensitively).
  * `content/skills/<skill>/` whose `SKILL.md` front matter has `metadata.orange.source:
    "<Project>@<commit>"`: a LICENSE*/NOTICE* file with an allowed license (missing means deny),
    `third_party/<Project>/UPSTREAM.md` recording that commit, and the LICENSE sha256 recorded there.
    A front-matter `license:` naming a denied license is denied. A skill with a LICENSE file but no
    `metadata.orange.source` goes to review (record where it came from).
  * A folder under `packages/*/src/` with a LICENSE*/COPYING*/NOTICE* file (third-party data shipped
    inside a wheel, such as `orange_core/pdftext/data/mapping-resources-pdf/`, Adobe's CID → Unicode
    tables): its own LICENSE (same rules; missing means deny) and a matching
    `third_party/<folder name>/UPSTREAM.md` with the upstream commit (missing means review).
  * Any other LICENSE*/NOTICE* file under `content/` or `schemas/` (third-party data such as
    `content/catalog/NOTICE.md` for the models.dev snapshot) must carry an allowed license text.

Overrides: `scripts/license_overrides.toml`. Use it only after a human has read the actual license, and cite an `https://`
URL (ideally the LICENSE file at the release tag). Rules (`apply_override()` in the checker):

* `license = "…"` alone may only correct metadata that is already allowed (e.g. a generic "BSD License"
  classifier to `BSD-3-Clause`).
* `decision = "allow"` + `reason` (who decided and why) is the human sign-off. It is required whenever
  the package's own metadata is missing, unknown or needs review (an LGPL library linked dynamically, a
  CC-BY data package, a wheel without metadata whose LICENSE was read by hand). Without it, such a
  relabel is not applied and the package stays in review.
* A denied license can't be waved through: if the metadata is denied, the override is ignored and the
  package stays denied; an override can't set a denied license either. Replace the dependency.
* Entries are pinned to a version, exact or a glob with a fixed leading component (`3.3.9`, `3.3.*`);
  a bare `*` is rejected. After an upgrade they stop matching, the checker calls them stale and the
  package is judged on its metadata again.

The report shows both values when an override changed the license (`[MIT; metadata: …]`).

Output: human report on stdout, `--json FILE` for a machine-readable report (uploaded by CI); in GitHub
Actions, denied and review items become annotations and a table in the job summary.

State on 2026-11-27: 103 Python packages (93 installed on macOS + 10 lock-only, judged from PyPI),
338 web packages and 9 vendored/ported locations, **0 denied**. Review items: `psycopg` and
`psycopg-binary` 3.3.9 (LGPL-3.0-only, runtime). They are a hard dependency of `dbos` 3.6.0
(`psycopg[binary]`), which orange-server and `pydantic-ai-slim[dbos]` require (plan D5). Orange uses
DBOS on SQLite, imports them only dynamically and doesn't vendor them, so they are acceptable under
the LGPL rule once a human signs off with a `decision = "allow"` override. Removing them would mean
replacing DBOS. `caniuse-lite` 1.0.30001828 (CC-BY-4.0, browser-support data) is allowed through an
override entry that the CI agent added after checking the LICENSE and `package.json` at the release
tag; a human should confirm or delete it. Vendored/ported material (`third_party/AI-Scientist-v3`,
`third_party/EvoSkills`, `schemas/third_party/ai-scientist-v3`, the five EvoSkills-derived skills,
`content/catalog/NOTICE.md`) passes, including the LICENSE sha256 checks. Since 2026-11-29 also
`third_party/mapping-resources-pdf` and the package data `orange_core/pdftext/data/mapping-resources-pdf`
(BSD-3-Clause): 11 vendored/ported locations.

**Optional components** (`docs/dev/COMPONENTS.md`) are outside this check: their packages are not in
`uv.lock`, are never shipped with Orange, and are installed by the user into separate environments that
Orange talks to only through a pipe or HTTP (no import, vendoring or linking). Their review is
`docs/dev/COMPONENTS.md` §7 (2026-12-04: 156 pinned packages, no GPL / AGPL / LGPL; MPL-2.0 for
certifi, tqdm and orjson; NVIDIA's proprietary CUDA wheels that torch pulls in on Linux x86_64; updated
2026-12-10 for the locks regenerated with the 2026-12-03 cutoff: 159 distinct pins, every changed or
added pin permissive and uploaded before the cutoff, one new package, `kernels` 0.19.1, Apache-2.0). MinerU
4.2.3 itself is `LicenseRef-MinerU-Open-Source-License` (Apache-2.0 plus additional terms; MinerU
releases before 2.x were AGPL-3.0), so `orange component install mineru` requires an explicit
acceptance, which `component.json` records. `uv run python scripts/lock_components.py --check` (offline)
verifies each hash lock against its definition: the header records the component, its top-level pins,
the Python version and the exclude-newer cutoff exactly as the definition does, the body still has the
SHA-256 the header records (a hand edit such as a deleted entry fails), every entry carries a hash, and
every top-level pin is locked at its version. It cannot re-resolve the dependencies offline: after
changing a definition, regenerate the lock with `uv run python scripts/lock_components.py` (network).
Run the check with the other checks when a component changes.

## 4. Dependency upgrade policy (§5.16, D2)

* **Hash-locked.** `uv.lock` records the sha256 of every wheel/sdist; CI installs with
  `uv sync --all-packages --frozen`, which never re-resolves and verifies the hashes. `uv lock --check` fails CI when
  `pyproject.toml` and `uv.lock` disagree. User installs check the same hashes: a release's
  `requirements.txt` is `uv export` of `uv.lock` with hashes, and `packaging/install.sh` installs it with
  `uv pip sync --require-hashes` into `~/.orange/runtime/env` (packaging/README.md §2.3; before 2026-12,
  `uv tool install` pinned versions but ignored hashes). Optional components use hash locks too
  (`content/components/locks/`). Web: `pnpm-lock.yaml` (integrity hashes) +
  `pnpm install --frozen-lockfile`. Exact versions in every `package.json`. pnpm runs dependency build
  scripts only for packages in `allowBuilds`.
* **7-day delay.** `[tool.uv] exclude-newer` in the root `pyproject.toml` (currently
  `2026-12-03T00:00:00Z`) stops uv from considering any release uploaded after that instant. It must
  always be at least 7 days in the past. CI toolchain pins (uv, Node, actions) follow the same rule:
  each pinned release predates the `exclude-newer` cutoff. Dependabot's cooldown is 7 days.
  npm: `minimumReleaseAge: 10080` (minutes, 7 days) in `web/pnpm-workspace.yaml` (since 2026-12-04).
  pnpm 12 then ignores newer versions when it resolves, and verifies every locked version on each
  `pnpm install --frozen-lockfile` ("✓ Lockfile passes supply-chain policies"; the CI web job fails with
  `ERR_PNPM_MINIMUM_RELEASE_AGE_VIOLATION` otherwise; this reads publish times from the registry). A
  security fix that must skip the delay goes into `minimumReleaseAgeExclude` with the advisory linked,
  removed at the next monthly upgrade.
  `scripts/check_release_age.py` (offline, stdlib only; in `ci.yml` and `check_all.sh`) fails when the
  rule is not configured: `minimumReleaseAge` < 10080 or missing; `exclude-newer` less than 7 days before
  now; `uv.lock` not resolved with that cutoff (`[options] exclude-newer`) or any `upload-time` in it after
  the cutoff (a package in `exclude-newer-package` is judged by its own cutoff, which must also be 7 days
  old); `EXCLUDE_NEWER` of the optional components or a component lock's recorded cutoff less than 7
  days old. It fails only right after a date was set too recently, so it is stable over time.
* **Weekly trial, monthly upgrade, never `main`.** `orange-runtime` pins
  `pydantic-ai-slim[…]==X` and `pydantic-ai-harness==Y` exactly (and `orange-server` pins `dbos==Z`),
  and `uv lock --upgrade-package` can't move past an `==` pin. So `upstream-canary.yml` first runs
  `.github/scripts/canary_relax_pins.py`, which turns those three pins into `>=` in the job's throwaway
  checkout, then re-locks only `pydantic-ai-slim` and `pydantic-ai-harness` to the newest releases at
  least 7 days old (`--exclude-newer now-7d`; dbos moves only if the new pair needs it), installs that
  trial lock and runs the AgentRuntime contract tests, the rest of `packages/orange-runtime/tests` and
  `lint-imports`. The job is `continue-on-error`, has a read-only token, doesn't persist credentials and
  never commits or pushes. Read its job summary (locked vs candidate pins, newest release on PyPI, test
  results); the trial diff (`uv.lock` + the relaxed pyproject pins) is attached as an artifact. A second
  job, "the canary ran", fails the run when the first one never got to its report (no runner, billing), so
  a green run always means that the candidate was tried or that there was nothing new. If the
  pins can't be relaxed (pyproject format changed) the summary says "blocked by the exact pin", never
  "nothing new".
* **Monthly paired upgrade** (at most once a month, one PR, by a human):
  1. Read the last canary summaries; if the candidate broke the contract tests, fix
     `orange-runtime` first.
  2. Set `exclude-newer` to a UTC instant at least 7 days ago (and `EXCLUDE_NEWER` of the optional
     components to the same instant, then `uv run python scripts/lock_components.py`).
  3. Bump the `==` pair in `packages/orange-runtime/pyproject.toml` (`pydantic-ai-slim[…]==` and
     `pydantic-ai-harness==`, always together, to the candidate the canary tested; `pydantic-graph`
     follows `pydantic-ai-slim`), and `dbos==` in `packages/orange-server/pyproject.toml` if it is
     upgraded too, then `uv lock`. `uv lock --upgrade-package …` alone changes nothing for these
     exact pins. For the general monthly refresh of everything else use `uv lock --upgrade`.
  4. Web: bump the exact versions in `web/*/package.json` to releases at least 7 days old, then
     `pnpm --dir web install`.
  5. Toolchain: bump `UV_VERSION` / `NODE_VERSION` in the workflows and `packageManager` in
     `web/package.json` under the same 7-day rule; merge the Dependabot actions PR.
  6. `uv sync --all-packages --frozen && scripts/check_all.sh --slow` (it runs
     `scripts/check_release_age.py`), read the `uv.lock` diff and the license report, then merge.
* **Security exception.** A fix for an exploited vulnerability may skip the delay for that one
  package: `[tool.uv] exclude-newer-package = { "<pkg>" = "<instant>" }`, with the advisory linked in
  the PR. Remove it at the next monthly upgrade.
* Never depend on a git branch or `main` of anything. Material copied from upstream is recorded in
  `third_party/<project>/` (LICENSE, `UPSTREAM.md` with the pinned commit, `CHANGES.md`); ported files
  that live elsewhere (`schemas/third_party/<project>/`, `content/skills/<skill>/`) keep the LICENSE next
  to them. The license check enforces both (§3; D2, D1′).

## 5. CI hardening (§5.16)

* Every `uses:` is pinned to a full commit SHA, with the tag in a trailing comment. The tags were
  resolved with `gh api repos/<owner>/<repo>/git/ref/tags/<tag>`; annotated tags were dereferenced to
  their commit. Pinned on 2026-11-27: actions/checkout v7.0.1, astral-sh/setup-uv v10.3.3,
  actions/setup-node v7.1.0, pnpm/action-setup v6.1.1, actions/upload-artifact v7.0.2.
  Added for `install-test.yml` on 2026-11-28, and every pin of that workflow checked again with
  `gh api repos/<owner>/<repo>/commits/<sha>` (the commit exists), the tag ref (it resolves to that
  commit) and the release date (all before the 2026-11-20 cutoff):

  | action | tag | commit | release |
  |---|---|---|---|
  | actions/checkout | v7.0.1 | `3d3c42e5aac5ba805825da76410c181273ba90b1` | 2026-07-20 |
  | astral-sh/setup-uv | v10.3.3 | `68559e99cc807c1eb7e9238fd43a15bba460eec2` | 2026-10-28 |
  | pnpm/action-setup | v6.1.1 | `73e46992e05b19abd31f2f3c20e0e7370d762115` | 2026-11-03 |
  | actions/setup-node | v7.1.0 | `949feb2413d6458794dcd2491c4babbbce0c15c1` | 2026-10-08 |
  | actions/upload-artifact | v7.0.2 | `cf430e030ddbb5b0abf93d22962f4752f3646cd9` | 2026-10-07 |
  | actions/download-artifact (new) | v8.0.2 | `9000827ccba6bdab643e8b6fd33ac0654aef8333` | 2026-10-07 |
  | Vampire/setup-wsl (new, Apache-2.0; annotated tag dereferenced) | v7.2.0 | `4c48163d9f981914dd8caa0fc335fe19cca5bff4` | 2026-10-14 |
  | actions/cache (`restore` + `save`; added 2026-12-10, MIT; lightweight tag, the commit of `v6` too) | v6.1.0 | `55cc8345863c7cc4c66a329aec7e433d2d1c52a9` | 2026-06-26 |

  download-artifact v8 fails on a digest mismatch by default (`digest-mismatch: error`), which is what
  we want; it is used with upload-artifact v7 (same artifact backend). actions/cache is used only by the
  `tex` job of `ci.yml`, for apt's .deb files, which are checked against the SHA256 of the day's signed
  archive index before use (§2), so a poisoned entry cannot change what is installed.
* `permissions: contents: read` at workflow level; `persist-credentials: false` on every checkout; no
  `pull_request_target`, no untrusted `${{ }}` expansion inside `run:` (values go through `env:`). The one
  write token is the `draft` job of `release.yml` (`contents: write`: creating a release and uploading its
  files needs it). That job checks out nothing and runs only `sha256sum -c` and `gh release create
  --draft --verify-tag` on files built by the read-only `build` job; it runs only for tags (or a manual
  dispatch by someone with write access), and a draft is invisible until a human publishes it.
   Secrets appear in `evals-weekly.yml` (schedule / manual dispatch), the `real-model-smoke` job of
   `nightly.yml` (schedule / manual dispatch) and `evals-pr.yml` (`pull_request`, **same-repository
   branches only**): their values go only into the env of the step that needs them (the eval step; the
   two eval steps of the PR gate; the smoke step). The preflight steps get only `secrets.X != ''`
   booleans. `ORANGE_SECRETS_BACKEND=memory` and a temporary `ORANGE_HOME` keep the keys out of files,
   and the job token is read-only (`contents: read`, `actions: read`).

   **Security note (PR gate).** GitHub gives forks and Dependabot no secrets, and `evals-pr.yml` skips
   them before anything runs; the keys reach only same-repository branch PRs. The PR's own code runs
   with the keys in its environment — inherent to evaluating its prompts; anyone who can push a branch
   could already read secrets through any workflow. Recommended (not required): move the keys into a
   GitHub environment with required reviewers and add `environment:` to the paid jobs.
* The workflows pass `actionlint` (with shellcheck) and `zizmor --persona=pedantic` with no findings,
  and `scripts/check_all.sh` passes shellcheck:

  ```sh
  uvx --from actionlint-py --with shellcheck-py actionlint .github/workflows/*.yml
  uvx --from shellcheck-py shellcheck scripts/check_all.sh
  uvx zizmor --offline --persona=pedantic .github/
  ```

  actionlint runs shellcheck on the `run:` scripts only if `shellcheck` is on `PATH`, hence
  `--with shellcheck-py`; without it the shell checks are skipped silently. Checked again on
  2026-11-28 with zizmor 1.33.1 and actionlint 1.7.12, including `install-test.yml`. actionlint does not
  shellcheck the `wsl-bash {0}` step of `install-test.yml` (not a shell it knows); that script was
  extracted and passed `shellcheck -s bash` separately, and `packaging/install.sh` /
  `packaging/install_test.sh` pass shellcheck too. Checked again on 2026-12-04 with zizmor 1.33.1 and
  actionlint (actionlint-py from PyPI), including the new `release.yml` (no findings; the cache-poisoning
  audit led to `package-manager-cache: false` there), and `packaging/*.sh`, `scripts/build_release.sh`,
   `scripts/check_all.sh` with shellcheck. The `auditor` persona adds 91 `secrets-outside-env`
   findings across the three paid workflows (26 `evals-weekly.yml`, 26 the `nightly.yml` smoke job, 39
   `evals-pr.yml` — its preflight booleans plus the two eval steps' values), which are expected: the keys
   are repository secrets, as specified. To harden this, move them into a GitHub environment (e.g.
   `evals`) — for the PR gate, one with required reviewers — and add `environment:` to the paid jobs. It
   also adds one `misfeature` finding (low) for the `wsl-bash {0}` shell of `install-test.yml`, which is
   how a step runs inside WSL; there is no well-known equivalent.
   Checked again on 2026-12-11 with zizmor 1.33.1 and actionlint 1.7.12 (actionlint-py, with
   shellcheck-py) after the nightly smoke job and `evals-pr.yml`: pedantic reports no findings (92
   suppressed: the 91 `secrets-outside-env` + the 1 `misfeature`), actionlint clean.
* Helper scripts under `.github/scripts/` are stdlib-only Python: `eval_gate.py` (regression-gate
  decision, the authoritative `GATED_PATTERNS` + `--changed-since`, `--tolerance` under the real
  runtime), `evals_weekly.py` (shared paid-eval helper: preflight profiles, the one monthly budget guard
  over `PAID_WORKFLOWS` + baseline, report + ledger), `nightly_smoke.py` (the real-model smoke driver),
  `canary_relax_pins.py` (throwaway pin relaxation for the canary) and `install_report.py` (one table
  of the install-test reports; their `--self-test` runs in the gate self-tests of `ci.yml`).
  `evals_weekly.py` talks to the GitHub REST API (`GITHUB_API_URL`) with the job token, which never
  follows an artifact download's redirect to blob storage.

## 6. Not covered yet

* A hard per-run cost cap: `evals/run.py` has no cost limit, so the budget guard decides only whether
  a run starts. An option that stops a run at a given spend belongs to the eval harness (evals
  owner).
* TeX paths no CI job compiles: TeX on macOS (only the development Mac; the `python (macos-latest)`
  job installs none), the Tectonic engine (argv only; its builds are refused, WRITING.md §6), the
  Docker engine on every pull request (`tex-docker.yml` runs weekly and on build changes), and LuaLaTeX
  paper builds (no template uses it; one engine-level test). Both bibliography paths of the Chinese
  template are compiled by the `tex` job (since 2026-12-04): biblatex-gb7714-2015 with biber, and the
  `gbt7714` BibTeX fallback through a test that makes biber count as broken; biber also runs in the
  Docker image (`tex-docker.yml`). The first CI run of `tex-docker.yml` failed — the Chinese
  (XeLaTeX + biber) build hit ``engine_failed`` after about 40 s with no error from TeX; biber, a
  PAR::Packer self-extracting binary, unpacked its shared libraries into ``/tmp``, which the Docker
  ``--tmpfs`` mounts noexec by default. Changed: ``--tmpfs /tmp:rw,exec,nosuid,nodev,size=256m``,
  ``TMPDIR=/tmp``, better ``engine_failed`` diagnostics (stderr and stdout tails), a tool probe test
  and a build-output artifact in the workflow. The biber leg of the CI `tex` job is still to be
  watched.
* The `tex` job's .deb cache (§2) cannot help a run that finds no entry: the first run after it was
  added, or the first after 7 days without any CI run (GitHub evicts the entry). That run downloads
  from the mirror as before, and on a day like 2026-12-04 03:14 (about 65 kB/s) it still runs into the
  45-minute limit; a rerun then usually meets a faster mirror. If that happens often, keep the entry
  alive from `nightly.yml` (a restore with the same key prefix counts as a use). The first runs with
  the cache (the first saves the entry; the next must show "exact key hit: true", the files taken from
  the cache and no download of them) are still to be watched.
* Native Windows is M2 (§5.16), so there is no native Windows CI leg; `install-test.yml` covers Windows
  through WSL2 only, on Windows Server 2025 (§2). Python 3.11 compatibility (`requires-python >=3.11`)
  isn't exercised; add a 3.11 leg if 3.11 support matters.
* P1-7 gaps: no Windows 11 desktop, no Chinese Windows user profile, no workspace on `/mnt/c`, and no
  real mainland-China network (GitHub's runners are abroad; the `--mirror cn` leg only proves the
  mirror path). A one-off manual run on a mainland machine (`packaging/install_test.sh --mirror cn`)
  would close the last one. The core-size criterion is not met (465 MiB on 2026-11-28; packaging/README.md §6).
