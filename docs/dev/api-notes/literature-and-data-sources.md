# Literature & data sources: API notes for Orange

Everything here was probed live on **2026-11-27** (UTC 13:20–13:40). The probes ran from one IP with no keys, User-Agent `Orange-research-agent/0.1` and contact `orange-agent@example.org`, at most 1 request per 3 s per host. Anything not confirmed by a live call is marked **UNVERIFIED** (doc-sourced) or labelled as inference.

Probe scripts are in the session scratchpad, `recon/literature/`:
`probe_clients.py` (live), `probe_offline_fixtures.py` (fixture replay plus a pydantic-ai `TestModel` tool), `make_samples.py`, `parse_ccf_category.py`.
Fixtures are in `recon/literature/samples/` (32 files, 192 KB), listed in §11.

---

## 0. Surprises / breaking differences (read first)

| # | Finding | Impact on Orange |
|---|---|---|
| 1 | **OpenAlex is metered in USD "credits".** No key gives **$0.10/day (1000 credits) shared by every user behind the same IP**. A free key gives $1/day. Costs: `search` = 10 credits, list/filter = 1, singleton GET = 0, semantic = 10, PDF content = 100. | A shared NAT/campus IP can drain the keyless budget. Make the key a first-run setup item. Budget by credits, not by request count. |
| 2 | **OpenAlex without a key**: `cursor=` paging past page 1 gives **401**; `/rate-limit` gives 401; `content.openalex.org` PDFs give 401. Keyless *search* can also give **429 "temporarily rate-limited while the search cluster is under elevated load"** with `Retry-After: 39`, even with the daily budget left. | Honour `Retry-After`. Prefer `search.title_and_abstract` (it passed while the full-text `search=` got a 429). |
| 3 | **OpenAlex has CCF built in.** `/source-lists` includes `ccf-a` (37), `ccf-b` (111) and `ccf-c` (145): **CCF 7th edition (2026), journals only**, matched by ISSN. Filter with `primary_location.source.listed_in:ccf-a`. Also `dongbi-a..d`, `oarl` (Tsinghua OA list) and 60+ other national lists. | Free CCF tier for journals. Conferences still need ccf-deadlines or the CCF PDF. |
| 4 | **OpenAlex semantic search exists** (`search.semantic=`, Qwen3-Embedding-0.6B). It returns at most 50 results, allows 1 req/s, accepts only 17 filters (others give 400), and took about 4.5 s. | Use it for idea-novelty search. Rate-limit it to 1/s globally. |
| 5 | **The dblp search API is behind an Anubis bot wall.** `dblp.org/search/*/api` (and the uni-trier and dagstuhl mirrors, and `/rec/*.bib`) return **HTTP 202 HTML "Making sure you're not a bot!"** instead of JSON. **`https://sparql.dblp.org/sparql` works** with no challenge. | Build the dblp connector on SPARQL (or the XML dump), not the search API. We did not try to defeat the challenge. |
| 6 | **OpenReview API v2 needs a challenge or login for `/notes`.** `GET /notes?invitation=…`, `?forum=`, `?id=` give **403 `ChallengeRequiredError`** when anonymous. `GET /notes/search?term=` and `/groups` work anonymously (20 req/min). | Bulk review download for calibration needs a user account (logged-in behaviour UNVERIFIED). |
| 7 | **The official CCF 7th edition list is a PDF only** (72 pages, dated 2026-03-31, erratum 2026-04-09). **The HTML category pages on ccf.org.cn still show the old list** (AI page: IJCAI = A, no ICLR). The PDF has ICLR = A and IJCAI = B. | Parse the PDF, not the HTML pages. |
| 8 | **ccf-deadlines (MIT)** already carries the 2026 ranks (commit "Update CCF Rank (2026)", 2026-03-05, during the public-comment window 03-05..03-12). It agrees with the PDF on ICLR and IJCAI. It also publishes `allconf.json` and an MCP server. | Cheapest conference-rank source. Diff it against the PDF at init. |
| 9 | **Crossref `query.bibliographic` returns junk for famous titles.** "Vaswani Attention is all you need NeurIPS 2017" gave three `posted-content` re-deposits under prefix `10.65215` (2025) as the top hits. The real paper has no Crossref DOI. | Never accept the top hit without checking authors, year and type (the 2-of-3 rule in the plan). |
| 10 | **Retraction Watch data is already inside Crossref.** The retracted work has `updated-by[] {type:"retraction", source:"retraction-watch"}`. The notice has `update-to[]`. OpenAlex has `is_retracted` / `is_pulled` / `pull_notice_works`. | Retraction checks need no extra service. |
| 11 | **arXiv `id_list` results are NOT returned in input order**, an unknown id gives 200 with `totalResults=0` (no error entry), and a malformed id gives **400** plus an Atom error entry. `arxiv.org/api/query` **302-redirects to `http://export.arxiv.org`** (plain http). | Match by id. Call `https://export.arxiv.org/api/query` directly. |
| 12 | **models.dev**: 6.85 MB, 326 providers, 10,066 model entries. There is **no local `ollama` provider** (only `ollama-cloud` and `lmstudio`). Prices for CN-billed providers look FX-converted to USD (inference). | Pin a snapshot and filter to the providers we care about. |

---

## 1. Shared client rules (all connectors)

- **User-Agent**: `Orange/<version> (+https://github.com/<org>/Orange-agent)`. Send contact email only where the service asks for one: Crossref `mailto`, Unpaywall `email`. The value must come from the user's settings (`[contacts].email`). Never hard-code or invent it. The OpenAlex key flow also refuses placeholder or agent-named emails.
- **Pacing per host** (token bucket, single connection, unless noted):

| Host | Orange default | Hard limit observed / documented |
|---|---|---|
| api.openalex.org | 5 req/s list, **1 req/s** search, **1 req/s** semantic | no key: 10 req/s per IP, key: 30 req/s (doc). Semantic, >5-boolean search and >10 topic-OR filters: 1–2 req/s, **no bursts** |
| api.crossref.org | polite: 3/s and 3 concurrent for queries, 10/s for DOI GETs | headers `x-rate-limit-limit`, `x-rate-limit-interval`, `x-concurrency-limit`, `x-api-pool` (verified, see §3) |
| export.arxiv.org | 1 req / 3 s, 1 connection | ToU: "no more than one request every three seconds … single connection" (no headers sent) |
| sparql.dblp.org | 1 req/s (inference; no policy found) | none observed |
| api.unpaywall.org | 1 req/s | no headers. Doc says 100k/day (UNVERIFIED) |
| api2.openreview.net | 1 req / 3 s | `ratelimit-policy: 20;w=60` (search, groups), `180;w=60` (notes) |

- **Retry**: on 429 or 503, sleep for `Retry-After` (OpenAlex also puts `retryAfter` in the body), then retry with exponential backoff. A per-second 429 from OpenAlex costs nothing. On 403 from Crossref, stop: it means a manual block.
- **DOI normalisation**: lowercase, strip `https://doi.org/` and `doi:`. OpenAlex returns `https://doi.org/10.48550/arxiv.1706.03762`. Crossref returns lowercased `10.1016/s0140-…`. dblp returns `https://doi.org/10.1609/AAAI.V38I16.29728` (upper case).
- **Cache everything** (SQLite keyed by normalised URL). OpenAlex singletons are free, so re-validate cheaply. Searches cost 10 credits each.

Verified helper (from `probe_clients.py`, ran live):

```python
import time, httpx
from urllib.parse import urlsplit

class PoliteClient:
    """One httpx.Client + a per-host minimum interval (seconds)."""
    def __init__(self, min_interval: float = 3.0):
        self.min_interval = min_interval
        self._last: dict[str, float] = {}
        self.http = httpx.Client(headers={"User-Agent": UA}, timeout=30.0, follow_redirects=True)

    def get(self, url: str, **kw) -> httpx.Response:
        host = urlsplit(url).netloc
        wait = self._last.get(host, 0) + self.min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            r = self.http.get(url, **kw)
        finally:
            self._last[host] = time.monotonic()
        ra = r.headers.get("retry-after")       # OpenAlex 429s carry it
        if r.status_code == 429 and ra and ra.isdigit() and int(ra) <= 60:
            time.sleep(int(ra) + 1)
            r = self.http.get(url, **kw)
            self._last[host] = time.monotonic()
        return r
```

(httpx 0.29.0 is already in the probe venv as a pydantic-ai dependency. Production code should use `httpx.AsyncClient` with an `asyncio` lock per host.)

---

## 2. OpenAlex (`https://api.openalex.org`): CC0 data, metered API

### 2.1 Auth, budget, headers

- **The key is optional but strongly recommended.** Send it as `?api_key=KEY` or `Authorization: Bearer KEY` (doc says both are identical). Only the keyless path was verified.
- **No key**: $0.10/day = **1000 credits, shared by everyone on the IP**. Every keyless response carries `meta.notice` saying so.
- **Free key**: $1/day (10,000 credits). A new account is paced at $0.10 per 5 min until it has spent its first $1 (doc).
- **Getting a key for the user** (doc only, NOT executed, because it needs the user's real email): `POST https://api.openalex.org/api-keys` with `{"email": "...", "agent": "Orange"}` returns 201 `{"api_key", "status":"pending_activation", ...}`. Until the user clicks the email link, the key gets `403 key_not_activated`. Other responses: `409 agent_key_exists`, `409 activation_pending`, and 400 for placeholder emails. `GET /api-keys` returns these instructions as JSON. The Orange settings page can offer this as a "Get key by email" button.
- **Headers observed on every response**:

```
x-ratelimit-cost-usd: 0.001          x-ratelimit-credits-used: 10     # this request
x-ratelimit-limit: 1000              x-ratelimit-limit-usd: 0.1       # daily budget (credits / USD)
x-ratelimit-remaining: 990           x-ratelimit-remaining-usd: 0.099
x-ratelimit-reset: 38390             # seconds to 00:00 UTC
x-ratelimit-onetime-remaining: 0     x-ratelimit-prepaid-remaining-usd: 0
```

  `meta.cost_usd` repeats the cost. 1 credit = $0.0001.
- **Observed cost per call**: `/works?search=` 10, `/works?search.semantic=` 10, `/topics?search=` 10, `/works?filter=…` 1, `/sources?filter=` 1, `/source-lists` 1, `/works/{id}` and `/works/doi:…` **0**, errors (400) 0. Doc also lists: `group_by` 1 on a list and 10 on a search, `rerank=true` +10, PDF/GROBID content 100.
- `GET /rate-limit` **without a key gives 401** `{"error":"Authentication required",...}`. With a key it returns budget plus `per_second_limits` (doc).

### 2.2 Endpoints Orange uses

| Purpose | Request | Notes |
|---|---|---|
| Keyword search | `/works?search=…` | Matches title + abstract + **full text** + keywords (internally `fulltext.search`). Default order is relevance. `sort=cited_by_count:desc` works. |
| Scoped search (preferred) | `/works?search.title_and_abstract=…` / `search.title_abstract_keywords=` / `search.title=` / `.exact` variants | Several scoped params combine with AND. **Only one of `search`, `search.exact`, `search.semantic` per request.** Boolean `AND OR NOT` (upper case), `"phrase"`, `"a b"~5`. URL ≤ 8190 bytes, otherwise use `POST /` with OQL (doc). |
| Semantic | `/works?search.semantic=<≤2000 chars>&per_page≤50` | Response has `relevance_score`. Allowed filters: `author.id, authorships.author.id, authorships.institutions.id, authorships.institutions.lineage, funders.id, has_abstract, has_fulltext, institution.id, institutions.id, is_oa, is_retracted, language, open_access.is_oa, primary_location.license, primary_location.source.id, publication_year, type`. Anything else gives 400 (verified with `cited_by_count`). |
| By DOI | `/works/doi:10.1038/nature14539` or `/works/https://doi.org/10.48550/arXiv.1706.03762` | Free. 404 if unknown. |
| By id | `/works/W2626778328` | Free. |
| Batch by DOI | `/works?filter=doi:10.a/x\|10.b/y&per_page=100` | Up to 100 OR values per filter. Costs **1 credit** (a list call), versus 100 free singletons. |
| Journals | `/sources?filter=listed_in:ccf-a&select=…` / `issn:0018-9448` | `listed_in`, `is_core`, `is_in_doaj`, `summary_stats{2yr_mean_citedness,h_index,i10_index}`, `apc_usd`, `topics[]`. |
| Journal lists | `/source-lists?per_page=100` and `/source-lists/ccf-a` | 72 lists, including `ccf-a/b/c` (7th edition, journals only, `list_version 2026-10-09`), `dongbi-a..d`, `oarl`, `doaj`, `cwts-core`, `abdc-*`, `ft50`, `utd24`. |
| Works in CCF journals | `/works?filter=primary_location.source.listed_in:ccf-a,publication_year:2025` | Verified: 12,054 works. |
| Topics | `/topics?search=…` and `/topics/T10028` | 4-level hierarchy: `domain > field > subfield > topic`, plus `keywords[]` and `description`. `concepts` are **deprecated**. |
| Pages | `page=N` (first 10,000 results only) | `cursor=*` page 1 works keyless. **Page 2 or later needs a key** (401). |
| Full text | `content_urls.pdf` / `.grobid_xml` → `https://content.openalex.org/works/W….pdf` | **Key required** (401 keyless). $0.01 each. About 60M OA works. |

`per_page` and `per-page` are both accepted. The maximum is 100.

### 2.3 Trimmed work shape (fields Orange needs)

Fixtures: `openalex.work.by_doi.json`, `openalex.works.search.nokey.json`.

```json
{"id":"https://openalex.org/W2626778328","doi":"https://doi.org/10.48550/arxiv.1706.03762",
 "ids":{"openalex":"…","doi":"…","mag":"2626778328","arxiv":"https://arxiv.org/abs/1706.03762"},
 "title":"Attention Is All You Need","publication_year":2017,"type":"conference-paper",
 "authorships":[{"author_position":"first","author":{"id":"https://openalex.org/A…|null","display_name":"…","orcid":null},
                 "institutions":[{"id":"…","display_name":"…"}]}],
 "primary_location":{"id":"pmh:oai:proceedings.neurips.cc:2017/…","is_oa":true,"landing_page_url":"…","pdf_url":null,
   "source":{"id":"https://openalex.org/S4363606243","display_name":"neural information processing systems",
             "issn_l":"1049-5258","is_core":true,"listed_in":["cwts-core","norway-2"]}},
 "best_oa_location":{"…":"same shape; pdf_url may be null"},
 "locations":[{"id":"pmh:oai:arXiv.org:1706.03762","pdf_url":"https://arxiv.org/pdf/1706.03762","version":"submittedVersion"}],
 "open_access":{"is_oa":true,"oa_status":"diamond","oa_url":"…"},
 "content_urls":{"pdf":"https://content.openalex.org/works/W2626778328.pdf","grobid_xml":"…"},
 "cited_by_count":123456,"abstract_inverted_index":{"The":[0,18],"dominant":[1]},
 "primary_topic":{"id":"…/T10028","display_name":"Topic Modeling","score":0.93,"subfield":{},"field":{},"domain":{}},
 "topics":[…],"keywords":[{"id":"…","display_name":"few-shot learning","score":0.93}],
 "is_retracted":false,"is_pulled":false,"pull_notice_works":[]}
```

Gotchas:
- **`best_oa_location.pdf_url` is often null even when a PDF exists elsewhere.** For Attention it was null, while `locations[1].pdf_url = https://arxiv.org/pdf/1706.03762`. Scan `locations[]` and fall back to `ids.arxiv`.
- `authorships[].author.id` **can be null** (GPT-3 paper). Use `display_name`/`raw_author_name` as the fallback key.
- `abstract_inverted_index` can be null (Nature "Deep learning": publisher abstract withheld).
- Records merge arXiv and the proceedings version: `doi` may be the arXiv DataCite DOI while `primary_location` is NeurIPS. Venue resolution must use `primary_location.source`, not the DOI prefix.
- New fields since most people's mental model: `is_pulled`, `pull_notice_works[{id,display_name,link_type:"retraction"}]`, `content_urls`, `has_content`, `listed_in`, `is_xpac` (the "expansion corpus" is opt-in), `lineage`, `parent_works`.

Verified snippets:

```python
def oa_reconstruct_abstract(inv: dict[str, list[int]] | None) -> str | None:
    if not inv:
        return None
    pos = {i: w for w, idxs in inv.items() for i in idxs}
    return " ".join(pos[i] for i in sorted(pos))

params = {"search.title_and_abstract": query, "per_page": 5, "select": OA_SELECT,
          "filter": "publication_year:>2023"}
r = c.get("https://api.openalex.org/works", params=params,
          headers={"Authorization": f"Bearer {key}"} if key else {})
# live: count=723, x-ratelimit-credits-used=10, results normalised via oa_norm()
```

### 2.4 Errors observed (bodies saved as fixtures)

| Status | When | Body |
|---|---|---|
| 400 | bad filter with semantic | `{"error":"Invalid query parameters error.","message":"Filter 'cited_by_count' is not supported with semantic search. Supported filters: …"}` |
| 401 | keyless cursor page 2 | `{"error":"API key required for cursor paging","message":"… Without a key, page=2, page=3 and so on reach the first 10,000 results."}` |
| 401 | invalid key | `{"error":"Invalid or missing API key","message":"API key not found. …"}`. **A wrong key does not fall back to keyless.** |
| 401 | keyless content download | `{"error":"API key required","message":"Content downloads require an API key. …"}` |
| 429 | keyless search under load | `{"error":"Rate limit exceeded","message":"Anonymous search is temporarily rate-limited while the search cluster is under elevated load. Please retry in 39s, or use a free API key …","retryAfter":39}` plus header `retry-after: 39` |
| 429 (doc) | per-second or budget | body `"reason"`: `requests_per_second`, `broad_boolean_query`, `wide_or_filter`, `semantic_search`, or `daily_budget` (the budget resets at 00:00 UTC) |

---

## 3. Crossref (`https://api.crossref.org`): metadata and retractions

- **Auth / pools** (from the doc page dated 2025-10-16; every header below was observed):

| Pool (`x-api-pool`) | How | DOI lookup | Query/filter |
|---|---|---|---|
| public (`public-single` / `public-array`) | nothing | 5/s, concurrency 1 | **1/s**, concurrency 1 |
| polite (`polite-single` / `polite-array`) | `?mailto=user@…` (or a mailto in the UA) | **10/s, conc 3** | **3/s, conc 3** |
| Metadata Plus | header `crossref-api-key: Bearer KEY` (paid) | 150/s | 150/s |

  Exceeding a limit gives 429. A manual block gives 403. Always send `mailto` (from the user's settings).
- **GET by DOI**: `/works/{doi}?mailto=…`. Unknown DOI gives **404 with `text/plain` body `Resource not found.`** (not JSON).
- **Fuzzy citation match**: `/works?query.bibliographic=<free-text citation>&rows=5&select=DOI,title,author,issued,container-title,type,is-referenced-by-count,updated-by,abstract,score&mailto=…`. Ranked by `score`. **Must post-validate** (see Surprise #9; the Wakefield query also returned a same-title letter, not the original).
- **Retraction detection** (verified on Wakefield 1998, `10.1016/S0140-6736(97)11096-0`):
  - Original work: `"updated-by":[{"DOI":"10.1016/s0140-6736(10)60175-4","type":"retraction","label":"Retraction","source":"retraction-watch","updated":{"date-time":"2010-02-06T00:00:00Z"},"record-id":"4036"}, {"type":"correction",…}]`
  - Notice: `"update-to":[{"DOI":"10.1016/s0140-6736(97)11096-0","type":"retraction","source":"retraction-watch",…}]`
  - `source` is `"retraction-watch"` or `"publisher"`. `relation` was `{}` in both cases. Treat `type ∈ {retraction, withdrawal, removal}` as pulled (the latter two are inference) and `expression_of_concern` as a warning.
  - Bulk listing: `/works?filter=update-type:retraction,from-update-date:2026-11-01` (verified, 1266 hits). Items are notices carrying `update-to`.
- Message shape: `{"status":"ok","message-type":"work"|"work-list","message":{…}}`. List: `message.items[]`, `message.total-results`. Fields: `DOI`, `title[]`, `author[{given,family,sequence,affiliation[],ORCID?}]`, `issued.date-parts[[y,m,d]]`, `container-title[]`, `type`, `is-referenced-by-count`, `abstract` (JATS XML string, often missing), `license[]`, `link[]` (TDM links), `reference[]` (large, so drop it).

```python
def cr_retraction(msg: dict) -> dict | None:
    for u in msg.get("updated-by") or []:
        if u.get("type") in ("retraction", "withdrawal", "removal"):
            return {"notice_doi": u["DOI"], "type": u["type"], "source": u.get("source"),
                    "date": (u.get("updated") or {}).get("date-time")}
    return None
# live: {'notice_doi': '10.1016/s0140-6736(10)60175-4', 'type': 'retraction',
#        'source': 'retraction-watch', 'date': '2010-02-06T00:00:00Z'}
```

UNVERIFIED: `rows` max 1000; deep paging with `cursor=*`; `filter=has-abstract:true`.

---

## 4. arXiv API (`https://export.arxiv.org/api/query`): Atom XML

- **Params**: `search_query` (field prefixes `ti: au: abs: co: jr: cat: rn: all:`, plus `AND OR ANDNOT`, quoted phrases), `id_list=1706.03762,hep-th/9711200` (versions allowed: `1512.03385v1`), `start`, `max_results`, `sortBy=relevance|lastUpdatedDate|submittedDate`, `sortOrder=ascending|descending`. No auth. **No rate-limit headers are sent.** ToU: 1 request / 3 s, one connection; it calls this the "legacy arXiv API" (any successor is UNVERIFIED).
- `max_results=3000` was honoured (6.4 MB response). Do not do this; page with ≤200.
- **Host**: `https://arxiv.org/api/query` gives **302 to `http://export.arxiv.org/...`**. Use `https://export.arxiv.org` directly.
- **Atom fields** (namespaces: `a=http://www.w3.org/2005/Atom`, `arxiv=http://arxiv.org/schemas/atom`, `os=http://a9.com/-/spec/opensearch/1.1/`):
  `os:totalResults`, and per `a:entry`: `a:id` (`http://arxiv.org/abs/1706.03762v7`, always http and versioned), `a:title` (contains newlines, so collapse whitespace), `a:summary`, `a:published` (v1 date), `a:updated` (latest version), `a:author/a:name` (one name string, sometimes with a leading space), `a:category@term` (repeated), `arxiv:primary_category@term`, `arxiv:comment`, and **only if present** `arxiv:journal_ref` and `arxiv:doi` plus `a:link[@title="doi"]`. `a:link[@title="pdf"]` gives `https://arxiv.org/pdf/<id>v<N>`. `arxiv:affiliation` was not seen.
- **Error semantics**: an unknown id gives 200 with `totalResults=0` and no entries. A malformed id gives **400** with one entry whose `a:id` = `https://arxiv.org/api/errors#incorrect_id_format_for_not_an_id` and `a:summary` = message.
- **Ordering**: `id_list=1706.03762,1512.03385v1,2101.00001` came back as 1512, 1706, 2101 (sorted by date, not input order).
- **LaTeX source** (plan: "prefer the arXiv source"): `https://arxiv.org/e-print/1706.03762` gives 301 to `/src/1706.03762`. `/src/1706.03762v7` gives `200 application/gzip`, `content-disposition: attachment; filename="arXiv-1706.03762v7.tar.gz"` (HEAD only). Some submissions are a single gzipped `.tex` or PDF-only (UNVERIFIED here). ToU allows storing e-prints for personal or research use, not redistribution. Metadata is CC0.

```python
NS = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom",
      "os": "http://a9.com/-/spec/opensearch/1.1/"}
root = ET.fromstring(r.text); total = int(root.findtext("os:totalResults", "0", NS))
for e in root.findall("a:entry", NS):
    eid = e.findtext("a:id", "", NS)
    if "/api/errors" in eid: raise ValueError(e.findtext("a:summary", "", NS))
    arxiv_id = eid.rsplit("/abs/", 1)[-1]                     # '1706.03762v7'
    doi = e.findtext("arxiv:doi", None, NS); jref = e.findtext("arxiv:journal_ref", None, NS)
# live: [('hep-th/9711200v3','10.1023/A:1026654312961','Adv.Theor.Math.Phys.2:231-252,1998'),
#        ('1706.03762v7', None, None)]
```

---

## 5. dblp: use SPARQL, not the search API

- **`https://dblp.org/search/publ/api?q=…&format=json` and `/search/venue/api`** return `HTTP 202`, `content-type: text/html`, `refresh: 2; url=/.within.website/x/cmd/anubis/api/pass-challenge?...` ("Protected by Anubis", v1.27.0, `"algorithm":"metarefresh","difficulty":1`). The same happens on `dblp.uni-trier.de`, `dblp.dagstuhl.de`, `Accept: application/json`, and `dblp.org/rec/<key>.bib`. Detect it with `status == 202 and "anubis" in body`. **Do not automate the challenge.** Whether dblp offers an API exemption is UNVERIFIED (nothing on blog.dblp.org).
- **SPARQL endpoint (works, no challenge, about 0.1–0.5 s)**: `GET https://sparql.dblp.org/sparql?query=<urlenc>` with `Accept: application/sparql-results+json`. Response: `{"head":{"vars":[…]},"results":{"bindings":[{var:{"type","value",…}}]},"meta":{"query-time-ms","result-size-total"}}`.
- Schema prefix `dblp: <https://dblp.org/rdf/schema#>`. Predicates seen on a record: `dblp:title` (**ends with a period**: `"Attention is All you Need."`), `dblp:yearOfPublication` (xsd:gYear), `dblp:authoredBy` (→ `https://dblp.org/pid/…`), `dblp:publishedIn` ("NIPS", a string), `dblp:publishedInStream` (→ `https://dblp.org/streams/conf/nips`), `dblp:doi` (URI, upper-case), `dblp:primaryDocumentPage`, `dblp:pagination`, `dblp:listedOnTocPage`, `dblp:numberOfCreators`, `rdf:type dblp:Inproceedings|Article…`, `rdfs:label`.
- Stream (venue) entity `https://dblp.org/streams/conf/nips`: `dblp:streamTitle`, `primaryStreamTitle`, `formerStreamTitle`, `webpage`, `indexPage`, `owl:sameAs` Wikidata, `subStream`/`relatedStream` (workshops). **The stream key `conf/nips` is the join key** with the CCF PDF URL column (`…/db/conf/nips/`) and ccf-deadlines' `dblp: nips`.
- Keyword search with `FILTER(CONTAINS(LCASE(?title), "retrieval-augmented generation"))` plus a year filter ran in 410 ms (fixture `dblp.sparql.keyword_filter.json`).
- Offline alternative: `https://dblp.org/xml/dblp.xml.gz` (HEAD 200, **1.07 GB**, last-modified 2026-11-25). Not challenged on HEAD. GET is UNVERIFIED. Data is CC0.

```python
q = f'''PREFIX dblp: <https://dblp.org/rdf/schema#>
SELECT ?p ?year ?venue ?stream ?doi WHERE {{
  ?p dblp:title {json.dumps(title.rstrip(".") + ".")} ; dblp:yearOfPublication ?year .
  OPTIONAL {{ ?p dblp:publishedIn ?venue }} OPTIONAL {{ ?p dblp:publishedInStream ?stream }}
  OPTIONAL {{ ?p dblp:doi ?doi }} }} LIMIT 5'''
r = c.get("https://sparql.dblp.org/sparql", params={"query": q},
          headers={"Accept": "application/sparql-results+json"})
# live: [{'p': 'https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17', 'year': '2017',
#         'venue': 'NIPS', 'stream': 'https://dblp.org/streams/conf/nips'}]
```

Exact-title equality is brittle (case and punctuation). For citation checks, normalise and use `CONTAINS(LCASE(...))` on a distinctive substring, then fuzzy-match in Python.

---

## 6. Unpaywall (`https://api.unpaywall.org/v2/{doi}?email=…`)

- **`email` is required**: without it you get **422** `{"HTTP_status_code":422,"error":true,"message":"Email address required in API call, ..."}`. A placeholder `@example.org` was accepted (200), but Orange must send the user's real address.
- **Covers Crossref DOIs only**: the arXiv DataCite DOI `10.48550/arxiv.1706.03762` gives **404 with an HTML body** (not JSON).
- Fields: `doi, is_oa, oa_status (gold|green|hybrid|bronze|diamond?|closed), best_oa_location{url, url_for_pdf, url_for_landing_page, host_type, version, license, oa_date}, oa_locations[], journal_is_oa, journal_is_in_doaj, journal_issn_l, year, title, genre, z_authors[]`. Some location fields now hold the literal string `"deprecated"` (`evidence`, `updated`). `url_for_pdf` can be null when only a landing page is known.
- No rate headers. Doc limit is 100,000 calls/day (UNVERIFIED). OpenAlex's `open_access` and `locations[]` carry equivalent OA data. For "Deep learning", both gave `oa_status: green` and the same HAL repository copy. Orange can therefore skip Unpaywall when OpenAlex already has the work. Use Unpaywall only as a fallback.

---

## 7. OpenReview API v2 (`https://api2.openreview.net`)

| Endpoint (anonymous) | Result |
|---|---|
| `GET /notes?invitation=ICLR.cc/2025/Conference/-/Submission&limit=1` | **403** `{"name":"ChallengeRequiredError","message":"Challenge verification required (…)","status":403,"details":{"challengeUrl":"https://openreview.net/challenge?redirect=…"}}` |
| `GET /notes?forum=<id>`, `GET /notes?id=<id>` | **403** ChallengeRequiredError |
| `GET /notes/search?term=retrieval%20augmented&limit=1` | **200** `{"notes":[…],"count":10000}`. Returns submissions **and reviews**. Each note has `forumContent` (the paper's title, abstract, venue, venueid, pdf, `_bibtex`, authors) and `content` (for a review: `rating`, `confidence`, `soundness`, `strengths`, `weaknesses`, …), `invitations[]` (`…/-/Official_Review`), `forum`, `replyto`, `signatures`, `license` ("CC BY 4.0"). |
| `GET /groups?id=ICLR.cc/2025/Conference` | **200** venue config (`submission_id`, `withdrawn_venue_id`, …) |

- Rate headers: `ratelimit-policy: 20;w=60` (search, groups) and `180;w=60` (notes), plus `x-ratelimit-remaining`/`-reset`.
- `openreview-py` 2.9.4 (MIT, PyPI) has `Client(baseurl, username, password, token)` with `OPENREVIEW_USERNAME`/`PASSWORD` env vars and MFA support. Its source has no `ChallengeRequiredError` handling. Whether a **logged-in** token avoids the challenge is **UNVERIFIED** (no account was used). Bulk-review reuse terms are still unchecked, as the plan says.
- Orange plan: (a) anonymous `/notes/search` for spot lookups; (b) calibration downloads only with the user's OpenReview login, behind a setting.
- **2026-12-04 re-check (anonymous):** `GET /notes?id=<forum>` on **v2 and v1** (`api.openreview.net`) still gives 403 `ChallengeRequiredError` (`ratelimit-policy: 180;w=60`). `GET /notes/search?term=<forum id>&source=forum` gives **200 `{"notes":[],"count":0}`**: the search does not match ids. `GET /notes/search?term=retrieval%20augmented%20generation&source=forum&limit=3` gives 200, `count` 10000, notes with `id`, `forum`, `content.{title, authors, authorids, abstract, venue, venueid, paperhash, html}` (values wrapped as `{"value": …}`), `cdate` / `pdate` / `mdate` in ms, `license`; `ratelimit-policy: 20;w=60`. Orange therefore never sends an id lookup: an OpenReview id is checked through a title search whose hits must include that forum (`docs/dev/LITERATURE.md` §6).

---

## 8. models.dev (`https://models.dev/api.json`, MIT, repo `anomalyco/models.dev`)

- One GET, no auth, Cloudflare `etag` (`cache-control: public, max-age=0, must-revalidate`, so send `If-None-Match`). **6,849,067 bytes (6.85 MB)**. Snapshot saved at `recon/literature/models.dev.api.json`.
- Other endpoints (README): `?type=all|decision`, `/models.json` (provider-agnostic), `/catalog.json` (both), `/experimental/v2.0/api.json`, `/logos/{provider}.svg`.
- **Shape**: `{ "<provider_id>": {id, name, npm, env[], doc, api?, models: { "<model_id>": Model } } }`. There are 326 providers and 10,066 models. `api` (base URL) appears on 301 of 326 providers and is missing for first-party SDK providers (openai, anthropic, google, xai, mistral, azure, bedrock, vertex).
- **Model fields** (count present out of 10,066): `id, name, description, attachment, reasoning, tool_call, release_date, last_updated, modalities{input[],output[]}, open_weights, limit{context, output, input?(1988)}` (all), `family` 9791, `temperature` 9748, `cost` 9616, `canonical_model_id` 8798 (e.g. `anthropic/claude-opus-5-5`), `reasoning_options` 8068 (`[{type:"effort",values:[…]}|{type:"toggle"}|{type:"budget_tokens"}]`), `structured_output` 7577, `knowledge` 5744 (`YYYY-MM`), `interleaved` 1756 (`true` or `{field:"reasoning_content"|"reasoning_details"}`), `provider` 901 (**per-model override `{npm, api}`**), `status` 865 (`deprecated|beta|alpha`), `type` 439 (`image|embedding|video|transcription|speech|reranking|chat|realtime`), `experimental` 161 (`{modes:{fast:{cost, provider:{body,headers}}}}`).
- **`cost`**: **USD per 1M tokens** (README): `input, output, cache_read?, cache_write?, reasoning?, input_audio?, output_audio?, tiers?[{input,output,cache_read,tier:{type:"context",size:272000}}], context_over_200k?{…}`. 450 models have **no `cost`**. CN-billed providers show odd USD decimals (e.g. alibaba-cn `qwen4-max` input 1.497163), which look FX-converted (inference). Do not present these as official CNY prices.
- **Modalities values**: input `text, image, pdf, video, audio`; output `text, image, video, audio`.
- **Providers Orange cares about** (all present unless noted):

| id | npm (→ Orange protocol, our mapping) | api / env | #models |
|---|---|---|---|
| openai | @ai-sdk/openai (→ openai-responses) | — / OPENAI_API_KEY | 46 |
| anthropic | @ai-sdk/anthropic (→ anthropic-messages) | — / ANTHROPIC_API_KEY | 18 |
| google | @ai-sdk/google (→ gemini) | — / GOOGLE_API_KEY, GEMINI_API_KEY | 36 |
| deepseek | openai-compatible | https://api.deepseek.com / DEEPSEEK_API_KEY | 4 |
| moonshotai / moonshotai-cn | openai-compatible | https://api.moonshot.ai/v1 / .cn/v1, MOONSHOT_API_KEY | 6 / 6 |
| alibaba / alibaba-cn (Qwen) | openai-compatible | dashscope-intl / dashscope.aliyuncs.com/compatible-mode/v1, DASHSCOPE_API_KEY | 34 / 68 |
| zhipuai / zai | openai-compatible | https://open.bigmodel.cn/api/paas/v4 / https://api.z.ai/api/paas/v4, ZHIPU_API_KEY | 18 / 20 |
| minimax / minimax-cn | **@ai-sdk/anthropic** (Anthropic-compatible) | https://api.minimax.io/anthropic/v1 / .cn | 8 / 8 |
| openrouter | @openrouter/ai-sdk-provider (→ openai-chat) | https://openrouter.ai/api/v1 / OPENROUTER_API_KEY | 375 |
| siliconflow / siliconflow-cn | openai-compatible | https://api.siliconflow.com/v1 / .cn/v1, SILICONFLOW(_CN)_API_KEY | 57 / 46 |
| volcengine | openai-compatible | https://ark.cn-beijing.volces.com/api/v3 / ARK_API_KEY | 17 |
| ollama-cloud | openai-compatible | https://ollama.com/v1 / OLLAMA_API_KEY | 28 |
| lmstudio | openai-compatible | http://127.0.0.1:1234/v1 | 3 |
| **ollama (local)** | **absent**. Orange must add `http://localhost:11434/v1` itself | | |

  Also present: stepfun, tencent-tokenhub, modelscope, qiniu-ai, xiaomi, the `*-coding-plan` variants, azure, amazon-bedrock, google-vertex, xai, mistral. 285 of 326 providers use `@ai-sdk/openai-compatible`.
- **Snapshot-id rule (plan D6)**: Anthropic lists both alias and dated ids for older models (`claude-opus-4-5` and `claude-opus-4-5-20251101`), but the newest have **only** an undated id (`claude-opus-5-5`, `claude-sonnet-5-5`). The rule "record the exact snapshot id only" therefore needs a fallback: record `id` plus `release_date`/`last_updated`.
- Note: `genai-prices` 0.2.5 (MIT, pydantic) is already installed as a pydantic-ai dependency. It is an alternative price table, but it was not compared here.

---

## 9. ccf-deadlines (`github.com/ccfddl/ccf-deadlines`, **MIT**, ~9.6k stars, pushed 2026-11-26)

- Layout: `conference/<SUB>/<name>.yml` (387 files; SUB ∈ `AI CG CT DB DS HI MX NW SC SE`), `conference/types.yml` (SUB → Chinese/English names), `accept_rates/<SUB>/<name>.yml` (322), `scripts/conference-yaml-schema.yml` (JSON-Schema, "CCFDDL Conference Specification 3.0.X").
- Conference YAML (top level is a **list**):

```yaml
- title: AAAI                       # short name, upper case
  description: AAAI Conference on Artificial Intelligence
  sub: AI
  rank: {ccf: A, core: A*, thcpl: A}   # ccf: A|B|C|N (required); core: A*|A|B|C|N; thcpl: A|B|N
  dblp: aaai                        # → dblp.org/db/conf/aaai, stream conf/aaai
  confs:
    - year: 2027
      id: aaai27
      link: https://aaai.org/conference/aaai/aaai-27/
      timeline:                     # 1..n rounds
        - abstract_deadline: '2026-07-21 23:59:59'   # 'YYYY-MM-DD HH:MM:SS' or 'TBD'
          deadline: '2026-07-28 23:59:59'            # required
          rebuttal_deadline: '2026-10-31 23:59:59'   # optional
          decision_deadline: '2026-11-30 23:59:59'   # optional
          comment: 'Regular round'                   # optional
      timezone: UTC-12              # enum UTC-12..UTC+12, UTC, UTC+0, AoE, PT
      date: February 16-23, 2027
      place: Montréal, Québec, Canada
```

- `accept_rates/*.yml`: `- title, accept_rates: [{year, submitted, accepted, str, rate, source}]`.
- **Ready-built JSON**: `https://ccfddl.com/conference/allconf.json` (804 KB, a list of 387 items, each with an extra `conference_key`) and `allacc.json`. The generated files are git-ignored in the repo.
- **MCP server**: `https://ccfddl.com/mcp` (Streamable HTTP, read-only; tools `get_filter_options, search_conferences, get_conference, upcoming_deadlines, get_acceptance_rates`). It could be mounted directly as a pydantic-ai MCP toolset (UNVERIFIED with our runtime).
- `rank.ccf: N` marks non-CCF conferences: 21 of the 63 AI files.
- The repo ships `.readme_assets/ccf_recommended_2026.pdf`, a copy of the CCF PDF that has no stated licence. Do not vendor it.

---

## 10. CCF recommended list, 7th edition (official)

- Landing page: `https://www.ccf.org.cn/Academic_Evaluation/By_category/`. The announcement there is dated **2026-03-31** ("目录于4月9日更新，修正了一个勘误"). It says: 14 journals and 23 conferences added; 6 journals and 5 conferences upgraded; 1 conference removed; 2 conferences and 1 journal downgraded; 2 conferences renamed. The public-comment window ran 2026-03-05..03-12.
- **The only official downloadable table is a PDF**: link text "第七版中国计算机学会推荐国际学术会议和期刊目录（正式版）", URL `https://www.ccf.org.cn/ccf/contentcore/resource/download?ID=112CF3BF7E1140ACEB271ADAED12A67ADFABB8FF099E40C2759502A85C8A281F`. It is served as `application/octet-stream` with `content-disposition: attachment; filename="第七版…（正式版）.pdf"` (346,777 bytes, 72 pages, WPS-generated, created 2026-04-09). **There is no xlsx or csv.** The ID-based URL is opaque, so Orange's init step should scrape the link from the landing page (anchor text contains `第七版` and `正式版`) and fall back to a pinned URL plus sha256.
- **The HTML category pages are stale.** `/Academic_Evaluation/AI/` (and the other nine: `ARCH_DCP_SS, CN, NIS, TCSE_SS_PDL, DM_CS, TCS, CGAndMT, AI, HCIAndPC, Cross_Compre_Emerging`) list rows as `<li><div>No</div><div class="sname">ABBR</div><div>Full name</div><div>Publisher</div><div><a>dblp url</a></div></li>`. They show IJCAI = A and no ICLR, which contradicts the 7th-edition PDF (ICLR = A, conference #7; IJCAI = B, #14). Do not use them for ranks.
- **PDF parsing** (verified with poppler `pdftotext -layout`; `pypdf` is not installed in the venv): sections run `中国计算机学会推荐国际学术期刊|会议` → `（领域）` → `一、A 类 / 二、B 类 / 三、C 类`. Rows look like `<no> <ABBR> <full name> <publisher> <dblp url>`. **Long names wrap onto the lines above and below the row** (e.g. TCAD, ACL, CVPR), and some rows have no URL (e.g. `JATS`). A naive line regex counted journals 37 A / 103 B / 140 C and conferences 56 A / 129 B / 190 C. These counts are approximate; validate them against OpenAlex `ccf-a` = 37 sources (matches), `ccf-b` 111 and `ccf-c` 145 (OpenAlex counts ISSN-matched sources).
- **Verified with Orange's parser (2026-12-04, `orange_core.venues.ccf.parse_ccf_official_pdf`, pypdf text positions with wrapped names, publishers, abbreviations and URLs joined):** the PDF above has SHA-256 `271b630b576bf8a4f802e767f5694caded93680e22b3a19bef7902591c45c1d3` (346,777 bytes; pinned as `CCF7_PDF_SHA256`), and parses to **journals 37 A / 113 B / 145 C and conferences 58 A / 132 B / 196 C** (681 entries; each of the 60 sections is numbered 1..n without a gap). The downloader reads the link from the landing page, falls back to the pinned URL, warns (`ccf_pdf_changed`) when the hash differs, and rejects a PDF whose layout no longer passes the sanity checks (`docs/dev/VENUES.md` §4).
- Join key: the dblp URL path (`db/conf/iclr` → `conf/iclr`). Normalise `http`/`https`, `dblp.uni-trier.de` vs `dblp.org`, and a trailing `index.html`.
- Licence: none stated, so download at init on the user's machine and never bundle (as the plan says). A small text excerpt (`ccf7.pdftotext.ai_conf_A.excerpt.txt`, 30 lines) is in the samples for parser tests. Confirm that keeping it in the repo is acceptable.
- Separate list (not the same thing): "CCF发布计算领域高质量科技期刊分级目录" at `/ccftjgjxskwml/` (Chinese journals). Not inspected.

---

## 11. Sample fixtures (`recon/literature/samples/`)

| Service | Files |
|---|---|
| OpenAlex | `openalex.works.search.nokey.json` (2 trimmed works plus the full `meta` with `notice` and `x_query.oql`), `openalex.work.by_doi.json`, `openalex.work.retracted.select.json`, `openalex.works.semantic.nokey.json`, `openalex.sources.listed_in_ccf-a.json`, `openalex.source-lists.ccf.json`, `openalex.topics.search.json`, `openalex.works.search.normalized.json` (output of `oa_norm`), `openalex.error.{400.semantic_filter,401.cursor_without_key,401.invalid_key,429.anonymous_search_load}.json` |
| Crossref | `crossref.work.retracted_original.json`, `crossref.work.retraction_notice.json`, `crossref.works.query_bibliographic.polite.json`, `crossref.works.filter_update-type_retraction.json`, `crossref.error.404.txt` |
| arXiv | `arxiv.query.id_list_with_doi.atom.xml`, `arxiv.query.id_list_not_found.atom.xml`, `arxiv.query.error_400.atom.xml` |
| dblp | `dblp.sparql.title_lookup.json`, `dblp.sparql.keyword_filter.json`, `dblp.sparql.record_predicates.json`, `dblp.search_api.anubis_challenge_202.html` |
| Unpaywall | `unpaywall.v2.doi.json`, `unpaywall.error.422.no_email.json` |
| OpenReview | `openreview.v2.notes_search.anonymous.json`, `openreview.v2.notes.403_challenge.json` |
| models.dev | `models.dev.api.subset.json` (full: `../models.dev.api.json`) |
| ccf-deadlines | `ccfddl.conference.AI.aaai.yml`, `ccfddl.accept_rates.AI.aaai.yml`, `ccfddl.conference.types.yml` |
| CCF | `ccf7.pdftotext.ai_conf_A.excerpt.txt` |

Offline test pattern (verified in `probe_offline_fixtures.py`): serve fixtures with `httpx.MockTransport(handler)` swapped into the client, then drive a pydantic-ai tool with `TestModel`:

```python
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel
c.http = httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": UA})
agent = Agent(TestModel(), instructions="Verify citations.")

@agent.tool_plain
def check_retraction(doi: str) -> dict:
    """Return Crossref/Retraction Watch retraction info for a DOI."""
    rec = cr_get(c, doi)
    return {"found": rec is not None, "retraction": rec and rec["retraction"]}

agent.run_sync("Is 10.1016/S0140-6736(97)11096-0 retracted?").output
# -> '{"check_retraction":{"found":false,"retraction":null}}'  (TestModel invents args; MockTransport 404)
```

(pydantic-ai 2.76.0 prints a startup banner unless `PYDANTIC_AI_NO_BANNER=1`.)

---

## 12. UNVERIFIED / open items

- OpenAlex behaviour **with** a key (per-second limits 30/s, `/rate-limit` body, content download, `rerank=true`, `POST /` OQL, new-account pacing) is doc-only.
- OpenAlex `listed_in` freshness: `list_version 2026-10-09` for the CCF lists. Whether it already applies the 2026-04-09 erratum is unknown.
- Crossref: `rows` ≤ 1000, `cursor` deep paging, Metadata Plus. Whether `withdrawal`/`removal` appear as `updated-by.type`.
- arXiv: the source tarball format of every submission, and any successor to the "legacy" API.
- dblp: whether an API allow-list or token exists for the Anubis-gated search API; a GET of the 1 GB XML dump; the SPARQL endpoint's usage policy.
- Unpaywall: the daily limit and whether placeholder emails get throttled.
- OpenReview: whether a logged-in token bypasses `ChallengeRequiredError`; the reuse terms for review data.
- Europe PMC: a numeric rate limit. OpenCitations: the limit without an access token. DataCite: the 3,000 / 5 min limit live. Semantic Scholar: behaviour with an API key (§13).
- CCF PDF: row counts are verified (§10); a full diff against ccf-deadlines and OpenAlex beyond the AI ICLR/IJCAI check is still open (the download reports tier conflicts and unconfirmed entries for each user).
- models.dev: the FX basis for CN-provider prices; whether `?type=all` adds more models than the default.


---

## 13. Services added in M1 (probed 2026-12-04)

Probed live on **2026-12-04** (UTC 13:29–13:34) from one IP, no keys, User-Agent `Orange-research-agent/0.1` without a contact e-mail, one request per 3 s. Raw bodies and headers were kept in the session scratchpad (`probes/`); the test fixtures under `packages/orange-core/tests/fixtures/literature/` are trimmed copies or hand-made after them.

### 13.1 Europe PMC (`https://www.ebi.ac.uk/europepmc/webservices/rest`, covers PubMed)

| Request | Result |
|---|---|
| `GET /search?query=TITLE_ABS:(retrieval augmented generation)&format=json&resultType=core&pageSize=2` | 200, `version` `6.9`, `hitCount` 1987, `resultList.result[]` with `id, source, pmid?, doi?, title, authorString, authorList.author[] {fullName, firstName, lastName, initials, authorId?}, pubYear, abstractText, pubTypeList.pubType[], journalInfo?, fullTextUrlList, isOpenAccess, citedByCount, firstPublicationDate`. `source` is `MED` (PubMed), `PMC`, `PPR` (preprints) and others |
| `… query=TITLE_ABS:("graph neural" OR transformer) AND PUB_YEAR:[2024 TO 3000]` | 200: phrases, `OR` and a year range work in one query |
| `GET /article/MED/32015507?format=json&resultType=core` | 200, `result` is the record (PMID 32015507, DOI `10.1038/s41586-020-2012-7`) |
| `GET /article/MED/999999999?…` | **200** with `hitCount: 0` and `result: {}` (not a 404) |
| `GET /article/MED/9500320?…` (the retracted Wakefield paper) | 200, `pubTypeList.pubType` contains **`"Retracted Publication"`** |

- No rate-limit headers, no key, no documented per-second limit (EBI asks for moderate use: UNVERIFIED in numbers). Orange paces 0.5 s and caches 7 days.
- Only `Content-Type` comes back; no `Retry-After` was seen.

### 13.2 OpenCitations (`https://api.opencitations.net`, CC0)

| Request | Result |
|---|---|
| `GET /index/v2/references/doi:10.1038/nature12373` | 200, a JSON list of 30 citation records `{oci, citing, cited, creation, timespan, journal_sc, author_sc}`; `citing` / `cited` hold space-separated ids (`omid:br/… doi:… pmid:… openalex:W…`) |
| `GET /index/v2/citations/doi:10.1038/nature12373` | 200, 1806 records |
| `GET /index/v2/references/doi:10.9999/does-not-exist` | **200 `[]`** (no 404 for an unknown DOI) |
| `GET /meta/v1/metadata/doi:A__doi:B__doi:C` (C unknown) | 200, one record per **known** DOI (`id, title, author, pub_date, venue, volume, issue, page, type, publisher, editor`; `author` is `"Family, Given [orcid:…]; …"`, `venue` `"Name [issn:…]"`); unknown ids are silently left out |

- Headers: `Access-Control-Max-Age`, `X-Cache` / `X-Redis-Cache` (HIT / MISS); no rate-limit headers. An access token is optional (`authorization` header); the limit without one is not published (UNVERIFIED). Orange paces 1 s, batches 25 DOIs per Meta request.

### 13.3 DataCite (`https://api.datacite.org`) and doi.org's registration-agency lookup

| Request | Result |
|---|---|
| `GET https://doi.org/ra/10.5281/zenodo.595738` | 200 `[{"DOI": "10.5281/zenodo.595738", "RA": "DataCite"}]` |
| `GET https://doi.org/ra/10.9999/does-not-exist-xyz` | **200** `[{"DOI": "…", "status": "DOI does not exist"}]` (not a 404) |
| `GET /dois/10.5281/zenodo.595738` | 200 JSON:API `data.attributes` with `doi, titles[], creators[] {name, nameType, givenName?, familyName?, affiliation, nameIdentifiers[]}, publisher, publicationYear, types {resourceTypeGeneral: "Software", bibtex: "misc", citeproc, schemaOrg}, descriptions[], container, dates[], relatedIdentifiers[], url, state: "findable"` and many counters; `x-anonymous-consumer: true` |
| `GET /dois/…?fields[dois]=doi,titles,creators,…` | 200, only the listed attributes (smaller answers; Orange uses this) |
| `GET /dois/10.5281/zenodo.0000000001` | 404 `{"errors":[{"status":"404","title":"The resource you are looking for doesn't exist."}]}` |

- No rate-limit headers on these answers. DataCite documents 3,000 requests per 5 minutes per IP (UNVERIFIED live). doi.org answered with `Content-Type` only.
- In this Zenodo software record every creator is `Personal` with the **full name in `familyName`** and no `givenName` (`"Ralf Gommers"`): the connector then parses the whole name (`Author.parse`), so author matching still works.

### 13.4 Semantic Scholar Graph API (`https://api.semanticscholar.org/graph/v1`, licence: non-commercial)

| Request | Result |
|---|---|
| `GET /paper/DOI:10.1038/nature12373?fields=paperId,externalIds,title,authors,year,venue,abstract,citationCount,publicationTypes,openAccessPdf,url,publicationDate,journal` | 200, `externalIds {DOI, ArXiv, PubMed, PubMedCentral, MAG, CorpusId}`, `publicationTypes ["JournalArticle"]` |
| `GET /paper/search?query=retrieval augmented generation&limit=2&year=2020-&fields=…` (twice, about 50 s apart) | **429** both times, `{"message": "Too Many Requests. Please wait and try again or apply for a key …", "code": "429"}`, `x-amzn-ErrorType: TooManyRequestsException`, **no `Retry-After`** |

- The keyless pool is shared by every anonymous client and was exhausted during the probe: keyless search is unreliable. Orange paces 3 s without a key (1 s with one), backs off exponentially on 429, and keeps Semantic Scholar opt-in (its licence allows non-commercial use only). Behaviour **with** a key (1 request / s documented) is UNVERIFIED.

### 13.5 Not probed again

Unpaywall (§6) and the four core services (§2–§5) were not probed again; the M1 connectors use the shapes recorded there.
