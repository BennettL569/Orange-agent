# Venue data (plan §5.4, §5.8, §5.21, D9)

How Orange knows what a venue or tier class asks for, which ranks a venue has, and how a venue
verdict is recorded. User-facing description: `docs/user-guide/en.md` §5.1.

## 1. Profiles

`content/kb-venues/{tiers,venues}/*.yaml` are the built-in profiles (L0 knowledge, read-only). The
format is `orange_core.venues.schema.VenueProfile`; its JSON Schema is exported to
`schemas/venues/profile.schema.json` (`uv run python scripts/export_schemas.py`; the test suite runs it
with `--check`). Every file carries `schema_version` (`VENUE_PROFILE_SCHEMA_VERSION`, currently 1): a file
written for a newer format is refused with a clear message instead of being half-read.

Layers (`orange_core.venues.loader.VenueRegistry`): built-in < user (`~/.orange/venues/`) < project
(`<workspace>/.orange/venues/`). A later layer replaces a profile with the same id; the entry records
which layer won.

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

## 2. Evaluation systems and the evaluation basis

`orange_core.venues.systems` is the registry of rating systems: `ccf`, `core`, `jcr`, `cas2025`,
`xinrui2026`, `sjr`, `scopus`, `sci`, `ei`, `pku_core`, `cscd`, `cssci`, `doaj`, `openalex`, with
their tiers (ranked or membership), data origin and licence. Aliases resolve on input
(`cas` → `cas2025`, `scimago` → `sjr`, `南大核心` → `cssci`). Tiers are compared only within one
system.

`[venues] systems` in `orange.toml` is the project's **evaluation basis**: the systems the user's
institution uses. `PATCH …/config` canonicalises the ids and refuses one that is neither registered
nor found in an imported list (422 `venues.unknown_system`). Basis systems are listed first
everywhere, are shown to the simulated reviewers, and flag imported ranks `in_basis`.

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

CSV import (`importers.py`): header synonyms in English and Chinese and the JCR export layout; UTF-8
with a GBK fallback (a warning); ISSN check digits; per-row warnings (`venues.import.*`, localized
by `ImportWarning.text`). A file without an edition column needs `edition` (422
`venues.import_failed`, `details.hint = "edition"`). JCR editions get `jcr_year_warning` (data year
vs release year). An import in a workspace records `venue.imported` (append-only, idempotency key per
file and time); removing a list records nothing (the lists are not per project).

## 4. Open data downloads

Only on an explicit user action, never at start-up or in a background job:

| Source | Command / route | Hosts | Licence, attribution |
|---|---|---|---|
| Official CCF list (PDF, 7th edition) | `orange venue download ccf`, `orange init --download-ccf`, Settings button, `POST /venues/downloads/ccf` | www.ccf.org.cn | not redistributed (`venues.attribution.ccf_official`) |
| CCF journals with ISSNs | same download | api.openalex.org | CC0 (`venues.attribution.openalex`) |
| CCF conferences, dblp keys, CORE ranks | same download | ccfddl.com | MIT (`venues.attribution.ccfddl`) |
| DOAJ journal list | `orange venue download doaj`, Settings button, `POST /venues/downloads/doaj` | doaj.org (`DOAJ_CSV_URL`, ~25 MB, size-capped stream) | CC BY-SA 4.0 (`venues.attribution.doaj`) |
| Venue facts | `orange venue facts QUERY`, `GET /venues/facts` | api.openalex.org (name / ISSN only) | CC0 |

Pinned values (`ccf.py`): the landing page `CCF_LANDING_URL`, the fallback `CCF7_PDF_URL` and
`CCF7_PDF_SHA256 = 271b630b…c45c1d3` (346,777 bytes; parsed counts: journals A/B/C 37/103/140,
conferences A/B/C 56/129/190). A different PDF is a warning (`ccf_pdf_changed`), not an error. The
official PDF wins over the open sources (`ccf.reconcile`): tier conflicts are reported, open-only
entries are kept and marked `unconfirmed`. If the official step fails, the open sources are written
with `ccf_official_unavailable`.

Privacy: the routes refuse downloads in demo mode and when the project's
`literature.external_search` is `off` (409 `venues.offline`); `venue facts` then reads the literature
cache only. Requests carry the literature User-Agent and the polite-pool `mailto`, nothing about the
project. Tests inject an `httpx.MockTransport` through `state.extras["venues.http_transport"]`; no
test touches the network.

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
