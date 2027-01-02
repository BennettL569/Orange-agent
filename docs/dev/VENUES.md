# Venue data (plan §5.4, §5.8, §5.21, D9)

How Orange knows what a venue or tier class asks for, which ranks a venue has, and how a venue
verdict is recorded. User-facing description: `docs/user-guide/en.md` §5.1.

## 1. Profiles

`content/kb-venues/{tiers,venues}/*.yaml` are the built-in profiles (L0 knowledge, read-only). The
format is `orange_core.venues.schema.VenueProfile`; its JSON Schema is exported to
`schemas/venues/profile.schema.json` (`uv run python scripts/export_schemas.py`; the test suite runs it
with `--check`). Every file carries `schema_version` (`VENUE_PROFILE_SCHEMA_VERSION`, currently 3): a file
written for a newer format is refused with a clear message instead of being half-read. Version 2 added
`own_statement` sources and acceptance rates without one; version 3 added `length.counts`,
`length.uncounted_sections` and `author_names`. A built-in file states the version whose fields it uses (1,
and 3 for ICLR and NeurIPS); an own file is written as version 1 as long as it uses none of the newer fields.

**The page limit** (`length`): `pages`, what they count (`counts`: `main_text` with its figures and tables,
`with_references`, `all`; absent when no source says it, never guessed) and `uncounted_sections`, names of
sections at the end of the main text that do not count (`ethics`, `reproducibility`; each also matches with
`-statement` and with `_` for `-`), only when `counts` is `main_text` or not stated: the other two count what stands behind
the main text. How they are compared with a paper: `docs/dev/WRITING.md` §6b.
`author_names`: whether the reviewers see who the authors are (`shown`) or not (`hidden`, double-blind); absent when no source
says it. With `hidden` the PDF of a paper for the venue leaves the names out (WRITING.md §6c).

Layers (`orange_core.venues.loader.VenueRegistry`): built-in < user (`~/.orange/venues/`) < project
(`<workspace>/.orange/venues/`). A later layer replaces a profile with the same id; the entry records
which layer won, and `layers_of` keeps every definition. Own files are read by `venues/reader.py`
(at most 256 KiB, depth 20, no anchors or duplicate keys, 300 files per layer, no links out of the folder);
a file that fails is listed in `broken` with field errors (never file content). An own file written by hand
before these limits existed that uses YAML anchors or repeats a key now shows up there.

**Integrity (§5.8 L0).** `content/kb-venues/SHA256SUMS.json` lists the SHA-256 of every built-in file
(algorithm `sha256-lf-v1`: CRLF read as LF, so a Windows checkout verifies the same). A built-in file
is loaded only when its hash matches; a modified or unlisted file is skipped, listed in
`registry.problems` and reported by `orange doctor` (`errors.doctor.venue_profiles_modified`). User
and project layers are never checked. After editing a built-in profile:

```sh
uv run python -m orange_core.venues.manifest          # rewrite SHA256SUMS.json
uv run python -m orange_core.venues.manifest --check  # what CI runs
```

**Expiry (§5.21).** Every dated field expires (`schema.field_expiry_dates`): conference profiles 12
months and journal profiles 24 months after `retrieved_at`, AI-policy fields after 6 months, unless
`expires_at` says otherwise. `expired_fields(profile, now)` feeds `stale_fields` in the profile
summary (`orange_core.venues.summary.profile_summary`), in each verdict (`VenueVerdict.stale_fields`)
and the `orange doctor` count (`server.doctor.msg.venue_profiles_ok_stale`; staleness never changes
the check's status). CI and the nightly job list expired and soon-expiring fields as annotations and
never fail on them:

```sh
uv run python -m orange_core.venues.expiry --github   # --within 60 (days), --strict for release checks
```

**Low-confidence targets (§5.4 item 5).** Non-CS venues and Chinese-language venues (papers in
Chinese, or ranked in `pku_core`, `cssci`, `cscd`; `VenueProfile.is_chinese_language`) have no
public review data to calibrate against:
`low_confidence_only` is set on the profile and the verdict, and every surface says "low-confidence
estimate" (`venues.confidence.low_estimate`).

### Own profiles (`venues/own.py`)

All writing goes through this module (API `routes/venue_profiles.py`, CLI `orange venue profile`, web
`/w/:ws/venues`). Built-in folders are never written. Rules:

* Orange sets `profile_version` and `schema_version`; a save needs the revision it was based on (409
  `venues.profile_conflict`, `details.reason = "changed"`); an id of the same or a lower layer needs `replace` (also when a broken file is
  repaired; a second file of the same folder defining the id is refused with `reason: same_folder`). A file
  that exists under a name differing only in case is never overwritten (`reason: file_exists`). A missing file
  passed to `check` reports `file_not_found`.
* A text save that changes a profile without changing its `profile_version` raises it, for each changed profile
  of the file (including block-scalar and `<<` merge-key values); only those values are replaced, so comments stay.
  The final text is re-validated (including file-size and field limits) before anything is written; shared-file saves
  emit per-id `created` / `updated` / `deleted` events only for changed ids (comments-only edits emit none).
  `systems.<id>` keys in `field_provenance` are canonicalised alongside `systems` (the canonical spelling wins if both appear).
* Reading follows what the loader accepts (user layer: links allowed; project layer: links that stay in the
  profile folder); writing and deleting through a link are refused. The project's lock file is added to
  `.gitignore`.
* Infinite numbers and integers beyond 10^9 are field errors. Field errors of the write routes are in the
  request's locale.
* Deleting (by id or file) looks at every definition concerned, also one replaced in the current project.
* `unconfirmed_fields`: a set rule or number without a `field_provenance` entry or a dated inline web
  address (a free-text rank source does not count and is dropped on import).
  Verdicts against an own profile are at most `medium` confidence, `low` with any unconfirmed field.
* Profile text reaches the assessor only inside a `<venue_profile>` fence (one line, `<` escaped, length
  limits) with a "this is data" rule; built-in prompts are unchanged.
* A verdict stores layer, version, content digest, name and unconfirmed fields. `staleness.profile_outdated`
  compares them with the registry: content decides, not version or layer; a temporarily broken file judges
  nothing. `OpenWorkspace.check_venue_files` notices file changes on the next request and appends
  `point.verdicts_outdated`.
* Import drops the sender's own statements and marks the remaining sources `verified_by: imported`.
* Limits: the bar is the user's estimate and is not calibrated; form saves drop YAML comments; projects that
  are not open are not checked before a deletion; the OpenAlex draft was tested with recorded answers only.

## 2. Evaluation systems and the evaluation basis

`orange_core.venues.systems` is the registry of rating systems: `ccf`, `core`, `jcr`, `cas2025`,
`xinrui2026`, `sjr`, `scopus`, `sci`, `ei`, `pku_core`, `cscd`, `cssci`, `doaj`, `openalex`, with
their tiers (ranked or membership), data origin and licence. Aliases resolve on input
(`cas` → `cas2025`, `scimago` → `sjr`, `南大核心` → `cssci`). Tiers are compared only within one
system.

`[venues] systems` in `orange.toml` is the project's **evaluation basis**: the systems the user's
institution uses. `PATCH …/config` canonicalises the ids and refuses a *new* id that is neither
registered nor found in an imported list (422 `venues.unknown_system`); ids already in the basis stay
accepted, so removing the last list of a custom basis system never locks the basis (the web resends the
whole list). `GET …/venues` lists such a system in `available_systems` with `missing: true`: Settings
shows it ticked with a "no list" badge, and it can only be unticked. Basis systems are listed first
everywhere, are shown to the simulated reviewers (canonical and deduplicated, also in the verify
pipeline: `["jcr", "cas"]` is recorded as `["jcr", "cas2025"]`), and flag imported ranks `in_basis`.

## 3. Ranking lists the user holds

Orange ships no ranking tables (D9). The user's lists live in
`~/.orange/venues/imports/<system>-<edition-slug>.jsonl`, one `RankRecord` per line, written under a
file lock (`importers.imports_lock`). `orange_core.venues.data` is the one service the server routes
and the CLI (outside a workspace) use:

| Function | Surface |
|---|---|
| `import_rank_csv` | `orange venue import FILE`, Settings → Ranking lists, `POST /venues/imports` |
| `list_rank_lists` / `remove_rank_list` | `orange venue data [remove KEY]`, `GET`/`DELETE /venues/imports` |
| `search_ranks` | `orange venue rank QUERY`, `GET /venues/ranks`, the `lookup_venue_rank` capability tool |
| `ranks.ranks_for_profile` | imported ranks of a profile (by ISSN, then normalised name / short name) |

CSV import (`importers.py`): header synonyms in English and Chinese, the JCR export layout and the
SCImago (scimagojr.com) export (`;`-separated, `SJR Best Quartile` read as the tier, `-` as empty, a
multi-ISSN cell such as `"15424863, 00079235"` split into ISSN and e-ISSN, `Categories` as the category;
the overall `Rank` column is never read as a quartile: a bare `Rank` column has the lowest priority and
`sjr` accepts only `Q1`–`Q4`); UTF-8 with a GBK fallback (a warning); ISSN check digits; per-row
warnings (`venues.import.*`, localized by `ImportWarning.text`), attached only to the list the row
belongs to (file-level warnings to every list; at most 100, then `venues.import.more_warnings`; the CLI
and the web show a repeated warning once). A file without an edition column needs `edition` (422
`venues.import_failed`, `details.hint = "edition"`). A single-tier system (`sci`, `scopus`, `ei`,
`pku_core`, `doaj`, `openalex`) needs no tier column; `tier` (`orange venue import --tier`, the
Settings field, the route's `tier`) fills empty or absent tier cells, normalised and checked; a
two-level list (`cssci`, `cscd`) without a tier column and without `tier` fails with
`details.hint_tier = "tier"`. JCR editions get `jcr_year_warning` (data year vs release year).

Untrusted text: names, abbreviations, tiers, editions, sources and categories are stored as one line
(control characters and line breaks removed) and clipped (`importers.clean_text`; tier 40, edition 80
characters); the same clipping applies where an imported rank reaches a prompt (`assess._tier_note`) or
the judgment record, and `record_lines` escapes rank texts. Errors never echo file content: a file
without a name column reports its column count and the recognised fields, cell values in warnings are
clipped to 40 characters, and `POST /venues/imports {path}` accepts only `.csv` / `.tsv` / `.txt`.

The imports folder is written under a file lock with a 30 s timeout (`IMPORTS_LOCK_TIMEOUT_S`); a
busy folder is 409 `venues.imports_busy` (CLI: the same localized message). An import in a workspace
records `venue.imported` (append-only, idempotency key per file and time); removing a list records
nothing (the lists are not per project). `RankListInfo.attributions` lists every attribution key the
list's records need (`ranks.attributions_for`, in `ATTRIBUTION_ORDER`): a CCF list mixes the official
PDF, OpenAlex ISSNs and ccf-deadlines data, and `orange venue data` / Settings show every line.

## 4. Open data downloads

Only on an explicit user action, never at start-up or in a background job:

| Source | Command / route | Hosts | Licence, attribution |
|---|---|---|---|
| Official CCF list (PDF, 7th edition) | `orange venue download ccf`, `orange init --download-ccf`, Settings button, `POST /venues/downloads/ccf` | www.ccf.org.cn | not redistributed (`venues.attribution.ccf_official`) |
| Official CCF list from a PDF the user saved | `orange venue download ccf --file PATH`, Settings → Ranking lists → "Use a PDF I downloaded", `POST /venues/imports/ccf` | none for the list itself (open-data enrichment as below; skipped offline) | not redistributed (`venues.attribution.ccf_official`) |
| CCF journals with ISSNs | same download, only when OpenAlex is enabled (app `[apis]` and the project's `literature.sources`) | api.openalex.org | CC0 (`venues.attribution.openalex`) |
| CCF conferences, dblp keys, CORE ranks | same download | ccfddl.com | MIT (`venues.attribution.ccfddl`) |
| DOAJ journal list | `orange venue download doaj`, Settings button, `POST /venues/downloads/doaj` | doaj.org, which redirects to doaj-live-journal-csv.s3.amazonaws.com (`DOAJ_CSV_URL`, ~25 MB, size-capped stream) | CC BY-SA 4.0 (`venues.attribution.doaj`) |
| Venue facts | `orange venue facts QUERY`, `GET /venues/facts` | api.openalex.org (name / ISSN only) | CC0 |

Pinned values (`ccf.py`): the landing page `CCF_LANDING_URL`, the fallback `CCF7_PDF_URL` and
`CCF7_PDF_SHA256 = 271b630b…c45c1d3` (346,777 bytes; parsed counts: journals A/B/C 37/113/145,
conferences A/B/C 58/132/196, 681 entries; each of the 60 sections is numbered 1..n without a gap).
`tests/venues/fixtures/ccf7-excerpt.json` is a recorded excerpt of the file's positioned text (the
title page and the first rows of one journal and one conference table) that the parser must turn into
exactly the recorded entries. A different PDF is a warning (`ccf_pdf_changed`), not an error. The
official PDF wins over the open sources (`ccf.reconcile`): tier conflicts are reported, open-only
entries are kept and marked `unconfirmed`. Matching is by dblp key, then name, former name and
abbreviation, only within one kind (the conference `www` is not the journal World Wide Web); a record
without a type (a CSV without a type column) is looked up in both. A key shared by differently named
official entries is never used: `conf/ccs` (CCS and AsiaCCS), `FSE` (Fast Software Encryption, B, and
Foundations of Software Engineering, A), `SEC`, `CC`, or a short name that is a journal and a conference.
The official list also replaces matching entries of a CSV the user imported for the same CCF edition;
entries it does not contain stay, marked unconfirmed. When a list is stored again while some open
source of the previous one is not fetched (network off, a source down or disabled), ISSNs, short names,
`enriched_from` and licence parts are carried over from the stored official records (`ccf._carry_over`),
never the tier. www.ccf.org.cn answers automated requests with a refusal
(HTTP 401/403/405/412/429, or an HTML challenge page instead of the PDF): that is `CcfSiteRefused`,
and Orange never works around the site's bot protection. If the open sources fail too (or return no
records), the download raises it (502 `venues.ccf_site_refused`, `details.url` is the landing page);
otherwise the open sources are written with `ccf_official_unavailable` — `params.cause` is `refused`
for a site refusal and `other` for any other failure, with `reason` and the landing `url`. An official
list of that edition already on this computer is kept untouched instead (`ccf_official_kept`): its
data file and report are not rewritten, its result reports count 0 with the stored date, and CORE
ranks are still refreshed.

Edition: the landing page's newest "第N版 … 目录" link names the edition; the year comes from the
link text or the PDF's title page (`ccf.official_edition`: `7th-2026` for the pinned file, `8th-2027`,
`8th` without a year). A list whose edition cannot be derived is refused (`unknown_edition`) rather
than stored under the 7th edition's label; an edition other than `CCF_EDITION` adds
`venues.import.ccf_new_edition` and its own report (`ccf-<edition>.report.json`).

From a file (`ccf.import_ccf_file`, `POST /venues/imports/ccf`): a PDF the user saved from the CCF
site, uploaded as base64 — no path and no file name are accepted. Limits: `MAX_PDF_BYTES` (10 MiB)
and `MAX_PDF_PAGES` (200; the official file has 72). A file that is not usable as the list is 422
`venues.ccf_file_rejected` with `details.reason` — `too_large`, `not_pdf`, `encrypted`, `unreadable`,
`unknown_edition`, `not_ccf_list` (a changed layout or too many pages) — and nothing is written; the
error never carries pypdf's text, the file name or any file content. The pinned file is accepted as
the official 7th edition (source `CCF7_PDF_URL`); any other file gets the source
`pdf:sha256-<first 12 hex of its SHA-256>`, and every official record carries the note
`extra.user_file = true` and `extra.pdf_sha256` (`report.user_file`). The edition comes from the
title-page year (`official_edition(None, year, pinned_file=…)`): 2026 → `7th-2026` (a changed file
adds `ccf_pdf_changed`); another year → its own list with `ccf_file_edition` and no enrichment, since
the open data describes the 7th edition. An official list replaces everything stored for that CCF
edition (`importers._write_records(..., replace_all={("ccf", edition)})` under one `imports_lock`):
open entries already on this computer that were not fetched again are reconciled into it first, so
their ISSNs and short names survive, and unmatched ones stay, marked `unconfirmed`. Network rule:
www.ccf.org.cn is never contacted; with the network off (demo mode or `external_search = off`,
`client=None`) the list is stored without new ISSNs (`ccf_enrichment_skipped`), and a failing
enrichment stores it anyway with `ccf_enrichment_unavailable`.

Hosts: every request of a download, redirects included, goes through `venues.fetch.fetch`, which
follows redirects itself and refuses a host outside the download's list before anything is sent (502
`venues.host_refused`). The lists are `CCF_HOSTS` and `DOAJ_HOSTS`; `GET /venues/imports` returns them
as `downloads` so the CLI and Settings name them before a download starts. PDF / CSV parsing and the
writes run in a worker thread (`asyncio.to_thread`), so a download never blocks the server.

Privacy: the routes refuse downloads in demo mode and when the project's
`literature.external_search` is `off` (409 `venues.offline`); `venue facts` then reads the literature
cache only. The CCF file route (`POST /venues/imports/ccf`) is allowed in both cases: offline it
stores the list without new ISSNs (`ccf_enrichment_skipped`). Requests carry the literature
User-Agent; the polite-pool `mailto` is added only for
api.openalex.org and api.crossref.org (`fetch.headers_for`), never for the CCF site, ccfddl.com, doaj.org
or a redirect target. Nothing about the project is sent. Tests inject an `httpx.MockTransport` through
`state.extras["venues.http_transport"]`; no test touches the network.

## 5. Verdicts and the judgment record

`VenueVerdict` (`shared_types.py`) adds, beside level / gaps / confidence:

* `stale_fields`, `low_confidence_only` — the data-quality flags above;
* `notes` — non-blocking format and policy findings (`VerdictNote{code, severity, message, params}`;
  clients word them with `venues.feasibility.<code>`);
* `record: JudgmentRecord | None` — how the verdict was reached (§5.4 item 3): the scope check (fit
  0–5, verdict, similarity), each simulated reviewer (model, stance, level, rationale, strengths,
  weaknesses, missing, criteria, error), the deterministic caps (`threshold_major`,
  `threshold_minor`, `feasibility_blocking`, `partial_scope`), the weighted composite (0–100, a score,
  never a probability), prompt versions, the ranks the reviewers saw (profile or imported) and the
  evaluation basis. Texts are clipped (1500 / 400 characters, 10 items) after scrubbing. Verdicts
  stored before the record existed load with `record = null`.

Rendering: `venue-fit.md` and the CLI use `orange_core.venues.record_text` (`flag_lines`,
`record_lines`); the web renders the same fields in the venue-fit matrix (`PointDetailPage.tsx`).
Marks: `⚠` data may be outdated, `≈` low-confidence estimate, `✗` a built-in profile that did not
verify.

With experiment evidence (`docs/dev/EVIDENCE.md`) the assessment receives the evidence type and seed count. A bar with `requires_experiment` or `E_min` adds the minor gap `rigor_incomplete` when the user's rigor checklist has not fully passed. A `borderline` verdict that stops for want of an experiment shows the hint `venues.gap.evidence_hint` (web, CLI, `venue-fit.md`). Recording evidence starts an `assess` job with `trigger: "evidence"` against the point's default targets (`[venues] assess_on_select` turns it off); a job that loaded older evidence records nothing (`skipped:evidence_changed`).

## 6. Auto-generated fields (§5.4 item 1, §5.21)

Three profile fields come from OpenAlex (CC0) rather than from a person (`orange_core.venues.openalex_data`;
endpoints and recorded responses: `docs/dev/api-notes/openalex-venues.md`):

* `openalex_id` — the OpenAlex source (`S…`), looked up by ISSN / e-ISSN, never by name.
* `scope.topic_distribution` — `{source, from_year, to_year, works, topics[{id, name, share, count}],
  retrieved_at}`: the venue's works of the last three complete years grouped by primary topic (one
  `group_by` request), shares over all works of the window (works without a topic count in the total but are
  not listed), at most 15 topics kept (the schema allows 25). The scope check shows the top 10 with their
  shares, then the hand-written topics (`assess.scope_topics_text`).
* `exemplars` — five DOIs: the most cited work of each top topic first, then the most cited overall (a
  50-work pool sorted by citations, retracted works and paratext excluded).

They are never fetched while a point is assessed and never written to the built-in folder by Orange: the
builder (§7) drafts them, a person reviews them, and the monthly workflow
`.github/workflows/venue-refresh.yml` only uploads drafts as an artifact. Each field carries
`field_provenance` (source URL = the OpenAlex request, retrieved / expires dates, `verified_by` = "pending
human review" until a reviewer replaces it). Built-in state: `venue/jcp` carries the three fields since
2026-12-04 (`orange-venue-builder refresh --auto-only --no-llm`, ISSN 0021-9991 → `S148709879`; profile
2026.12.0, pending human review in its pull request). `venue/neurips` and `venue/iclr` have no ISSN, and
the builder never picks a source by name for a refresh: a maintainer sets their `openalex_id` after
checking it (an exact-name `draft --name` finds `S4363606243` "neural information processing systems",
ISSN 1049-5258, and `S4306419637` "International Conference on Learning Representations", whose works
are largely arXiv records), then runs the refresh. Tier profiles have no single source and no exemplars.

## 7. `orange-venue-builder` (§5.21 "venue-builder 半自动工具")

A console script of orange-runtime (`orange_runtime.venue_builder`; the logic is
`orange_core.venues.builder`):

```sh
orange-venue-builder draft --id venue/jcp --issn 0021-9991 --type journal --discipline science \
    --guide URL --ai-policy URL --like tier/sci-q1-comp-physics-chem --out venue-drafts
orange-venue-builder refresh content/kb-venues/venues/jcp.yaml --auto-only --no-llm
orange-venue-builder refresh --all --auto-only --no-llm --out venue-drafts   # what the workflow runs
```

* `draft` resolves the source (`--openalex-id`, else `--issn`, else an exact `--name` match; several
  matches → exit 2 with the candidates, never a guess), fills name / ISSNs / publisher / APC and the
  auto fields from OpenAlex, and reads the `--guide`, `--ai-policy` and `--scope` pages. Pages are fetched
  with redirects checked against the page's own host (plus `--allow-host`), size-capped (5 MB) and
  reduced to their visible text (scripts, styles, navigation, footers and hidden elements dropped; PDFs
  through the PDF text extractor). The `venue_assessor` model (or `--model`) extracts each field with a
  verbatim quote (prompt `venue_assessor.extract_profile`; the page is fenced data). A number whose quote
  is not on the page is dropped; a text whose quote is not found is kept and flagged. `--like` copies the
  Orange-authored estimates (evidence bar, review criteria) of a tier profile and says so in `disclaimer`;
  confidence stays `low`.
* `refresh` re-reads a profile's auto fields (`--auto-only`) or also its pages (`--pages`), diffs the
  result and bumps `profile_version` (`YYYY.MM.N`) only when something changed.
* Output: `<out>/<slug>.yaml` and `<out>/<slug>.review.md` (a checklist per field: value, source, dates,
  how it was obtained, quote check; dropped values, unknown article types, failed pages, empty fields,
  next steps). Writing into the built-in folder is refused (exit 2); git is never run. `--no-llm` reads
  OpenAlex only; LLM use is printed at the end. Exit codes: 0 done, 1 some profile failed, 2 usage error.
* Language: the help texts (`venues.builder.help.*`), messages and the review checklist follow `--locale`
  (en, zh-CN), else the UI language of `~/.orange/config.toml`; argparse's own words ("usage", "options")
  stay English.

## 8. Fine assessment and scope similarity (D11a option C, §5.4 item 2.1)

**Fine assessment.** Verification assesses a verified point against the configured targets with the
`venue_assessor` models. Since this change it also assesses the venue the user named with the point
(first, also when it is one of the configured targets; runs recorded before keep their steps) and records
that verdict, but a user's venue that is not a configured target does **not** decide whether the point is
kept: the save rule (§5.4 item 4), the quick / standard early stop and the
`venue_assessment_failed` outcome use the configured targets only, and a project without targets keeps
good points as before. The fine assessment is the `assess` job (`explore.pipelines.assess_pipeline`,
helpers in `explore.assess_job`): the judge panel joins the `venue_assessor` models as simulated
reviewers, one verdict per point and target, verdicts only. It starts on demand (`orange point assess`,
`POST …/points:assess`, the web's "Assess venues"; any venue or tier profile) or after a point is
selected (`AutoAssessor`, `[venues] assess_on_select`, default on) when the primary venue has a profile
of its own (`venue/…` — a tier primary target gets no automatic fine pass, reason `tier_target`: tiers
are the coarse screen of D11a option C), the point can be assessed (current-rubric scores; else the skip
reason, e.g. `legacy_scores`) and no panel verdict (≥ 3 judges) of the profile's current version exists.
A resumed `assess` job does not assess a target again that an earlier attempt recorded
(EXPLORE-PIPELINE §3).

**Scope similarity.** `venues.similarity.venue_scope_similarity` embeds the point (title, problem,
hypothesis, method, claimed increment) and up to 50 works the venue published in the last three years
(OpenAlex, abstracts required; else the profile's exemplars). The value is calibrated: the mean cosine of
the point to its 5 nearest works, divided by the median of the same measure among the works themselves,
clamped to 0–1 (1 = as close as the venue's papers are to each other). It needs the embedder role
(`ExploreServices.embedder()`; none configured, demo mode or OpenAlex disabled → no request and no
value), at least 5 works, and never fails an assessment (any error → no value, logged). Vectors are
cached in memory per embedder model (LRU, 4096 texts). The judgment record stores the value with
`similarity_works`, `similarity_model` and `similarity_window` (`YYYY-MM-DD..YYYY-MM-DD` or `exemplars`);
`record_text.similarity_line` words it. Embedding calls are not charged to the budget ledger (they are
small and the embedder role has no per-call price); the OpenAlex requests of the similarity are counted
like every other lookup (one `budget.literature_used` per assessment step, stage `venue_assess`,
COST-BASELINE.md).
