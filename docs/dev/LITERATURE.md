# Literature layer: sources, helpers, privacy, rate limits and reference verification

Plan §5.8 (the open sources; Semantic Scholar only as a non-commercial option), §5.9 (the non-model API
page: configured or not, today's usage and limit, rate-limit status, a test button), §5.11 (the citation
gate), §7 (literature APIs that limit or charge: cache, rate-limit status in the interface) and D1′ (the
OpenScience connectors; the four-layer citation verification arXiv / Crossref / DataCite / LLM; the
OpenDraft DOI rule). This page describes the design; the module docstrings of
`packages/orange-core/src/orange_core/literature/` are the source of truth for the details, and
`docs/dev/api-notes/literature-and-data-sources.md` records what the services answered when probed.

## 1. Services and their roles

`orange_core.literature.http` names every service `LiteratureHttp` talks to (`ALL_SERVICES`):

| Service | Role | Module | What Orange uses it for |
|---|---|---|---|
| `openalex` | search source | `sources/openalex.py` | keyword / title / semantic search, identifier lookups, the citation graph, retraction flags, venue facts |
| `crossref` | search source, DOI registry | `sources/crossref.py` | bibliographic title lookups, DOI records, retractions (Retraction Watch data) |
| `arxiv` | search source | `sources/arxiv.py` | preprints by id and title |
| `dblp` | search source | `sources/dblp.py` | SPARQL title and key lookups (keyword search only with `dblp_keyword_search`) |
| `openreview` | search source | `sources/openreview.py` | anonymous `/notes/search` (keywords, titles); no id lookups (§6) |
| `europepmc` | search source | `sources/europepmc.py` | Europe PMC (covers PubMed and life-science preprints): title + abstract search, PMID lookups, PubMed's "Retracted Publication" flag |
| `semantic_scholar` | search source, **opt-in** | `sources/semantic_scholar.py` | Graph API keyword / title search, DOI / arXiv / PMID lookups |
| `doi` | helper | `service.py` | `https://doi.org/ra/<doi>`: which registration agency holds a DOI, or that it does not exist |
| `datacite` | helper | `sources/datacite.py` | the record of a DOI that doi.org names DataCite for (§7) |
| `opencitations` | helper | `sources/opencitations.py` | CC0 citation graph (Index API v2) and metadata (Meta API) when OpenAlex's graph is not available (§9) |
| `unpaywall` | helper | `sources/unpaywall.py` | an open-access copy of a DOI in `get(…, open_access=True)` (the `get_work` tool) or `get(…, enrich=True)`; only with a contact e-mail |

*Search sources* are what `[literature] sources` lists (`SEARCH_SOURCES`): keyword search, the title
lookups of the citation gate and identifier lookups. *Helpers* (`HELPER_SERVICES`) only answer questions
about public identifiers; they are not listed in `sources`. `CORE_SOURCES` (OpenAlex, Crossref, arXiv,
dblp) is what the demo corpus, `FakeLiteratureService` / `CorpusSource` and the recorded evals use, so
those stay byte-for-byte stable.

### Defaults, opt-in and switching services off

* A **new project** gets `DEFAULT_SOURCES` = `openalex, crossref, arxiv, dblp, openreview, europepmc`
  (`config.py` `LiteratureSection`). A project created earlier keeps the list written in its
  `orange.toml`: there is no migration; the user adds the new names (`orange config set
  literature.sources '[…]'` or Settings → Literature sources).
* **Semantic Scholar is opt-in twice**, because its API licence allows non-commercial use only: an
  enabled `[apis.<id>] kind = "semantic_scholar"` entry on this machine (`orange api enable
  semantic_scholar`, Settings → APIs; a new entry of that kind starts disabled) **and** the name in the
  project's `sources`. `LiteratureSettings.resolve` drops it otherwise; the connector is not even built.
  `orange api enable semantic_scholar` (a `POST /apis` that only switches `enabled` for a known kind)
  switches the existing entries of that kind when no entry is called `semantic_scholar` — e.g. the
  `[apis.s2]` that `orange api add s2 --kind semantic_scholar --key-stdin` created — instead of adding a
  second, keyless entry.
* An `[apis.<id>]` entry with `enabled = false` switches any service off app-wide (search source or
  helper), unless another entry of the same kind is enabled (an enabled entry wins). The key of a kind
  comes from an enabled entry first, else from a switched-off entry of that kind. Unpaywall is used only
  when a contact e-mail is configured (it refuses requests without one): the project's `[literature]
  mailto`, else that of an enabled Crossref / OpenAlex / Unpaywall entry. `GET /apis` reports the address
  a polite-pool service is sent with as `mailto_effective` (the app-level part of that rule), computes
  `ready` and runs the test request with it.
* `LiteratureSettings.helpers` lists the enabled helpers; `LiteratureService.helper(name)` returns one only
  when it is enabled.

## 2. Privacy: what each service receives

`[literature] external_search` applies to every service: `keywords_only` (default) reduces free text with
`keywords_only()` / `extract_keywords()` before anything is sent and refuses semantic search; `full`
sends text as typed; `off` answers from the HTTP cache only (`offline_scope`, `OfflineCacheMiss`
otherwise, nothing is sent).

**Retrieval language (plan §5.13).** The language of the queries is derived, not configured
(`orange_core.literature.language`): `"en"` whenever an international source is enabled (every built-in
source is — they index mostly English titles and abstracts), `"zh-CN"` added only for a Chinese-searched
source in a Chinese workspace. `build_queries(language="en")` therefore leaves CJK terms out of every
query (card fields and explicit keywords), keeping English technical terms inside Chinese text; if
nothing remains it falls back to all terms (logged) so a search never runs with nothing. The privacy
guarantee is unchanged: every sent term is still a substring of the input. The explore pipelines pass
the recorded retrieval language to `build_queries` / `verify_queries` and to the query-writing calls
(`docs/dev/EXPLORE-PIPELINE.md` §3).

| Service | Receives |
|---|---|
| OpenAlex, Crossref, arXiv, dblp | as before: keywords (or the full text in `full`), identifiers |
| Europe PMC | `TITLE_ABS:(k1 AND k2 …)` (`OR` for any-term searches), `PUB_YEAR:[y TO 3000]`, title lookups `TITLE:(k1 AND …)` outside `full`; PMIDs |
| OpenReview | the keywords as `term`; title lookups: the title's keywords outside `full` |
| Semantic Scholar | the keywords as `query`, a `year=` filter; DOIs, arXiv ids, PMIDs; the optional key in `x-api-key` |
| doi.org | a DOI |
| DataCite | a DOI |
| OpenCitations | DOIs; the optional access token in the `authorization` header |
| Unpaywall | a DOI and the user's e-mail (`email`, a `SECRET_PARAMS` member: never in cache keys, logs or errors) |

**Contact e-mail (D7).** The `mailto:` part of the User-Agent goes only to the services whose polite pools
use it (`MAILTO_SERVICES`: Crossref, OpenAlex; Unpaywall gets it as its required parameter). arXiv, dblp,
Europe PMC, OpenReview, OpenCitations, DataCite, Semantic Scholar and doi.org get the User-Agent without it
(`LiteratureHttp.user_agent_for`). Keys always travel in headers, never in URLs (URLs reach httpx's log,
the cache and error details); the API test of OpenAlex sends its key as `Authorization: Bearer`.

## 3. Rate limits, cache and back-off

Every request goes through `LiteratureHttp.request(service, …)`: the process-wide limiter of its bucket
(spacing, no bursts), the file cache with a per-service TTL, retries, offline mode, call counting and the
usage record of §4.

| Bucket | Interval | Why |
|---|---|---|
| `openalex` / `openalex_search` / `openalex_semantic` | 0.2 s / 1 s / 1 s | singletons and lists; keyword and semantic search |
| `crossref_polite` / `crossref_public` | ⅓ s / 1 s | with / without a contact e-mail |
| `arxiv` | 3 s | arXiv's terms of use |
| `dblp`, `doi`, `opencitations`, `unpaywall` | 1 s | no published per-second limit (Unpaywall: 100,000 a day) |
| `openreview` | 3 s | `ratelimit-policy: 20;w=60` on `/notes/search` |
| `europepmc`, `datacite` | 0.5 s | no published per-second limit / 3,000 requests per 5 minutes per IP (documented) |
| `semantic_scholar` / `semantic_scholar_public` | 1 s / 3 s | with a key / the keyless pool shared by every user (answers 429 often) |
| `fulltext` | 1 s | open-access PDF downloads from publishers' hosts (`orange ref fetch`; arXiv downloads use `arxiv`; `docs/dev/REFERENCES.md` §4.2) |

Cached successful answers stay fresh for 7 days (OpenAlex, arXiv, OpenReview, Europe PMC, OpenCitations,
Semantic Scholar, Unpaywall) or 30 days (Crossref, dblp, doi.org, DataCite); a 404 for one day
(`DEFAULT_TTL`, `NEGATIVE_TTL`). So is doi.org's "DOI does not exist", which comes as HTTP 200
(`request(…, negative=…)`): a freshly minted DOI is not reported as unregistered for a month.

**Back-off.** A 429 / 5xx answer or a network error pushes its bucket's next slot by the `Retry-After`
(header, or OpenAlex's `retryAfter` body field) or by the exponential back-off delay
(`RateLimiter.defer`), so every concurrent request of that bucket waits too. While a back-off longer than
`max_retry_after` (60 s) is in force, requests of the bucket are refused locally, without being sent:
`SourceRateLimited` with `details.retry_after` (seconds left) and `details.local = true`. The limiter
remembers the back-off (`backoff_remaining`), and `RateLimiterRegistry.peek` / `backoff_remaining` expose
it without creating limiters. Only a back-off the service asked for — a `Retry-After`, or Orange's delay
after a 429 — is written to the usage record of §4; Orange's own back-off after a network error or a 5xx
without `Retry-After` is held by the limiter only.
Full-text downloads (`orange_core.references.download`) share these limiters but not `LiteratureHttp`:
they wait for a back-off of their bucket up to 60 s and fail at once when it is longer, and are not
counted in the usage record.

## 4. Today's usage and the rate-limit status (plan §5.9, §7)

`orange_core.literature.usage.LiteratureUsageStore` keeps, per UTC day and service, in
`~/.orange/cache/literature_usage.json` (file-locked, 31 days): the requests sent over the network (every
attempt, retries included; cache hits are not written), 429 answers, failures, the latest status and
outcome, the latest error, the longest back-off the service asked for that day, and the limits the service reports in its
headers (`x-ratelimit-remaining|limit|reset`, `ratelimit-remaining|limit|reset`, `ratelimit-policy:
20;w=60`, Crossref's `x-rate-limit-limit` + `x-rate-limit-interval`). OpenAlex's `x-ratelimit-*` headers
count credits, so OpenAlex keeps its own `OpenAlexUsageStore` for credits. Writing never raises. Tests use
a store under `tmp_path` (`make_test_http`), the evals one in their scratch directory.

`orange_core.literature.status.api_status(service, …)` turns that record, the limiters of this process and
(for OpenAlex) today's credits into an `ApiRateStatus`. States, first match wins:

| State | Meaning |
|---|---|
| `off` | switched off, or Semantic Scholar not opted in (decided by the caller) |
| `exhausted` | OpenAlex has no credits left today (or answered with its daily budget) |
| `unavailable` (backing off) | Orange backs off on its own after a recent server or network failure (`until`, `retry_after_s` set; the service asked for nothing) |
| `backing_off` | a back-off the service asked for (`Retry-After`, a 429) is in force: `until`, `retry_after_s` |
| `auth_failed` | the latest outcome today was a 401 |
| `blocked` | the latest outcome today was a 403 or a bot wall |
| `unavailable` | the latest outcome, less than 15 minutes ago, was a server or network failure |
| `rate_limited` | a 429 less than 15 minutes ago |
| `ok` | used today, latest outcome fine |
| `idle` | no request today |

Besides the state: `requests_today`, `rate_limited_today`, `errors_today`, `interval_s` (Orange's own
pacing of the main bucket: Crossref's polite pool with an e-mail, Semantic Scholar's keyed bucket with a
key), `last_request_at`, `last_limited_at`, `last_error`, the service-reported `remaining` / `limit` /
`window_s` / `reset_at` (`remaining` and `reset_at` are dropped once `reset_at` has passed: that window
is over), and for OpenAlex `credits_used` / `credits_remaining` / `credits_limit`.

`GET /apis` (`orange_server/routes/apis.py`) lists every known service (`KNOWN_APIS`: role, base URL,
key and e-mail requirements, `opt_in`, `terms`) with `enabled`, `ready`, `usage_today` (requests — the
earlier page showed OpenAlex requests against the daily *credit* limit), `daily_limit` (a published daily
**request** limit, only Unpaywall), `credits` (OpenAlex: `{used, remaining, limit}`) and `rate_limit` (the
status). `POST /apis/{id}/test` makes one light request per service and records its outcome as a request
of the day. `orange api list` shows requests, credits and the localized state; `orange api enable|disable
<id>` writes `[apis.<id>] enabled` (for a known kind without an entry of that id: the entries of that
kind, §1). Settings → APIs groups the rows (search sources, identifier helpers,
other APIs), shows the badge, today's requests, credits, pacing and the reported window, an on/off switch
and the test button, and refreshes every 30 s.

## 5. Identifiers

`pmid:<digits>` (PubMed, no leading zero, at most nine digits) and `openreview:<forum id>` join `doi:`,
`arxiv:`, `openalex:` and `dblp:`; precedence DOI > arXiv > OpenAlex > dblp > PMID > OpenReview, so no
existing key changes. `parse_identifier` accepts `pmid:` / `PMID: …`, PubMed and Europe PMC URLs and
OpenReview forum / pdf URLs; a bare number is never taken for a PMID. Different PMIDs conflict like
DOIs; different OpenReview forums conflict only when neither record is a preprint record. Library entries
carry the CSL `PMID` variable (read back too); a DataCite *Software* record is `WorkType.SOFTWARE` (CSL
`software`, BibTeX `@misc`). Research points accept verified `pmid:` and `openreview:` works as closest
work and refutation (`points/service.py`), and the explore pipeline's anti-hallucination scrubbing of
free text (`explore/pipelines.py`, `papers/pack.py`: `_KEY_RE`) recognises both key forms.

**An identifier no enabled source can look up** (a PMID in a project whose sources list neither Europe PMC
nor an opted-in Semantic Scholar — every project created before Europe PMC existed —, a dblp key without
dblp, an arXiv id without arXiv and OpenAlex, a DOI without OpenAlex, Crossref and a DataCite record) is
never reported as `not_found`: nothing was asked. `verify_reference` gives `identifier_uncheckable` with
`reason = disabled` and `source` = the service to add (`europepmc` for a PMID, `crossref` for a DOI …),
unless the work found by another claimed identifier or by the title carries that identifier (then the
claim is confirmed; a work that carries another identifier of the same scheme gives
`identifier_conflict`). `get()` raises `LookupUnsupported` with `details.reason = "disabled"` and
`details.source`; the `get_work` tool tells the agent which source the user must add, and a closest
work whose `openalex:` key cannot be looked up (OpenAlex not among the sources) is refused as
`identifier_uncheckable`.

## 6. OpenReview: anonymous access only

Anonymous clients may use `/notes/search` (20 requests a minute); every id lookup (`/notes?id=`, v1 and
v2) answers 403 `ChallengeRequiredError` (a bot check), and a search for the id finds nothing. So
`OpenReviewSource.get` returns `None` without sending anything, `LiteratureService.get("openreview:…")`
raises `LookupUnsupported`, and `verify_reference(openreview=…)` checks the id through a title lookup on
OpenReview: the note with that forum id must be among the hits (issue `identifier_uncheckable` with
`reason = needs_title` when no title was claimed, `disabled` when OpenReview is not among the project's
sources; `details.source = "openreview"`). `get()` raises `LookupUnsupported` with `details.reason =
"no_anonymous_lookup"`. `search_literature` adds an `openreview_note` when OpenReview-only works are among
the results, and a closest work with an `openreview:` key is recorded with its title
(`ClosestWorkInput.title` → `verify_reference(openreview=…, title=…)`); without a title the tool asks for
it or for the published or arXiv version. The OpenReview **account** (bulk review downloads) belongs to
the M2 calibration work and is not part of this layer.

## 7. DataCite verification layer

A DOI that neither OpenAlex nor Crossref knows is sent to doi.org's registration-agency lookup. When the
agency is DataCite (Zenodo, figshare, Dryad, software and data DOIs), DataCite's REST record
(`/dois/<doi>`: titles, creators with ORCIDs, `publicationYear`, publisher, `types.resourceTypeGeneral`,
the abstract) is used: `verify_reference` checks the claim against it (method `datacite`), `get` returns
it. DataCite holds no retraction data: the retraction check gives the existing non-blocking "unknown"
warning. Another agency (CNKI, JaLC, mEDRA …), or a DataCite DOI whose record DataCite does not return,
stays `unverifiable_registry` (blocking, confirm by hand). `_doi_registry` tells "agency X", "no such DOI"
and "lookup failed" apart (`DoiRegistration`).

## 8. DOI cross-check: registry confirmation instead of OpenDraft's 2-of-3 rule

The plan's porting table (D1′, OpenDraft row, M1b) mentions OpenDraft's rule "a DOI passes only if at
least two of Crossref, OpenAlex and Semantic Scholar find it". **Decision: not adopted literally;
replaced by registry confirmation** (`[literature] doi_cross_check`, on by default). Reference rebuild
from the design idea only; no OpenDraft code was read or copied.

Rationale:

* The registration agency is the ground truth for a DOI's existence. Crossref alone already *is* the
  registry of a Crossref DOI; requiring an aggregator to have indexed it too would block new papers.
* The real hole is an aggregator record (OpenAlex, Europe PMC, Semantic Scholar, dblp) carrying a DOI
  that no agency registered, or that the registry holds for another work. OpenAlex and Semantic Scholar
  derive DOIs from the same upstream sources, so two aggregators agreeing is not independent evidence.
* Semantic Scholar is opt-in and non-commercial; the rule must not depend on it (it does not).

Rule, in `verify_reference` after the work is determined and before the retraction check: when the work
has a non-arXiv DOI and no registry record backs it (`crossref` / `datacite` not in `sources_seen`), ask
Crossref's record (the same request the retraction check makes right after: a Crossref DOI costs no
extra request), else doi.org's agency lookup and, for DataCite, DataCite's record.

| Outcome | DOI claimed by the reference (`doi=`) | DOI from a record found otherwise (title, arXiv id, dblp key, PMID) |
|---|---|---|
| registered (Crossref / DataCite record, or another agency named by doi.org) | nothing | nothing |
| doi.org: the DOI does not exist | blocking `doi_unconfirmed`, `reason = not_registered` | DOI dropped from the work (key recomputed), warning `reason = dropped` |
| the registry's record is another work | blocking, `reason = other_work` | dropped, warning |
| the registries could not be asked (network, offline cache miss) | blocking, `reason = error` + `code` (verify again later) | DOI kept, no issue |

"Another work" is deliberately conservative — a false block of a real citation is worse than a missed
wrong DOI: the titles must clearly differ (similarity below 0.6, neither title contained in the other, a
different main title before `:` / a dash, so `BERT` vs `BERT: Pre-training of …` agrees) **and** both
records must list authors that clearly differ. A registry record whose title and authors agree is merged
into the verified work; a record that only partly agrees confirms the DOI without being merged.
`doi_cross_check = false` restores the earlier behaviour exactly. `FakeLiteratureService` treats every
corpus DOI as registered unless the test lists it in `unregistered`.

The claim–citation half of OpenDraft's idea (does the cited work support the sentence?) is covered by the
review stage's `citation_reviewer` (`docs/dev/WRITING.md` part 3), which reads the abstracts.

## 9. OpenCitations: the citation graph when OpenAlex's is not available

`LiteratureService.citation_neighbours` builds two lists from the first hits of a search: works cited by
several seeds (`co_referenced`) and works citing two seeds (`co_citing`). OpenAlex answers when it is
enabled. When it is not, or when its first lookups stop at `CreditsExhausted` before anything was listed,
the same two lists come from OpenCitations (DOIs only): Index API v2 `references` / `citations` of each
seed's DOI, Meta API records of the chosen DOIs (25 per request, `doi:A__doi:B`), every request traced
with source `opencitations`. Co-citing works keep OpenCitations' order (it has no citation counts). With
OpenAlex available the requests are exactly as before.

## 10. Deferred

* **OpenReview account** — for the M2 calibration downloads, not for literature lookups.
* **OpenAlex CC0 local snapshot** — a §7 risk mitigation (and part of the confidential mode, M2), not in
  the M0 / M1 lists. The cache, the back-off and the rate-limit status are the M1 mitigations.
* **Semantic Scholar for the DOI rule** — not needed (§8).
