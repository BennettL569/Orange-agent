# OpenAlex for venue data (verified 2026-12-04)

Requests behind the auto-generated venue fields (`orange_core.venues.openalex_data`), the scope similarity
(`orange_core.venues.similarity`) and `orange-venue-builder` (`docs/dev/VENUES.md` §6–8). All go through
`LiteratureService` (shared HTTP cache, rate limits, polite-pool `mailto`, credit accounting); OpenAlex data is
CC0. Checked live on 2026-12-04 against the Journal of Computational Physics (ISSN 0021-9991); trimmed
responses are the fixtures `packages/orange-core/tests/fixtures/literature/openalex.*.jcp.json`.

| Purpose | Request | Notes |
|---|---|---|
| Source by ISSN | `GET /sources/issn:0021-9991` | → `id: https://openalex.org/S148709879`; also `/sources/S148709879`. `issn_l`, `issn[]`, `host_organization_name`, `apc_usd` |
| Source by name (builder `--name` only) | `GET /sources?search=<name>` | several exact-name matches are possible: the builder lists them and stops |
| Topic distribution | `GET /works?filter=primary_location.source.id:S148709879,publication_year:2023-2025&group_by=primary_topic.id` | `meta.count` = all works of the window (2179); `group_by[]` = `{key: https://openalex.org/T…, key_display_name, count}`, 138 groups summing to 2106: works without a primary topic are counted in `meta.count` but not listed (the `unknown` key may appear and is dropped). Shares use `meta.count` as the denominator |
| Exemplar pool | `GET /works?filter=primary_location.source.id:S…,publication_year:2023-2025,has_doi:true,is_retracted:false,is_paratext:false&sort=cited_by_count:desc&per_page=50` | `doi` comes as `https://doi.org/…` (lower-cased and stripped by Orange); `primary_topic.id` |
| Recent accepted papers (similarity) | `GET /works?filter=primary_location.source.id:S…,from_publication_date:<today − 3 years>,has_abstract:true,is_paratext:false&sort=cited_by_count:desc&per_page=50` | 676 works for JCP on 2026-12-04; abstracts as `abstract_inverted_index` |
| Exemplars by DOI (similarity fallback) | `LiteratureService.works_by_doi` | used only when the profile has no source id |

Each list request costs one credit of the OpenAlex daily allowance (`OpenAlexUsageStore`). A disabled OpenAlex
source (`literature.sources` without `openalex`, or offline mode without a cached response) means no request:
`topic_distribution` / `source_topic_groups` return `None` and the similarity is skipped.

"Three complete years" is the window `(Y − 3, Y − 1)` for the current year `Y`: on 2026-12-04, 2023–2025, so a
partly indexed current year never skews the shares. The similarity's "recent" window is the rolling three
years up to today (2023-12-04..2026-12-04), because it wants the newest accepted papers.
