# Changelog

All notable changes to Orange are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow semantic versioning
(0.x: anything may still change). Plan references (§, M1a …) point to `docs/Orange-规划-v0.3.md`.

## [Unreleased]

### Added

- **Papers in the web UI** (§5.11, §5.12; `docs/dev/WRITING.md` part 4): a **Papers** page (status,
  target, points, last build, self-check) and a page per paper with its status and timeline, the
  writing / self-check job of the paper, the outline (confirm, ask for changes — the job's inbox question
  is linked —, or edit `outline.md` before confirming), the sections as read-only LaTeX, the last build
  with every error and warning at its file and line, the TeX log and the PDF download, lint-numbers and
  the citation gate with locations, proposed references to accept or dismiss, the AI-use ledger and the
  statement with its placement, the self-check rounds (always labelled "pre-submission self-check") with
  their items, evidence and the revision's answers, accepting open blockers or waiving the self-check with
  a reason, and the "ready to submit" checklist. **Start a paper** from the ticked points of the board's
  list view, from a point page or from the Papers page creates the paper (authors are people only) and
  starts the writing job. en + zh-CN; user guides 15.5. After a review of the pages: the untouched
  outline template cannot be confirmed (also refused by the server and the CLI, `no_outline`), and the
  outline box offers neither confirm nor edit while the writing job drafts it; a later writing run asks
  which sections to rewrite (none ticked) instead of rewriting all of them; accepting open blockers sends
  them as `items`, so it no longer also counts an older round as a self-check of the current text (a
  separate step now); each round shows its own "pre-submission self-check" label, older rounds are
  "superseded" instead of still open, and the revision's outcome per section (e.g. an unsafe revision
  discarded), the reviser's notes and the items left to the authors are shown; cancel / archive are
  disabled while a job of the paper runs (cancelling the paper did not stop the job); the job page of a
  writing or self-check job shows sections written / round and open blockers and links to the paper;
  Orange's status-change reasons (`sources_changed`, `aborted`) are shown in words; English counts use
  plurals; an invalid `paper.toml` is shown in the UI language with the place of each problem.
- **The writing job never overwrites an outline edit**: `propose_outline` takes the SHA-256 of the
  `outline.md` the job read before its outliner call; an edit saved meanwhile (web or editor) is kept and
  the outliner starts again from it. `GET …/build/log` no longer serves the partial log of a build that
  is still running (`running: true`), and `GET …/outline` reports `scaffold` and, for a cancelled or
  archived paper, whether its outline was confirmed before.
- **Read-only paper views for clients**: `GET …/papers/{pid}/sections`, `GET …/papers/{pid}/sections/{name}`
  (LaTeX source; names that are not sections, links and files outside the paper folder refused),
  `GET …/papers/{pid}/ai-use` (ledger + the statement the next build typesets), `GET …/papers/{pid}/build/log`
  (end of the TeX log of the last build), and `PUT …/papers/{pid}/outline {markdown, sha256}` (the user's
  edit before confirming; a stale `sha256` is a 409 `conflict`). The projected paper now carries `history`
  (its timeline, capped at 300 entries) and `last_build.issues` (the first 20 errors and 20 warnings of the
  build, stored in `paper.built`).

- **The review stage: pre-submission self-check** (§5.12, D11b, §5.17 item 7; `docs/dev/WRITING.md`
  part 3): `orange paper review W1` (REST `POST …/papers/{pid}/review`) runs a durable job (`review`)
  that builds the paper if needed, extracts the **visible** text of the PDF — hidden text is stripped
  first and reported (render modes 3 and 7, white or near-white text and text in the colour of the box
  behind it, transparent text, fonts under 2 pt, text outside the page or the clip, text covered by a
  later box, layers that are off, zero-width and control characters) — and gives it to two new roles:
  `methods_reviewer` (with the ledger entries and run provenance behind every `\ov` key, the hand-typed
  `\orangeraw` numbers, the outline's claims and the rigor checklist) and `citation_reviewer` (each
  cited work's metadata, verification and abstract). They return strict JSON items `{severity blocker |
  major | minor, section, quote, issue, evidence, required_change}`; Orange checks every evidence
  reference and every quote and lowers or drops what does not hold, and adds its own findings (hidden
  text, citations still needed, unverified or retracted works, hand-typed numbers, partial run
  provenance, an AI-use statement not visible in the PDF). Then the section writer revises each section
  against its items through the writing gates, mapping every item to its change, and the paper is
  reviewed again, at most `[review] max_rounds` rounds per job (default now 2, `--rounds`). Rounds are
  in `papers/<ID>/reviews/round-<N>/` (`review.json` with schema, `review.md`, `visible-text.txt`,
  `hidden-text.json`, `response.json` / `.md`); `orange paper reviews W1 [--round latest]`. Reviewers
  never edit the paper; the roles must use a different model family than the section writer.
- **Submittable needs the self-check**: new gates `review_missing`, `review_blockers` and
  `review_outdated` — the latest round must have no open blocker and must have reviewed the current
  sources, or the user accepts the remaining blockers (and the round for the current text) explicitly
  with a reason (`orange paper accept-review W1 --reason "…" [--item K2]`, event `paper.review_accepted`);
  before any round the same command waives the self-check. A round in which a reviewer's call failed
  carries a `reviewer_failed` blocker and stops the job (it never counts as clean).
- **Review hardening** (after a review of the stage): hidden text is decided per glyph (a visible string
  can no longer carry an off-page or covered injection), fails closed (unscanned forms, deep form
  nesting, unparsable streams, malformed operators), filters a form shared by several pages everywhere,
  cuts paints by the clip and ignores paints in hidden layers, evaluates Indexed / Separation / DeviceN /
  Lab colours, fills by their outline and images by their pixels, and treats what it cannot evaluate as
  hidden; pages with stripped text keep their fonts' encodings. The authors' names, e-mail addresses,
  ORCIDs and affiliations are removed from the text the reviewers get. Writing and review jobs exclude
  each other per paper. An unsafe revision is discarded instead of replacing the reviewed section; a
  section over 20 000 characters is not revised (nor rewritten by the writing job) instead of being cut;
  the reviser's notes are kept (`response.json`, schema `review-response.schema.json`); a resumed job
  does not revise a section twice; quotes of compounds hyphenated at a line end are found; Markdown
  links and images in reviewer text are neutralised; external reviews run in the manuscript's language
  and word hidden text as a possible manipulation attempt.
- **Reviewing someone else's manuscript**: `orange paper review-external FILE.pdf` (REST
  `POST …/papers:review-external`) shows the publishers' warning (IEEE, Springer Nature and others forbid
  uploading manuscripts under review to non-compliant AI services) and refuses unless every reviewer role
  runs on this computer or the user's own server, or the user confirms remote models for that one run;
  remote fallbacks are dropped without confirmation; same hidden-text stripping; no literature search,
  nothing written into the workspace, results only in a local folder (`~/.orange/reviews/external/<id>/`,
  mode 0700, or `--out`).

- **The writing job** (§5.11, §5.12 prerequisites, §5.13, §5.14, D10, D11c; `docs/dev/WRITING.md`
  part 2): `orange paper write W1` (REST `POST …/papers/{pid}/write`) runs a durable job (`write`, on
  DBOS like the explore pipelines: one model call per step, idempotency keys, pause / cancel / resume,
  crash replay). The outliner proposes an outline and a claim list; every quantitative or comparative
  claim must point at a ledger value, a figure or a verified reference, otherwise Orange weakens or
  drops it. A **blocking** inbox question asks you to confirm the outline or say what to change
  (`orange paper outline W1 --confirm | --revise "…"`, or edit `outline.md`, which is checked again);
  no section is written before you confirm. Then one section per model call, checked by the same
  sanitizer, citation gate and lint-numbers as the build: one repair, then a visible `\todo{}` instead
  of an invalid citation or number (unsafe LaTeX replaces the whole section). Works a section still
  needs are searched (keywords only by default), verified and **proposed** — `orange paper refs W1`,
  `accept-ref`, `dismiss-ref` — never cited silently. The build runs with a bounded fix loop (the LaTeX
  fixer may change only section files, through the same checks); the gates and an AI-use entry for the
  outline and every section are recorded; `orange paper progress W1 --follow`, `orange paper report W1`.
  Paper types without experiments need no ledger values. A venue that prohibits AI-generated text is
  refused. New roles `outliner`, `section_writer`, `latex_fixer`; the reviewer must differ in family
  from the section writer too. DEMO mode runs the whole flow offline and builds a PDF. Model text is
  checked more strictly than the author's: no command that lets TeX compute or print a number
  (`\the`, `\numexpr`, `\inteval`, `\setcounter`, `\char` …), no decimal behind a name or reference
  word, no digits in `\todo{}` notes, list labels or column specifications, no non-ASCII digits, no
  numbers glued together; whether a claim needs evidence is decided from its text, not the model's
  label; the author's `\orangeraw` numbers survive a revision.
- **Provenance eval** (§5.14): `evals/datasets/provenance.v0.jsonl` (8 papers, two with a hostile
  section writer) written with the writing job; gate "result numbers without a source = 0", counted
  on the printed text of each built PDF (independently of Orange's checks) plus lint-numbers, and
  enforced under the demo runtime too (it is decided by deterministic checks).
- **Paper projects, deterministic writing infrastructure** (§5.1, §5.10–§5.13, D10, D11c;
  `docs/dev/WRITING.md`): `orange paper new|list|show|values|lint-numbers|cite-check|build|mark` and
  `orange lint-numbers`, REST under `…/papers`. A paper is `papers/<ID>-<venue>/` (`paper.toml`,
  `outline.md`, `sections/*.tex`; ids `W0001`, own prefixes allowed) with an event-sourced status
  (draft → outline → drafting → built → reviewing / revising → submittable; cancelled, archived).
  Authors are people: Orange and language models are refused. `orange-values.tex` prints ledger values
  of for-paper runs (unmarked runs only when listed, void runs never) as `\ov{key}` with formatting
  stored per key; an unknown key stops the build. `lint-numbers` reports every number not taken from
  the ledger (also results typed in formulas: only integers 0–10 and integer sub- / superscripts are
  exempt there). The citation gate allows only `[@citekey]` of verified, non-retracted library
  entries (unknown retraction status: a warning), refuses `\cite`, writes `library.bib` with exactly
  the cited entries (locators: a page or part only; every `\cite`-like command refused); `\todo{}`
  and unresolved `[?]` / `??` in the last build block the submittable state, and a submittable paper
  whose sources change goes back to revising. Built-in templates `article-en` (pdfLaTeX) and
  `article-zh-cn` (XeLaTeX + ctex, GB/T 7714-2015 via biblatex-gb7714-2015, fallback gbt7714). Safe
  build: a LaTeX sanitizer refuses file access, shell, Lua, catcode and name-building tricks in
  section text (literal, allow-listed environments; `\string`, `\detokenize`, `\addcontentsline`,
  `@` names; checks on the raw text, so `%` in `\verb` or `\url` hides nothing), then
  `latexmk -norc` without shell escape, `openout_any=p`, a clean environment, time / file-size / CPU
  limits, and a recorder check of every TeX pass: a read or write outside the build folder and the TeX
  trees fails the build and deletes it (TeX Live 2026 made `openin_any` a no-op). TeX Live, else a
  local TeX Live Docker image (never pulled); Tectonic is recognized but refused (no record of its
  reads). AI-use ledger (`ai-use.jsonl`) and a disclosure statement in the paper's language placed
  where the venue's `ai_policy` asks (new optional field `disclosure_placement`); with nothing
  recorded Orange never claims that no tool was used: the authors write `[disclosure] statement` in
  `paper.toml`, a `\todo` until then. Figures need a `.provenance.json` from code that names existing,
  non-void ledger entries or runs; generated images are refused. This infrastructure writes no paper
  text itself (the writing job below does). JSON Schemas in `schemas/papers/`.
- **Compute servers** (D7, §5.10; `docs/dev/COMPUTE.md`): `orange compute list|add|remove|test|default`
  and Settings → Compute servers. SSH servers are defined machine-wide in `[compute.backends.<id>]`;
  the connection test runs the system `ssh` (argv list, clean environment, no controlling terminal,
  no password or key stored; `BatchMode=yes` and `ConnectTimeout` also on every jump hop, which
  Orange builds as a ProxyCommand chain because `ssh -J` starts the hop without them) and reports
  OS, Python, CPUs, memory and GPUs, with a distinct message and hint for unknown / changed host
  keys, refused logins, timeouts and DNS failures. `local` describes this computer (Apple GPU,
  `nvidia-smi`). Backend plugins: entry-point group `orange.compute_backends`. Orange does **not**
  run experiments yet; the interfaces (`RunSpec`, `ComputeBackend`) are fixed. `RunSpec` names
  read-only data of the workspace (`data/`) in `workspace_inputs`.
- **Run import and evidence ledger** (§5.1, §5.10): `orange run import|list|show|mark` copies a
  folder of results computed elsewhere (`run.json`, `metrics.jsonl`, `metrics.json`, logs,
  artifacts) into `experiments/E<NNNN>-<slug>/runs/R<NNNN>/`, writes the authoritative `run.json`
  with provenance (`partial` when fields are missing) and appends the metric values to
  `results/ledger.jsonl`. Runs can be marked `for_paper` or `void` (final, never citable). The
  imported `run.json` is kept as `run.source.json`; importing the same files twice is refused
  (`run.already_imported`, `--allow-duplicate` overrides); files that change while they are copied
  abort the import. JSON Schemas in `schemas/compute/`. The point page lists its runs.
- **Writing package** (plan M1a node 2, §5.11; `docs/dev/WRITING-PACK.md`): `orange paper pack P0007
  [P0012 …] [--venue ID] [--out PATH] [--zip]`, `POST …/papers:pack`, an **Export writing package**
  button on the point page, and tick boxes in the List view of Research points for several (at most 20).
  The package holds `manifest.json` (format `orange-writing-pack` version 1, Orange version,
  `created_at`, the points' revisions, SHA-256 of every file; JSON Schema in `schemas/papers/`), a
  README in the agent language with honesty notes (verified / inconclusive / unverified claims, open
  questions, warnings), the cards, `references.bib` + CSL-JSON with only verified library entries
  not known to be retracted (each with its verification record; entries whose retraction status is
  unknown or that carry an expression of concern are flagged; retracted, unverified and missing works
  listed in `excluded.json`), the linked runs' `run.json` (only a regular file inside the workspace
  that is a valid run record, never through a link) and ledger entries (void runs left out), the
  target's requirements (scope, length, AI-use policy) and an outline skeleton from the paper-drafting
  skill for the paper type. Never third-party PDFs or full texts. Unknown points are refused; points
  that did not pass verification are packed with a warning. Local paths given with a point stay out.
  Same state, same files (only `created_at` differs, plus the venue files once profile data expire);
  nothing is ever overwritten; `papers/packs/` is git-ignored.
- **Cost baseline** (M0 P1-4; `docs/dev/COST-BASELINE.md`): `orange budget report [--job J]
  [--since DATE] [--json]`, `GET …/budget/report` and a compact table in Settings → Budget: P50 / P90
  of tokens, cost and literature requests (per service) per point, per point including its share of
  the exploration, per verification and per stage (rows per point, per card before it is a point, or
  per job; screening and pre-score calls now carry the card), and the check of the median verification cost
  against the new `[budget] verify_cost_target` (default 5 in the budget currency; a target, not a
  limit). Literature requests (retries included, cache hits apart) are now counted per job and point:
  one `budget.literature_used` event per lookup step. `scripts/cost_baseline.py` explores N points on
  a scratch workspace (demo runtime by default, `--runtime real` with configured keys, capped by
  `--max-cost`, 30 CNY by default for real runs) and writes the report to `evals/results/`.
- **Self-hosted model servers** (§5.9, §5.18): `orange provider add … --self-hosted`,
  `orange provider self-hosted ID [--off]`, a checkbox / button in the web settings. Providers report
  `locality` (`this_machine`, `own_server`, `remote`); the settings show "Your server <host>". The
  flag is bound to the host it was given for (`self_hosted_host`): a changed `base_url` counts as a
  server on the network again until confirmed. Plain `http` to a public address is never "your
  server".
- **M0 P0-2 crash drill** (§6): `scripts/m0_crash_drill.py` kills a real demo-mode server with
  `kill -9` at 10 seeded-random moments (model calls, literature searches, a blocking question,
  the verify job, report writing), restarts it each time and checks recovery time, duplicate events,
  the blocking question and the budget ledger against the demo provider's bill. Results and how to
  rerun: `docs/dev/M0-CRASH-DRILL.md`. Recovery counts only once DBOS has dispatched every live
  workflow again (`recovery_attempts`), also for a job that waits for an answer; every kill must hit
  its phase, and the ledger is reconciled with the bill per model call. Demo mode gained
  `ORANGE_DEMO_LITERATURE_LATENCY_S` and `ORANGE_DEMO_TRACE` (a JSONL trace of the simulated
  provider, with its bill).
- **Mirrors for mainland China** (§5.16): `install.sh --mirror cn` (Tsinghua TUNA PyPI, npmmirror
  Python builds, uv from the PyPI mirror; checked on 2026-11-28), and `--pypi-mirror`,
  `--python-mirror`, `--uv-mirror URL|pypi`, `--mirror none`, with matching variables. The settings are
  remembered in `~/.orange/runtime/install.toml` and reused by the next run; `orange self update`
  prints the upgrade command with them, and `orange doctor` shows the mirrors in effect. The sha256 of
  the pinned uv is now in the installer (GitHub tarballs and PyPI wheels), so a mirror cannot change
  it. `[mirrors]` app settings (`preset`, `pypi_index`, `python_downloads`, `hf_endpoint`,
  `modelscope_endpoint`, `model_source`) for the optional components, with `orange_core.mirrors`.
- **Installation test** (M0 P1-7): `packaging/install_test.sh` installs as a new user (home under a
  Chinese path with a space), times download → `orange init`, runs a demo session and measures the
  installed size (`packaging/measure_install.py`). `.github/workflows/install-test.yml` runs it monthly
  on Ubuntu 24.04, macOS arm64 and Windows + WSL2, plus an informational `--mirror cn` job.
- `literature_scout.search_terms`: before the quick verification of a point without search queries
  (one you added), the `literature_scout` model suggests 2–4 keyword queries in the field's vocabulary;
  only the keywords reach the literature services, and they are kept as the point's search queries.
  `[literature] query_expansion` (default `true`) switches it off; it is skipped when the role has no model. Older runs replay without the new step.
- `evals/diagnose_novelty.py`: where is the source paper of each novelty item, and why is it missed
  (raw scratch recordings outside the repository); novelty-prior reports `recall_at_10_expanded` under
  `--runtime real`; a no-leakage test of the novelty runners.
- **CI job `tex (ubuntu-latest)`** (`.github/workflows/ci.yml`, `docs/dev/CI.md` §2): the real TeX
  compiles, which until now ran only on the development Mac (the `python` job installs no TeX and
  skips them). It installs a minimal TeX Live from Ubuntu's archive (`ubuntu-latest`, 26.04 with TeX Live 2025 on 2026-11-29; `latexmk`,
  LaTeX base / recommended / extra, `lmodern`, XeTeX, LuaTeX, `texlive-lang-chinese` for ctex and the
  Fandol fonts, `texlive-bibtex-extra` for `gbt7714`, `texlive-fonts-recommended` (ZapfDingbats for hyperref under XeTeX) and `unicode-data` (for luaotfload); nothing cached), checks that every program and
  template file is there, runs only the tests that compile and then `evals/run.py provenance --runtime
  demo --offline`, whose papers must all be built and read from their PDFs. Tests that compile are
  marked `@pytest.mark.needs_tex` (skipped without TeX) or `@pytest.mark.uses_tex` (also run without
  it) — `orange_core.testing_tex`, loaded by the root `conftest.py`; all 57 cases that start TeX in the
  fast suite are marked. With `ORANGE_REQUIRE_TEX=1` (that job) a TeX test cannot pass by not running:
  missing programs fail it, any other skip of it is a failure, and a test module skipped as a whole is
  a collection error. The job has not run on GitHub yet (nothing pushed), and it was not tried in an
  Ubuntu container (Docker not running on the development Mac).

### Changed

- The 300 MB core-size target of §5.16 / P1-7 was dropped (decision of 2026-11-29). The installation
  test (`packaging/install_test.sh`, `install-test.yml`) still measures and reports the installed size
  but no longer has `--max-core-mib` / `--size-gate` or a size verdict.
- `[privacy] local_models_only` no longer treats a `kind = "local"` provider on a private-network
  address (`10.x`, `192.168.x`, `gpu-box`, `*.local`) as local unless the user marked it
  `self_hosted`. Loopback addresses (`localhost`, `127.0.0.1`, `::1`, e.g. an `ssh -L` tunnel) are
  still local. The refusal (`models.local_only`) now names the fix: `orange provider self-hosted ID`.
- Run artifacts (`experiments/*/runs/*/artifacts/`) are git-ignored.
- New workspaces also ignore `papers/packs/` (writing packages); the first export adds it to older ones.
- **Novelty literature lookup** (explore card screen and quick verification; M0 P0-1 ①,
  `docs/dev/NOVELTY-RETRIEVAL.md`): besides the short all-terms keyword queries, one any-term query of
  the card's strongest keywords (only words the other queries send anyway), 20 instead of 10 works per
  query and source, the OpenAlex citation-graph neighbours of the first hits (works the best hits
  cite in common, works citing two of them; only public ids are sent, ≤ 3 credits), and a local BM25
  ordering of the whole pool against the full card on this machine. Privacy defaults are unchanged;
  with `external_search = "full"` OpenAlex also gets one semantic search of the card. Measured live on
  2026-11-29 (`keywords_only`): novelty-prior recall@10 0.2 → 1.0 on the gold set and 0/5 → 4/5 on the
  reviewer's cards — both development sets, not a held-out result; the offline gate, first measured on
  fixtures without abstracts (retrieval order only: 0.2), now replays the live ranking (1.0, see the
  abstract profiles below). A lookup costs ≤ 23 OpenAlex credits instead of 20.
- Evals: the novelty-prior and novelty-fresh fixtures were re-recorded with OpenAlex (2026-11-29);
  `summary.json` names the replayed recording of each literature set (`fixture_digest`). A
  re-recorded set is still compared with its baseline; only a fixture whose header names the
  recording it replaces (`replaces`) is a warning instead. novelty-fresh's fixture declares 6 OpenAlex
  list calls it could not record yet (`not_recorded`; credits), reported in a note.
- **Evals: the offline novelty gate replays the live ranking** (`docs/dev/NOVELTY-RETRIEVAL.md` §8).
  The local ordering reads an abstract only through its term profile (length, word count, term counts;
  `orange_core.literature.terms.AbstractProfile`), built from the text on this machine or read from a
  stored profile in the record (`Work.abstract_profile`) — one code path for the pipeline and the evals;
  no live ranking changed (56 item replays of the raw recordings, identical). Recordings of the novelty
  sets now store, in place of each abstract, its profile over the set's card terms only (salted 48-bit
  hashes; no text, no word or word pair that is not a card term), and every fixture loses free-text
  affiliations and e-mail addresses (contact data). On every raw recording of 2026-11-28/29 the
  sanitised replay gives the same complete ranking and the same requests as the live one (56/56,
  `evals/replay_equivalence.py`). The novelty-prior fixture was rebuilt (`evals/rebuild_fixture.py`):
  offline recall@10 0.2 → **1.0**, every source at its live rank; np-02's two OpenAlex list calls stay
  declared as not recorded (no credits left on 2026-11-29). novelty-fresh keeps a fixture without
  profiles until it is re-recorded (its OpenAlex part was recorded before profiles existed); its report
  says so. No privacy default changed. Review fixes: the fixture tests now refuse a profile vocabulary
  wider than the set's current card terms (the salt is public, so that restriction is what protects
  the abstracts); re-sanitising a fixture drops the keys of terms a card lost and re-hashes kept ones
  under a new salt, and its header names only the terms every profile keeps; the `incomplete` mark of
  a fixture's profiles follows the exchanges recorded before it had profiles (`no_abstract_profiles`)
  instead of never clearing.
- **Evals: novelty fixtures complete, first held-out result** (2026-12-04, after the OpenAlex credit
  reset; `docs/dev/NOVELTY-RETRIEVAL.md` §9). np-02's two declared list calls were recorded
  (novelty-prior: 0 misses, offline recall@10 still 1.0 with the same ranks), and novelty-fresh was
  re-recorded with abstract profiles and pruned (144 exchanges, no declared misses, no `incomplete`
  mark; its offline replay equals the live run item by item). The six post-freeze cards, which no
  design decision looked at, run live with all services: recall@10 **6/6**, every source at rank 1
  (0.1.0: 1/6) — six non-blind cards, so still no basis for a gate decision. No code changed.

### Fixed

- **Chinese papers set in Fandol reached the reviewers as garbage** (`docs/dev/WRITING.md` part 3 §2).
  XeLaTeX + ctex with the Fandol fonts (ctex's default on Linux / WSL) writes Adobe-GB1-5 fonts with
  `Identity-H` and no `/ToUnicode`; PDF readers decode them through the character collection, pypdf
  returned garbage code points (`ҕॉ໓ངҩ൫` for `参考文献测试`), so the reviewers, the hidden-text and
  personal-data checks and `review-external` read garbage, and the CI `tex` job's provenance eval
  counted 13 "numbers" (DOIs below a reference heading it could not see, garbage digits). The visible
  text now gives such fonts — Adobe-GB1, Adobe-CNS1, Adobe-Japan1, Adobe-Korea1 and Adobe-KR — an
  in-memory `/ToUnicode` from Adobe's mapping resources for PDF (release `20190401`, as in TeX Live;
  BSD-3-Clause; compact tables in `orange_core/pdftext/data/mapping-resources-pdf/`, 118 794 bytes, built
  by `scripts/build_cid_tables.py`, `third_party/mapping-resources-pdf/`), page by page; a font's own
  `/ToUnicode` is never replaced. Glyphs that still cannot be decoded (a collection without a table such
  as `Adobe-Identity`, an encoding pypdf does not read, CIDs without text) are shown as U+FFFD and listed
  in `HiddenTextReport.undecodable`; the self-check and `review-external` report them as a **minor**
  item (`undecodable_text` / `undecodable_text_external`, en + zh-CN, also in `review.md` and the
  terminal of `review-external`), never as a blocker. The provenance eval reads the PDF the same way
  (`extract_visible_text(include_hidden=True)`), treats a built PDF with undecodable glyphs, or one the
  reader refuses (more than 300 pages or 64 MiB, encrypted, malformed, missing), as unreadable (counted
  on the sources, marked `pdf_unreadable`, gate not computed), cuts the reference list also at
  a letter-spaced, numbered or colon-ended heading (`R EFERENCES`, `7 References`, `第 5 章 参考文献`),
  and `ORANGE_EVALS_CTEX_FONTSET=fandol` builds its Chinese papers in Fandol on macOS too (0 unsourced
  numbers). The license check also covers third-party data inside a wheel (a `packages/*/src/` folder
  with a license file needs its `third_party/<name>/UPSTREAM.md`).
- **Fandol PDFs imported into the knowledge base were indexed as garbage** (`orange_core.kb.ingest`
  docstring). Knowledge-base ingestion still called pypdf's `extract_text` alone, so the Chinese text of
  a PDF set in Fandol (or another Adobe-GB1 / -CNS1 / -Japan1 / -Korea1 / -KR font with `Identity-H` and
  no `/ToUnicode`) was chunked, embedded and retrieved as garbage code points, some of them digits. It now
  decodes such fonts the way the visible text does: the decoding moved from `papers/visible.py` into the
  shared `orange_core.pdftext` package (`fonts.py`; the tables and their `LICENSE.txt` moved with it byte
  for byte to `orange_core/pdftext/data/mapping-resources-pdf/`, their `NOTICE.md` with its paths updated,
  and their loader, with only its docstring updated, to `orange_core/pdftext/cidmaps.py`;
  `orange_core.papers.cidmaps` re-exports the loader), which imports neither `kb` nor `papers`
  (import-linter contracts, and `kb` must not import `papers`). Ingestion finds the codes each page
  shows by walking the page's content stream and its forms as pypdf reads them, so the visible text's
  results are unchanged. Glyphs that still cannot be decoded are indexed as U+FFFD, never as pypdf's
  guess, and the file is reported as **partly unreadable**: `Document.undecodable` (fonts, reasons,
  glyphs, pages), `SyncReport.partly_unreadable` and `RefreshReport.all_problems()` (`kb.problem.partly_unreadable`,
  en + zh-CN), kept in the index meta (`IndexStatus.partly_unreadable`). PDFs without such fonts are
  read exactly as before (136 of the 139 PDFs of the parser-bench corpus give byte-identical text; one
  ResNet figure, in two of the files, has an `Adobe-Identity` font without `/ToUnicode` whose two glyphs
  pypdf turned into control characters that were stripped: they are now U+FFFD and reported). A PDF
  indexed before is read again on the next refresh only if it has such a font (a look at its fonts;
  `IndexedDoc.pdf_text` records `kb.ingest.PDF_TEXT_VERSION`); the others are not re-embedded. Cost: a
  253-page Fandol PDF takes 8.0 instead of 5.4 ms per page (its content streams are parsed twice);
  other PDFs take as long as before.
- **The recorder check missed what XeLaTeX's converter, BibTeX and biber read, and could fail open**
  (`docs/dev/WRITING.md` §6; a conformance check of the recorder rules against the code). With the
  sanitizer bypassed, a `\special{pdf:fstream …}` made xdvipdfmx — which latexmk and XeTeX ran
  without a recorder — embed any file in the PDF of a XeLaTeX paper (the Chinese template), and a
  `\bibdata{/abs/path}` in the `.aux` made BibTeX copy that file into `main.bbl`; both builds were
  accepted. XeTeX now writes an XDV file (`latexmk -xdv`, `xelatex -no-pdf`) that Orange converts
  itself, on standard input (the same PDF XeTeX writes, byte for byte), only after the recorder check
  of the passes so far and an XDV check: an allowlist of specials (`pdf:fstream`, `pdf:mapline`,
  `dvipdfmx:config D`, `ps:` … are `special_refused`), pictures and font files inside the build folder
  or the TeX installation, and the page structure xdvipdfmx reads. Every pass — BibTeX and biber too,
  also under latexmk (`$bibtex` / `$biber`) — runs through Orange's wrapper, which refuses `\bibdata`,
  `\bibstyle` and `\@input` names that could lead outside, remote or globbed biber data sources, an
  unsafe `.bcf` and a `biber.conf` in the build folder before the program runs, and records the files
  it will read; `.conf` joins the files a document may not write. Folders are compared by identity
  instead of spelling, so a workspace opened in another letter case on a case-insensitive disk no
  longer fails every build, and a TeX tree spelled differently (or through `/System/Volumes/Data`) is
  still dropped when it is the home folder, a parent of it or holds the paper. The check fails closed:
  an empty, unreadable or malformed record (no absolute `PWD` of the build folder, no `main.tex`, a line
  that is not `PWD` / `INPUT` / `OUTPUT`, NUL bytes) is the new `recorder_invalid`; a TeX pass without
  its record, or no record while TeX produced a log or `.aux` (not only a PDF), is `recorder_missing`;
  an error inside the check is `recorder_invalid` and deletes `build/` (it used to escape, leaving the
  unchecked log to be served as the previous build's), as does an interrupted run. `GET …/pdf`
  refuses a successful build that recorded no PDF hash and serves the very bytes it hashed (the file
  was opened again), and the self-check reads the PDF the same way. Messages en + zh-CN; the writing
  job's fix loop never hands the new codes to a model. WRITING.md now lists every font folder,
  `/dev/null` and the drop rules as the code applies them. New tests in `test_tex_recorder.py` cover
  each rule (each fails when its rule is undone).
- **TeX tests that only passed on TeX Live 2026**: the two recorder-check tests made TeX read a file
  by absolute path under `openin_any=p`, which only TeX Live 2026 ignores; TeX Live 2023 (Ubuntu
  24.04) refuses such a name (its `texmf.cnf`), so they would fail there (not yet run on TeX Live
  2023). They now run TeX with `openin_any=a`, so every TeX Live reads the file and the check has to
  stop it; a new case checks the installed TeX as it is (read and stopped, or refused). The LuaLaTeX
  test now needs `luaotfload-tool` as well: Debian's `texlive-latex-base` links `lualatex` without
  luaotfload, where the test would fail instead of skipping.
- **Generated files could be written through a link** (`docs/dev/WRITING.md` part 1 §1, part 3 §4):
  the review job wrote `reviews/round-<N>/*` and both the writing and the review job wrote
  `reports/<job>.md` with a writer that followed linked folders, so a `reviews/`, `round-<N>/` or
  `reports/` that was a link (a cloned repository keeps them) put Orange's files outside the workspace;
  the AI-use ledger was appended to through a link (`open(…, "a")`), figure provenance and an external
  review's `.gitignore` were written through one, and its file modes were set on a link's target. They
  now all go through `papers/files.py` (`mkstemp` + `os.replace`, `fsync`-ed as before; the ledger with
  `O_NOFOLLOW`): `reviews/`, `round-<N>/` and `reports/` are folders Orange makes, so a link there is
  refused wherever it points (`papers.file_link`), and a writing or review job with one — or with a
  linked `ai-use.jsonl` — is refused before it exists. The review rounds were read through a linked
  `reviews/` (`list_rounds`, `read_round`, the `response` / `revised` flags, the record of an
  interrupted revision): a linked `reviews/` now has no rounds, a linked round file is not read.
  User-visible: such a paper shows no self-check rounds, its ledger view and build answer "… is a link".
- **The build accepted a section file linked to another file of the paper** while the writing job, the
  reviser and the section view refuse every link: the sanitizer now refuses a section or `\input` file
  that is a link — new build issue `file_link` (`papers.source.file_link`), a dangling link included —
  and reads every TeX source through `papers/files.py`, so the build and the writing job accept the
  same files. A link out of the paper, `path_outside_paper` before, is now reported as `file_link`.
- **A build step that ran twice left a PDF that was no longer served** (`docs/dev/WRITING.md` §6):
  steps of durable jobs run at least once, and a re-executed build step rebuilt `build/main.pdf` with
  new timestamps and a new trailer `/ID` while `paper.built` kept the first PDF's SHA-256, so
  `GET …/pdf` answered "has no built PDF" and a self-check job failed in its next round. Builds are
  now **reproducible**: `main.tex` sets a fixed `/ID` from the sources' fingerprint (pdfTeX
  `\pdftrailerid`, LuaTeX `\pdfvariable trailerid`, XeTeX the xdvipdfmx `pdf:trailerid` special), and
  TeX runs with `SOURCE_DATE_EPOCH` = the paper's creation time and `FORCE_SOURCE_DATE=1` (TeX Live
  and Docker), so the same sources give a byte-identical PDF (verified with pdfLaTeX and XeLaTeX, the
  English and the Chinese template; LuaLaTeX at the engine level). User-visible: the PDF's creation date and
  `\today` are the paper's creation date. When a re-executed build still differs (changed sources,
  another TeX), it is recorded too, under `<key>:rev<revision>`, so the last build always describes
  `build/` and its PDF is served; the build is now recorded while the build lock is held. The review
  job's double-execution test runs its build steps twice as well.
- **Hidden text reached the reviewers** (second review of the review stage; `docs/dev/WRITING.md`
  part 3 §2): `extract_visible_text` did not fail closed in five ways, each rendering identically to the
  page without the text. (1) pypdf looked a form's resources up through a non-standard `/Parent` and
  extracted a form Orange never interpreted: every rewritten form now names the resources Orange used
  and has no `/Parent`. (2) Visibility was tested at the glyph origin only: the glyph's **box** (0.7 em
  high, its advance wide, through the full matrix; a Type 3 glyph's `/FontBBox`) must now be on the page
  and inside the clip, standard-14 fonts without `/Widths` advance by their AFM widths (they advanced
  0.5 em, so text ran off the page unseen), fonts without any widths are tested wherever their glyphs
  may lie, and `tiny_font` measures one em across the baseline (`|det| / |baseline|`: a skewed or
  collinear matrix that flattens the glyphs is tiny). (3) Clips were their bounding box and text clip
  modes were ignored: clip paths are now tested on their shape (non-zero / even-odd; two 1-pt squares,
  a ring), and glyphs shown with `Tr` 4–7 make a clip of unknown shape, so what follows is clipped.
  (4) A cover counted only alone, opaque and half a glyph in size: the paints after a glyph are now
  composited at nine points of its box (several thin white rules side by side, two layers of 90 %
  white), Type 3 glyph procedures are interpreted as paints, glyphs ≥ 18 pt cover much smaller earlier
  text, and a soft mask, a blend mode other than Normal or a transfer function in an ExtGState hides the
  text under it (`transparent`; an ExtGState `/Font` sets the size). (5) Only `/D /OFF` was honoured:
  `/BaseState`, `/ON`, `/AS` View auto-states and membership dictionaries (`/OCMD` with `/P` or `/VE`)
  are now evaluated, and an `/OC` target Orange cannot evaluate hides its content. Case (4) worked
  through plain LaTeX the sanitizer accepts (three white `\rule`s): the sentence reached both reviewer
  prompts and the gate passed with no `hidden_text` blocker; it is now stripped and blocks.
- **A trimmed figure blocked "ready to submit"**: text that `\includegraphics[trim=…, clip]` cuts off was
  a `hidden_text` blocker. It is now its own reason `clipped_figure` (text of a form XObject the page shows
  at least 10 % of) and Orange's check `clipped_figure` (minor, en + zh-CN); the blocker keeps every other
  reason, and `hidden_pieces` counts only those. A form the clip hides almost entirely stays `clipped`.
- **The authors' names reached the models** through the sentences that cite a work (citation reviewer)
  and the section body (reviser), which were not redacted. Every prompt block built from the paper's
  sources — citing sentences, claims, the ledger's names, the title, the reviser's items and references —
  now reads `[author block removed]` where it carries a `paper.toml` author's name, e-mail, ORCID or
  affiliation, and a section whose own body carries one is not revised (new section status
  `personal_data`, listed for the authors).
- **The family rule had gaps**: a reviewer on the very same model as the section writer, or on a model
  of an unknown family, was allowed, and a reviewer's fallback of the writer's family could answer. One
  model is now one family whatever the catalog knows (also the same model id at two providers); an
  unknown family that must be compared is refused (409 `models.family_unknown`; declaring the family in
  `~/.orange/models.toml` allows it); reviewers are also checked against every model the AI-use ledger
  records for the paper's sections; fallbacks of an avoided or unknown family are dropped from reviewer
  calls, and an answer served by such a model fails the reviewer (`models.same_family`).
- **A revision saved twice stopped the job**: the save step compared the revision with the section file,
  which an earlier execution of the same step had already written, so a re-executed step (steps run at
  least once) answered `unchanged` / `not_addressed` and the job stopped with `revision_unchanged`. It
  now compares with the text the input step read, and passes that file's SHA-256 to the save, so an edit
  the authors make while the reviser works is kept (new section status `edited`) instead of overwritten.
- **Someone else's manuscript could land in a workspace's git history**: `review-external --out` inside
  a workspace (a relative `--out` typed in the project folder resolves there) was accepted, and the
  workspace's snapshots then committed the manuscript's text. A results folder inside the current or any
  registered workspace (by real path; also the default folder under an Orange home inside one) is now
  refused before the manuscript is read (409 `papers.external_review_in_workspace`, en + zh-CN), and the
  results folder carries a `.gitignore` of `*`.
- **Links in a paper folder** (review of the writing job and the paper pages; `docs/dev/WRITING.md`
  part 1 §1): a paper folder from a cloned or shared repository can hold symbolic links, and the writing
  job read `outline.md` and the section files through them, so a link to `~/.ssh/id_ed25519` or
  `~/.orange/server.json` reached the outliner or the section writer, and `GET …/outline` showed it.
  Every read of a paper file whose text goes to a model or a client (the writing job, the compile fixer,
  the reviser, the outline view, save and confirmation, the section view, the files of a review round)
  and every write Orange makes in the folder now go through one barrier (`papers/files.py`): a link —
  or a file or folder whose real path lies outside the paper — is refused with the new error
  `papers.file_link` (422, `details.file`; it replaces `papers.section_invalid` / `outline_not_pending`
  with `reason: link`, whose messages named the wrong cause), and a writing job is refused before it
  exists when `outline.md` or a section it writes is a link. Writes used a fixed temporary name
  `.<name>.tmp` and followed a link planted there, so `PUT …/outline`, `cite-check`, `values`, the build
  and the writing job could overwrite a file outside the workspace; they now create the temporary file
  with `O_EXCL` under a random name, refuse a linked target or folder, and never create or remove
  anything outside the paper. `GET …/sections` marks a linked file (`link: true`), and the web shows it
  as "A link: not read" instead of "File missing".
- **Confirming an empty outline** while the writing job waits for it (`outline.md` saved empty from the
  web, or cleared in an editor): the outline route and the inbox stored the answer first and then
  refused the confirmation, so the question was used up and the job failed with an untranslated
  message. The confirmation is now checked before the answer is stored (409
  `papers.invalid_transition` `no_outline`; new `check` hook of `QuestionService.answer`): the question
  stays open and the job keeps waiting. An outline emptied after the answer was stored is read by the
  job as a change request — the outliner proposes again — instead of failing it.
- `GET …/papers/{pid}/reviews/{round}` accepts only ASCII digits: "²" returned 500 and "١" was read as
  round 1 (`orange paper reviews W1 --round ²` printed "Something went wrong inside the Orange server").
- **Stored abstract profiles are bounded like an abstract** (`docs/dev/NOVELTY-RETRIEVAL.md` §8.1): the
  connectors accept `orange_abstract_profile` from any response, and an unbounded `length` (10^400) made
  the novelty ranking raise `OverflowError`, or (10^15) switched off the length normalisation of every
  other work. A profile with `length` or `words` above 50 000, or more counted occurrences than
  `length`, is now refused (the fixtures' largest has 391 terms).
- CLI help: catalog texts are escaped for Rich, which took `[@key]`, `[review]` and `[user@]` for markup
  and dropped them ("every  must be a verified library entry", `compute add --jump`).
- Web: "Start self-check" is offered only in the statuses the server reviews (`drafting`, `built`,
  `revising`, `reviewing`; it was enabled in `outline_confirmed` and always refused). The zh-CN user
  guide named a command that does not exist (`orange models route`; it is `orange model set`).

- **Numbers a model hides from the checks** (second review of the writing job; `docs/dev/WRITING.md`
  part 1 §4, part 2 §3): model-written text could print invented results that passed lint-numbers and
  the citation gate. A control word that prints nothing no longer counts as the letters of a name
  (`\relax95.\relax3` printed "95.3") and is glue between digits (`$8\relax7.\relax6$`,
  `\ensuremath{7}\ensuremath{7}.\ensuremath{4}`, `\tag*{63.\relax2}`, `\ov{key}\relax7`, `\hspace{0pt}`,
  `\kern0pt`, `\left.`, zero-width characters …); next to an exempt number every command that is not
  known to print a visible mark is reported. Model text may no longer define commands or environments
  (`\newcommand`, `\newenvironment`, `\DeclareMathOperator`, `\newcolumntype`, `\crefname` …; new issue
  `macro_definition`; `\newtheorem` and the author's own definitions in a revised file stay allowed) or
  print counters (`\thefootnote` after hidden `\footnotemark`s, `\thepage`: every `\the<counter>`), and
  a bare `\ref` / `\pageref` needs a reference word before it ("Table~\ref{…}"). Prompts
  `section_writer.write` / `repair` / `revise` and `latex_fixer.fix` v2 say so. In the author's own text
  `\kern0pt5` now ends the dimension at the unit, as TeX does.
- **Writing job**: `POST …/papers/{pid}/outline {action: confirm, note}` with a note that asks for a
  change ("confirm, but drop C1") confirmed the outline and the job drafted the unrevised one; it is now a
  change request, as in the inbox (with no question open it is refused). The job no longer writes a
  section or a compile fix over an edit the author saved during the model call (the edit is kept, the
  report says so). A repaired section records the model that drafted it and, when a fallback model
  served the repair, that one too (AI-use ledger and statement). When the server pauses or cancels a job
  that waits for an answer, the report and the final progress (phase `paused` / `done`) are written
  before the state change — also for a paused job that is cancelled; a pause used to leave the panel
  at "waiting".
- **Provenance eval**: a paper that TeX fails to build while TeX is installed is a failed unit and the
  gate is not computed — the approximation from the sources cannot see TeX tricks, so an adversary that
  also broke the build passed the gate. The hostile writer now also types the constructs above.
- **Novelty lookup** (review of the change above): an agent point's search queries no longer include
  the lookup's own any-term query or, with `external_search = "full"`, the semantic search's card
  text (later verifications re-sent them as keyword queries); a work whose record has no abstract
  keeps its retrieval place when its title contains every key term of a query, instead of always
  falling behind the works with an abstract.
- Evals: novelty-fresh no longer expands the citation graph from the source paper or from works
  published after the cutoff; `evals/run.py --record-missing` no longer lets the local OpenAlex credit
  gate refuse requests the fixture holds, and never adds a 429 to a fixture.

- **Budget ledger after a crash**: a model request in flight when the server died, and a call
  re-executed because its step was not recorded, were billed by the provider but missing from the
  ledger (the first drill run measured 7.3 % under the bill, with 8 kills). Every execution of a
  durable call is now charged; one that never returned is charged as `interrupted` (estimated, with
  the cost of the execution that followed). After the fix the drill measures 0.000 %.

- `install.sh` stopped with `unbound variable` on macOS whenever its messages were in Chinese (the
  default for a Chinese locale): `$VAR（` made bash read the full-width parenthesis as part of the name.
- `install.sh` created `~/.orange` with mode 0755; it is now 0700, as Orange expects (§5.17).

### Known limitations

- Third-party packages are pinned by version but not hash-checked at install time (`uv tool install`
  ignores hashes in constraint files).

## [0.1.0] — 2026-11-27

First build: the M0 technical validations, M1a node 1 (the research-point engine, driven from the
CLI) and parts of node 2 (the web board). For personal use.

### Added

- **Workspace and state** (§5.1, §5.19): `orange init` creates the project layout. An append-only
  event log (`.orange/events/YYYY-MM.jsonl`) with idempotency keys is the source of truth, and a
  rebuildable SQLite projection (`.orange-cache/state.db`) sits on top of it. Also: `orange.toml`
  with a schema version, `orange migrate`, `orange doctor --rebuild`, `orange export`.
- **Research direction** (§5.5): a 6-item clarification checklist computed by an analyze job. A
  rough direction gets a domain scan (OpenAlex retrieval plus an LLM synthesis of 3–8
  sub-directions whose key works must come from the retrieved set) and a scope question. A detailed
  direction gets one blocking question per missing item, and the answers go to
  `direction/clarifications.md`.
- **Autonomous exploration** (§5.5), as durable DBOS jobs, in rounds:
  - three explorer perspectives;
  - fuzzy deduplication against points and negative memory;
  - a literature novelty screen that discards hallucinated keys;
  - judge-panel scoring (≥ 3 judges, ≥ 2 families);
  - UCB top-k selection;
  - verification and venue assessment.

  Stops at the time window, budget, round limit or idle rounds. Pause / resume / cancel; reports in
  `direction/reports/<job>.md`; live `job.progress` with stable phase and activity keys.
- **Verification**: quick depth (wider literature search, novelty re-check, reasoning verification
  by ≥ 2 model families). Standard and deep fall back to reasoning verification and record why; deep
  adds a third family and assesses every target.
- **Research points** (§5.2–§5.4): the full state machine with flags (needs_input, paused, failed,
  stale), seven scoring dimensions with evidence, graded conclusions, user-added points (card
  completion, point-level questions), pin / select / archive / restore, generated
  `points/<id>-<slug>/point.md` views and `orange point sync`.
- **Venues** (§5.4): 15 tier profiles (CCF A/B/C, SCI JCR Q1/Q2, EI, PKU core, workshop) and 3
  venue profiles (NeurIPS, ICLR, JCP), target venues with priorities (`orange venue …`), the save
  rule, gap lists.
- **Questions** (§5.6): a typed inbox. Code rules decide what blocks; a point-level question
  blocks only its point. `orange inbox` / `orange answer`.
- **Models** (§5.7, §5.9): Model Registry with 16 provider presets, a models.dev catalog snapshot,
  three-level role routing, fallbacks, judge-panel diversity rules, keys in the system keyring
  (encrypted-file fallback, `ORANGE_SECRET_<ID>` for CI). Only `orange-runtime` imports pydantic-ai.
- **Literature** (§5.8): OpenAlex, Crossref, arXiv and DBLP sources with rate limits, an HTTP
  cache, polite-pool e-mail and a keywords-only privacy mode; `orange api` also stores Unpaywall and
  Semantic Scholar credentials.
- **Budget** (§5.9): metered runtime, cost ledger by role / stage / point / model / day, a job pauses
  when its budget is exhausted, `orange budget raise`.
- **Knowledge packs and skills**: built-in, user and project layers, `orange kb`, `orange skill`,
  built-in skills under `content/skills/`.
- **Local server** (§5.17): FastAPI on 127.0.0.1 only, Host / Origin checks, `X-Orange-Client` on
  mutations, a 0600 token file, a single-use web login code → HttpOnly cookie, REST + SSE
  (contiguous `seq`), app settings API (`GET/PATCH /api/config`), AG-UI chat with approvals, orphaned-job
  handling, zero telemetry.
- **CLI** (Typer + Rich): every command above, `--json` output, English and Chinese.
- **Web board** (React + Vite): workspaces, overview, point board and detail, inbox, direction,
  exploration panel, settings (including target venues), chat; English and Chinese.
- **Demo mode** (`ORANGE_RUNTIME=demo`): the whole flow offline with scripted models and canned
  literature, no API keys.
- **M0 validations as tests**: DBOS crash recovery (P0-2), runtime contract tests (P0-3), web
  skeleton (P1-6), security self-test (P1-8). About 3,900 tests, none of which call an LLM or the network.
- **Packaging** (§5.16): `scripts/build_release.sh` builds five wheels; the web UI is in the
  orange-server wheel and the content (prompts, locales, venue profiles, catalog, skills) in the
  orange-core wheel. `constraints.txt` is exported from `uv.lock`, and `SHA256SUMS` lists the
  checksums. `packaging/install.sh` is a one-line installer: pinned uv, Python 3.12, mirror
  support, no automatic updates. `packaging/smoke_test.sh` runs a sandboxed install test.
- **Docs**: README (Chinese and English), user guides (`docs/user-guide/`), engineering contract
  (`docs/dev/ARCHITECTURE.md`), pipeline design (`docs/dev/EXPLORE-PIPELINE.md`), CI and licence
  policy (`docs/dev/CI.md`).

### Not yet built

MVE experiment runner (only a local-subprocess `RunSpec` skeleton), writing and LaTeX, the Word
channel, review, Docker / SSH executors, Elo tournament, Zotero, optional components (local
embeddings, MinerU, GROBID, TeX), desktop shell, TUI chat, native Windows, downloads by `orange self
update` (it only prints instructions).

### Known limitations

- Releases ship wheels only: an sdist of orange-core cannot rebuild its bundled content (see
  `packaging/README.md`).
- Installs from git include no web UI, because the built assets are not committed.
- `orange self update` suggests `uv tool upgrade orange-cli`. That command is a no-op for
  installer-based installs; re-run the installer with `--force` instead.

[0.1.0]: https://github.com/BennettL569/Orange-agent/releases/tag/v0.1.0
