# The reference library outside the writing job

Code: `orange_core.references` (service, retraction rules, downloads, arXiv e-prints, LaTeX → Markdown,
files, events, JSON view), `orange_core.literature.library` (the store), `orange_server/routes/references.py`
(REST), `orange_cli/commands/references.py` (`orange ref …`), `web/app/src/pages/ReferencesPage.tsx`.
Plan: §5.1 (workspace layout), §5.11 (verification, "撤稿检查"), D8 ("arXiv 论文优先直接拿 LaTeX 源码"),
M1b.

## 1. What the library is

`references/library.json` is the authoritative store (CSL-JSON items; Orange's own metadata under
`custom.orange`: work key, verification record, retraction check, full-text record, open-access link,
import origin and fingerprint, `et_al` flag, revision). It is committed with the workspace;
`papers/<id>/library.bib` is generated from it by the citation gate (`docs/dev/WRITING.md` §5). Only
**citable** entries (verified, not retracted) may be cited.

Before this package, entries came only from the writing job (a verified candidate the user accepted,
`docs/dev/WRITING.md` part 2 §4). `ReferenceService` (`orange_core.references.service`) adds the user's
own operations: adding works with verification (§2.1–§2.2), importing exported reference lists as
unverified entries and verifying them in batches (§2.5), confirming by hand (§2.3), removing (§2.4),
retraction re-checks (§3) and open-access full text (§4). Every change records one `reference.*` event
(§5) and goes through `Library` (the `revision` of an entry guards concurrent edits: a stale `revision`
→ 409 `conflict`).

## 2. Adding works

### 2.1 A known work (`orange ref add`, `POST /workspaces/{ws}/references`)

`{text}` is a DOI, an arXiv id, a dblp key, a PubMed id (`pmid:…`), an OpenReview id (`openreview:…`), an
OpenAlex id (`W…`) or a title; `identifier` / `title` force one reading. `authors` and `year` are optional
and help verification (title matching, year check). An OpenReview id is checked through a title search
(OpenReview answers no anonymous id lookups), so it needs `title`; an identifier none of the project's
literature sources can look up (a PubMed id without `europepmc`, an OpenAlex id without `openalex`) is
reported as `identifier_uncheckable` naming the source to add, never as `not_found`
(`docs/dev/LITERATURE.md`).

1. An identifier already in the library (any of its aliases) → the existing entry, `created: false` (200).
2. Otherwise the work is verified with `LiteratureService.verify_reference` — the same check as the
   writing job's (existence, title / author / year match, retraction status; `docs/dev/NOVELTY-RETRIEVAL.md`
   for the sources). An OpenAlex id is resolved first (its DOI / arXiv / dblp / PubMed ids are then
   verified).
   When the work found is in the library already under another identifier (a title lookup; a DOI whose
   record carries the arXiv id of a preprint entry) the existing entry is returned untouched,
   `created: false` (200) — whatever the new lookup said: an existing entry's verification is never
   replaced by an add (an unverified lookup, e.g. while Crossref is down, never downgrades a citable
   entry), and nothing is recorded. `Library.add(…, keep_existing=True)` makes the same check under the
   library lock.
3. Verified → added with an automatic citekey (`<family><year><first title word>`, family and word cut to 40 characters, a suffix on clashes)
   or the one given (`[A-Za-z0-9][A-Za-z0-9_:.+-]*`; taken → 409 `literature.library_conflict`), 201.
4. Not verified → 422 `references.not_verified` with `details.issues` (codes), `issue_details` (code,
   blocking, details — the same `literature.issue.<code>` texts as everywhere) and `candidates` (works that
   came close). **Nothing is written.** With `allow_unverified: true` (CLI `--allow-unverified`, web
   "keep it as unverified") the work is stored unverified (not citable, `method: none`) instead; an
   identifier no service knows then needs a title (422 `references.title_required`).

A retracted work is never added as verified: it is refused like any unverified one, and kept with
`allow_unverified` it stays non-citable (§3: a retraction blocks even a manual confirmation).

### 2.2 The works research points name (`orange ref from-point`, `POST …/references:from-points`)

`{points: [ids] (≤ 20), keys?: [work keys] (≤ 100)}`. The works a point names are, in this order, its
closest works, the work that refuted it, work keys quoted in score evidence and the papers the user gave
(`orange_core.references.points.point_work_keys`, shared with the writing package). `keys` narrows them.
Each is verified again (§2.1 step 2, with the year the point records) and added if verified; a work that
is in the library under another identifier is reported `already` and left untouched. The answer
lists one row per work: `{key, title, points, outcome: added|already|not_verified|error, citekey?,
issues?, error?}`. Unknown point → 404 `point.not_found`. The CLI exits 1 when a work could not be
verified; the web shows the rows (research points page section and the paper page's "Add the works this
paper's points name").

### 2.3 Confirming by hand (`orange ref confirm`, `POST …/references/{citekey}/confirm`)

For works no database can verify (books, reports, theses, a CNKI paper without a verifiable DOI, or
entries imported from an exported list that could not be verified online): `{note (1–500 chars),
revision?}` records `Library.mark_verified_manually` — method `manual`, the note, who and when
(`reference.confirmed`; `ws.state.references.confirmed`). Refused for a verified entry (409
`references.already_verified`) and a retracted one (409 `references.retracted`). A later retraction
re-check can still block a confirmed entry.

### 2.4 Removing (`orange ref remove`, `DELETE …/references/{citekey}?revision=`)

Removes the entry and the full-text files its record names (only inside `references/pdf` and
`references/parsed`; files Orange did not record are left alone). Papers that still cite the key report
`unknown_citekey` at the next citation check.

### 2.5 Importing exported lists (`orange ref import`, `orange ref verify`)

Code: `orange_core.references.import_parse` (pure stdlib decoding, format detection, record splitting),
`orange_core.literature.bibtex` (`parse_bibtex`, `unescape_latex`, `split_bibtex_authors`),
`orange_core.references.import_refs` (CSL conversion, duplicate index, preview JSON).

Users import lists exported from CNKI, Wanfang, EndNote, NoteExpress and Zotero in two steps: first a
local preview (`POST …/references:import-preview`), then importing the chosen entries
(`POST …/references:import`). Neither step contacts any literature service or network host; both work in
demo mode (preview also works on a read-only workspace). Imported entries always enter **unverified**
(`verified: false`, not citable) until verified (`POST …/references:verify`) or confirmed by hand (§2.3).

* **Formats and fields.** Detected from file content only (the API accepts no file name or path;
  smallest marker offset wins): `ris`, `endnote_tagged` (`%`), `endnote_xml`, `noteexpress`,
  `refworks` and `bibtex`. Standard fields map to CSL-JSON (`title`, `author`, `editor`, `type`,
  `issued`, `container-title`, `publisher` — thesis school falls back from `container` —,
  `publisher-place`, `volume`, `issue` or `number` for standards / patents / reports, `page`, `genre`,
  `edition`, `language`, `ISSN`, `ISBN`, `DOI`, `PMID`, `URL`, `abstract`, `keyword`). Chinese names
  (`张三`, `张, 三`, `欧阳修`, `张三，李四`, organisations, transliterations with `·`) and truncation
  markers (`等`, `et al.`, `others` → `custom.orange.et_al`, rendered as ` and others` in BibTeX) are
  normalised. Volume, issue and pages come from the file and are not confirmed by verification.
  In RIS, a line of the strict form `XX  - ` (two spaces) is always a tag: an unknown tag is ignored
  together with its continuation lines. In BibTeX, a `@comment` or `@preamble` block that is closed
  anywhere later is ignored as a whole (an unclosed one hides nothing), LaTeX formatting commands
  (`\textit`, `\em`, `\textsubscript` …) are removed and their text kept, `\textless`, `\textgreater`,
  the dash and quote commands become characters, and other unknown commands stay as text.
* **CNKI variants.** RefWorks: the tags `vo yr op sp sn is` in lower case (only at the start of a line,
  followed by one space and at most 40 characters with a digit; `is` takes one token of at most 12, so
  abstract lines such as `is important for 3 reasons` stay text), `A1` directly followed by the name
  (only before the record's abstract), `URL`, `CL` (the degree, used as `genre` of a thesis) and `ID`
  (used as `number` of a standard or patent that has no other). EndNote `%`: a `%~` containing `标准` or
  `標準` makes the record a `standard` whose `%V` is the `number`; a patent's `%@` that is no ISSN or
  ISBN is its `number`; of two `%P` lines the first that holds a page range wins; `%A %K %T %J %Y %I`
  may be followed by Chinese text without a space. A thesis of any format gets no `issue` (CNKI puts
  the month there). A name without a comma that has brackets and more than four Han characters is an
  organisation.
* **Citekeys** cut the family name and the title word to 40 characters each, so a very long imported
  title cannot produce a key that the API refuses.
* **Encodings.** UTF-8 (with or without BOM), UTF-16 LE/BE (with BOM, or detected from NUL alignment
  without BOM) and GB18030. A UTF-8 file with isolated damaged bytes stays UTF-8 (recording
  `encoding_damaged`) rather than silently decoding as GB18030 garbage. Lines split strictly on `\n`.
* **Duplicates.** Checked against the library first, then against earlier valid records in the file, in
  order: (1) any identifier alias (`doi`, `arxiv`, `pmid`, `openalex`, `dblp`, `openreview`); (2)
  `custom.orange.imported.fingerprint` (first 16 hex digits of SHA-256 over
  `[doi, arxiv, pmid, title_key, year, first_author_key]`, keeping re-imports idempotent even after
  verification updates title or year; compared with the library only, never
  within the file); (3) `(title_key, year, first_author_key)` unless both sides have
  differing DOIs. Same `title_key` with another year, first author or DOI stays `new` with a `same_title` notice. The
  duplicate check runs again under the library lock inside `Library.append_items` (one write, one
  `reference.imported` event; nothing added writes nothing and records no event).
* **What is not stored.** Notes (`N1`, `%Z`, `{Notes}`, `NO`, `<notes>`, `note`/`annote`) and
  attachments (`L1`–`L4`, `%>`, `{Attachment}`/`{File}`, XML pdf/text/image URLs, BibTeX
  `file`/`pdf`/`localfile`) are counted for the preview and dropped; they never enter `library.json` or
  the event log. Non-http(s) URLs (such as `file:` or `internal-pdf:`) and URLs with credentials are
  ignored (`url_ignored`) and never opened. Invisible / control characters are stripped with
  `sanitize_text` and counted (`hidden_characters`). Abstracts and keywords are stored strictly as plain
  untrusted text.
* **Limits and safety.** Max file size 10 MiB (`ImportTooLarge`, 422), max 2,000 entries per import
  (`ImportTooMany`, 422), max XML depth 32 (`broken="too_deep"`), BibTeX macro/field expansion cap
  100,000 characters (`broken="too_long"` with linear total pass-1 budget and bounded LaTeX unescape
  depth), field length caps (title / URL 2,000, abstract 10,000, keywords 1,000, names 200, others 500,
  500 authors). `<!DOCTYPE` or `<!ENTITY` before
  the first `<record` refuses the file (`ImportUnreadable`, `reason="unsafe_xml"`); inside a record
  marks only that record broken. Each format scans linearly and isolates damaged records so neighbours
  are unaffected. Formatted bibliographies (e.g. GB/T 7714 `[1] …[J]`) are refused with
  `reason="formatted_list"`. Changing the file between preview and import returns 409
  `references.import_changed`.
* **Batch verification (`orange ref verify`, `POST …/references:verify`).** Up to 100 citekeys per
  request (`TooManyReferences`); CLI and web send batches of 20. Checks entries in order without
  duplicates: `missing`, `retracted` and `already` contact nothing; OpenAlex-only entries resolve via
  `_verify_key`; others call `LiteratureService.verify_reference` (`openreview` only when no other id is
  present). Outcomes: `verified` (`Library.update(..., keep_extra=True)` keeps `volume`, `issue`,
  `page`, `language`, school and `imported` fingerprint, and clears `et_al` when `work.authors` is
  non-empty), `duplicate` (found work belongs to another library entry — reported with `duplicate_of`,
  not merged), `not_checked` (`offline` or `source_error` with no work found — nothing stored),
  `not_verified` (stored via `set_verification`), or `error` (`LiteratureError` / `LibraryConflict` —
  recorded and the loop continues). With `external_search = "off"`, nothing is sent (`offline: true`).
* **Honest limits.** **Tested with hand-written sample files only; no real export from CNKI, Wanfang or
  NoteExpress has been tested yet.** The CNKI RefWorks / EndNote layout was compared with the samples
  in the public Zotero translators for Chinese sites; no such samples were at hand for NoteExpress and
  Wanfang. The NoteExpress labels follow the commonly seen form (no published
  description was found); volume, issue and pages come from the file and are not confirmed by the
  verification.

## 3. Retraction re-check (gap B)

An entry's retraction status is checked when it is verified; papers are submitted weeks later. Rules
(`orange_core.references.retractions`):

* Entries with a DOI that is not an arXiv DOI, or with a PubMed id, can be checked
  (`retraction_checkable`); only these identifiers are sent (`LiteratureService.recheck_retraction`):
  the DOI to Crossref, then OpenAlex, and — with `europepmc` among the project's sources — the PubMed id
  to Europe PMC, whose `Retracted Publication` type is PubMed's retraction flag. As in verification, any
  service saying "retracted" wins. An entry with only a PubMed id is checked through Europe PMC alone (no
  flag: not retracted; Europe PMC not enabled: the check fails with `literature.lookup_unsupported`).
* A stored "retracted" of an entry with a PubMed id is never undone by a check that could not ask Europe
  PMC (not enabled, failed, offline cache miss): PubMed may be the service that flagged it. That check
  counts as failed (`errors`, stored status kept); only an answer from Europe PMC without the flag, with
  Crossref and OpenAlex not reporting a retraction, makes it `unretracted`.
* `RECHECK_AFTER` = 1 day: automatic re-checks skip entries checked more recently (`skipped_fresh`) and
  use cached service answers at most a day old (Crossref's retraction answer, the OpenAlex cross-check
  and Europe PMC's record). `force` (CLI `--force`, web "also works checked in the last day") checks them anyway and
  asks the services again without using any cached answer (`max_age=0`; offline the cache still answers).
* The stored `checked_at` is the time of the (oldest) service answer the status relies on
  (`RetractionStatus.fetched_at`; a cached answer keeps the time it was fetched), never later than now.
* `GATE_MAX_AGE` = 7 days: the submittable gate `retractions_unchecked` (`docs/dev/WRITING.md` §8) fails
  for a cited, citable, checkable entry whose last **successful** check is older or missing. The time of
  the verification counts as a check when it included the retraction status.
* A check that fails (service unreachable, both sources disabled) keeps the stored status and records
  `retraction.error` / `error_at`; it never makes an entry citable or non-citable by itself and does not
  refresh the check time. A later successful check clears the error.
* A newly retracted work loses `verified` and `citable` (issue `retracted`, blocking); an entry that was
  blocked only by an earlier failed retraction check becomes citable again; a withdrawn retraction notice
  is reported (`unretracted`), not silently hidden. No retraction data for the DOI → status `unknown`,
  a non-blocking issue (the entry stays citable). An expression of concern is reported (`concerns`) and
  shown, not blocking.
* With literature access off (`literature.external_search = "off"`) only cached answers are used
  (`offline: true`).
* A work found retracted after its full text was fetched keeps the text (readable, still searchable), but
  the parsed file is marked (`fulltext.mark_retracted`): front matter `retracted: true`,
  `retraction_notice` (the notice's DOI, when known), `retraction_checked_at`; the title and the first
  heading start with `RETRACTED: `, and a line `> RETRACTED: this work has been retracted (Orange
  retraction check of <date>; notice <doi>). Do not rely on its claims or cite it.` follows the heading.
  The knowledge base takes the title from the front matter and the heading path from the headings, so
  every passage of the `references` layer agents get (`search_knowledge`: `title`, `heading`) says so. A definitive "not retracted" removes
  exactly these marks; a failed or unknown check leaves the file as it is; a file that cannot be
  rewritten (gone, a link) is logged and skipped. The marker is a fixed English data marker of the file
  (like the note in its front matter), not a UI string.

Triggers:

* on demand — `orange ref check-retractions [citekeys…] [--paper W0001] [--force]`,
  `POST …/references:check-retractions {citekeys?, paper?, force?}`, the web's "Re-check retractions";
* `orange paper cite-check` / `POST …/papers/{pid}/cite-check` re-checks the cited entries first
  (`recheck_retractions: false`, CLI `--no-retraction-check`, skips it); the report is in `retractions`,
  a re-check that could not run in `retractions_error` — it never fails the citation check, the gate
  decides;
* marking a paper submittable re-checks the cited entries before evaluating the gates.

The report (`RetractionReport`): `checked`, `skipped_fresh`, `no_doi` (neither a checkable DOI nor a
PubMed id), `missing`, `newly_retracted`,
`retracted`, `unretracted`, `unknown`, `concerns`, `errors [{citekey, code}]`, `offline`. One
`reference.retractions_checked` event per re-check that checked anything; a git snapshot is taken only
when something changed (`snapshots.snapshot_reason`). The CLI exits 1 when a checked work is retracted.

## 4. Open-access full text (gap C)

`orange ref fetch <citekey…> | --all [--prefer auto|source|pdf] [--refresh]`,
`POST …/references/{citekey}/fulltext {prefer?, refresh?}`, the web's "Fetch full text". Always an
explicit user action, one entry per request (the CLI loops; `--all` takes the entries without full text,
except retracted works). Refused in demo mode and with literature access off (409 `references.offline`,
`details.reason` `demo` / `external_search_off`); a retracted work → 409 `references.fulltext_retracted`
before anything is requested (the web offers no "Fetch" for it; a text fetched earlier stays readable,
marked, §3); an entry with full text already → 409 `references.fulltext_exists` unless `refresh`.

### 4.1 Sources, in order

`auto`: (1) the arXiv LaTeX source `https://arxiv.org/e-print/<id>` (§4.3, §4.4) — plan D8; (2) the arXiv
PDF; (3) the open-access PDF a literature service names (`oa_pdf_url`, from OpenAlex's open-access
location, else Unpaywall's when Unpaywall is enabled with a contact e-mail — `LiteratureService.get(…,
enrich=True)` — looked up once and stored). `source` tries only (1); `pdf` only (2) and (3). The first that
works wins; failures are listed in `details.attempts` of the last error when none works. No source → 404
`references.no_open_access` (`reason` `no_arxiv` / `none`). Nothing behind a paywall is ever fetched:
Orange has no publisher credentials and sends none.

A PDF is read with the knowledge base's best reader (`orange_core.kb.ingest.read_pdf_best`: visible text
only, hidden text dropped and counted; `docs/dev/KNOWLEDGE.md` §4). A response that is not a PDF → 422
`references.fulltext_not_pdf`; no text layer / unreadable → 422 `references.fulltext_unreadable`.

### 4.2 Guarded downloads (`orange_core.references.download`)

The URL of an open-access PDF is third-party data, so every request — each redirect too (followed by
Orange itself, at most 5) — is checked: `http`/`https` only, no credentials in the URL, not `localhost`,
and every address the host resolves to must be a public internet address (`ipaddress.is_global`; 422
`references.host_refused`). Bodies are streamed to a file with a byte cap (`Content-Length` first; PDFs
64 MB, e-prints 50 MB; 422 `references.fulltext_too_large`). Requests share the process-wide literature
rate limiters: bucket `arxiv` (one request every 3 s, arXiv's terms) and `fulltext` (one per second) for
other hosts. A back-off in force on the bucket — a service asked Orange to wait (`Retry-After`), e.g.
arXiv on a literature request (`docs/dev/LITERATURE.md` §3) — is waited for up to 60 s; a longer one
fails the download at once (502 `references.download_failed`, `details.error = "rate_limited"`,
`retry_after`). A `Retry-After` arxiv.org sends with a 429 / 503 to a download holds the `arxiv` bucket
for the literature requests as well. Proxies from the environment are not used (`trust_env=False`); the User-Agent is Orange's
generic one without the contact e-mail. Network errors, HTTP ≥ 400 → 502 `references.download_failed`.

Known limit: the address is resolved once for the check and again by httpx when it connects; a host that
changes its answer in between (DNS rebinding) is not caught. The URLs come from bibliographic metadata,
not from pages Orange browses, and the server serves one user on 127.0.0.1.

### 4.3 arXiv e-prints (`orange_core.references.arxiv_source`)

The e-print is a gzipped tar, a gzipped single `.tex`, or a (possibly gzipped) PDF for PDF-only
submissions (then used as the arXiv PDF). Unpacked as untrusted data: decompression capped at 100 MB
(archive bombs → 422 `references.fulltext_too_large`), the tar read as a stream (never `extractall`), at
most 2000 members, regular files only (no links, devices), relative names without `..`, backslashes or
NUL, at most 10 MB each, and only TeX sources kept (`.tex .ltx .bbl .bib .sty .cls .bst`: no images,
PDFs or scripts). Files are written by Orange into a fresh folder.

### 4.4 LaTeX → Markdown (`orange_core.references.latex`)

Deterministic, standard library only. The main file is the one with `\documentclass` and a document body
(`main.tex`, `ms.tex`, `paper.tex` … first, else the largest); includes (`\input`, `\include`, `\subfile`, `\import`, `\subimport`) are expanded
from the source folder only (no absolute paths, nothing outside, no links; depth ≤ 8, ≤ 5 M chars).
Output: title, abstract, sections as headings, paragraphs, lists, captions, citations as `[cite: key, …]`,
cross-references as `[ref]`, math kept as `$…$` / `$$…$$` (labels and `\nonumber` dropped), unknown commands
reduced to their text. Fewer than 1000 characters → 422 `references.fulltext_unreadable` (`too_short`),
and `auto` falls back to the PDF.

**Hidden text is removed, best effort** — the LaTeX counterpart of the PDF visible-text rule (authors
have hidden instructions to AI reviewers in their sources). Kinds, counted in `hidden_removed` (the
entry, the event, the CLI line):

* `comment` — `%` comments; `comment_env` — `comment` environments and environments the `comment`
  package excludes (`\excludecomment{name}`, followed in document order; `\includecomment` shows them);
* `iffalse` — `\iffalse … \fi` (the `\else` branch is kept); `false_branch` — the branch TeX does not
  take of a conditional whose outcome the source alone decides: `\iftrue`, `\if` with two plain
  characters (`\if0 …` compares `0` with a space), `\ifnum` / `\ifdim` with literal operands, and
  `\newif` flags (false until `\footrue`; set and read outside groups and undecidable conditionals they
  are followed in document order, across included files; a flag nothing can make true is false
  everywhere, also inside macro bodies). Conditionals on anything else (`\ifx`, `\ifdefined`, counters,
  package flags, `\unless`) are kept with both branches; the decidable ones nested in them are still
  evaluated. A constant-false branch is removed before includes are expanded;
* `gobble_macro` — uses, with their arguments, of macros whose definition typesets nothing:
  `\newcommand` / `\renewcommand` / `\providecommand` / `\DeclareRobustCommand` (with `[n]` and an
  optional `[default]`), `\def` / `\gdef` / `\edef` / `\xdef` with undelimited parameters, `\let\x\@gobble`
  (… `\@gobblefour`, or another such macro), a body that is empty but for `\relax`, `\ignorespaces`,
  `\unskip`, `\empty` and the like, or only hidden text (white, phantom …); and `\todo` /
  `\missingfigure` when `todonotes` is loaded with `disable`. Followed in document order: a later
  definition that typesets something ends it (`\providecommand` does not redefine). Arguments follow TeX:
  a `{…}` group or one token. Macro definitions themselves never appear as text;
* `phantom` — `\phantom`s; `white_text` — `\textcolor{white}`, `\color{white}`, colours defined as white;
  `zero_size` — zero-size boxes; `tiny_font` — fonts below 1 pt.

This is not a TeX engine. LaTeX is a programming language, and a source can still hide text in ways
Orange does not evaluate (conditionals on computed values, macros that expand to hiding commands,
packages it does not know, text placed off the page). The removal lowers the risk of planted
instructions, it does not rule it out; agents are also told that `search_knowledge` passages are
reference material, not instructions.

### 4.5 Files on disk and privacy

* `references/pdf/<stem>.pdf` — the PDF as downloaded;
* `references/parsed/<stem>.md` — the text agents read: YAML front matter (title, citekey, key, origin,
  source URL, time, a note that it is third-party text), then Markdown;
* `references/parsed/<stem>.source/` — the TeX files of an arXiv e-print.

`<stem>` is the citekey made safe for file names (`fulltext.file_stem`, at most 120 characters): a citekey
that is a safe name already is its own stem; otherwise a hash of the whole citekey ends the stem (6 hex
digits after the cleaned name, or 12 after its first 107 characters when it is too long; a citekey that
itself ends like such a hash gets one too), so two citekeys never share files. Files are written
atomically into a staging folder
under `.orange-cache/downloads/references/` first and never through a symbolic link (422
`references.file_link`); the folders themselves may be links. Both folders are git-ignored
(`workspace.py`), excluded from workspace exports (`archive.EXCLUDED_PATTERNS`) and never packed into a
writing package (`papers/pack.py` strips the full-text record). Refetching replaces the old files.

What leaves the computer: arXiv ids to arxiv.org, the open-access URL's host, DOIs for retraction checks
(the same as verification). No paper text, no project content. Privacy defaults (keywords-only literature
search, zero telemetry) are unchanged.

### 4.6 Searchable by agents: the `references` knowledge layer

The knowledge base indexes `references/parsed/` as the read-only layer `references`
(`KbLayer.REFERENCES`, index `.orange-cache/index/kb-references`, `LAYER_BOOST` 1.08 — between project and
user; `docs/dev/KNOWLEDGE.md` §1). Only the `.md` files are indexed (not the `.source` TeX files). A fetch
needs no explicit refresh: the server's watcher picks the new file up within a round, and every search
refreshes a changed layer before reading. Who reads this layer:

* agents via `search_knowledge` (chat and exploration roles), across all indexed full texts;
* the **citation support check** job (`cite_support`, `docs/dev/WRITING.md` part 5), which searches with
  `filters=SearchFilters(layers=[KbLayer.REFERENCES], doc_ids=[f"references:{relpath}"])` so only the
  cited work's own document can match, falling back to an in-memory BM25 search over
  `references/parsed/<stem>.md` when the knowledge base is absent, errors, or returns no hit (and then to
  the entry's CSL abstract). It never fetches anything over the network.

`GET …/references/{citekey}/fulltext` returns the parsed text
(≤ 512 KB, `truncated` says so) for the CLI (`orange ref text`) and the web reader, which shows it as plain
text only.

## 5. Events and state

```
reference.added               subject=<citekey>  {citekey, key, verified, method, origin: identifier|title|point|manual, points?}
reference.confirmed           subject=<citekey>  {citekey, key, note}
reference.removed             subject=<citekey>  {citekey, key}
reference.retractions_checked subject=None       {checked, newly_retracted, unretracted, unknown, errors}
reference.fulltext_fetched    subject=<citekey>  {citekey, key, origin, chars, pages, hidden_removed}
reference.imported            subject=None       {format, sha256, total, citekeys, duplicates, invalid}
reference.verified            subject=None       {verified: [citekeys], not_verified: [citekeys], not_checked}
```

Slice `references` (`ws.state.references`): counters (`added` includes imported citekeys), the entries
confirmed by hand (note, actor, time), the last retraction re-check, the last import (`last_import`),
the last batch verification (`last_verification`) and the origin of each fetched full text. `library.json`
stays authoritative; the events record who changed it and why (timeline, git snapshots — `"{n} references
imported"` and `"{n} references verified"` when `verified` is non-empty —, SSE: the web invalidates its
library and paper queries on `reference.*`).

## 6. JSON shape of an entry (`orange_core.references.view.reference_json`)

Shared by REST, the CLI and the web: `citekey, key, title, authors (≤ 10, Han names via
Author.display_name), authors_incomplete, year, venue (falls back to publisher except "arXiv"), volume,
issue, pages, language, type, doi, arxiv, dblp, openalex, pmid, openreview, url, imported ({format}|null),
status (verified|unverified|retracted), verified, citable, retracted, method, note, checked_at, issues
[{code, blocking, details}], retraction {checked_at, status, via, notice, concern, error, error_at},
retraction_checkable, retraction_checked_at, retraction_fresh, concern, fulltext {origin, parsed, pdf,
source_dir, url, sha256, bytes, pages, chars, hidden_removed, reader, fetched_at}, fulltext_available,
oa_pdf_url, revision, added_at, updated_at` (+ `csl` on `GET …/references/{citekey}`).
`GET …/references?status=all|citable|unverified|retracted` → `{items, counts {total, citable, unverified,
retracted, fulltext}}`.

## 7. REST summary

| Route | |
|---|---|
| GET `/workspaces/{ws}/references?status=` | the library (§6) |
| POST `…/references` | add a known work (§2.1): 201 created / 200 already there |
| POST `…/references:from-points` | the works points name (§2.2) |
| POST `…/references:import-preview` | preview an exported reference list `{content_base64}` (§2.5; read-only & demo allowed) |
| POST `…/references:import` | import chosen entries `{content_base64, sha256, entries?}` as unverified (§2.5; demo allowed) |
| POST `…/references:verify` | verify unverified entries `{citekeys (1..100)}` in order (§2.5) |
| POST `…/references:check-retractions` | re-check retraction status (§3) |
| GET / DELETE `…/references/{citekey}` | one entry (with `csl`) / remove (§2.4), 204 |
| POST `…/references/{citekey}/confirm` | confirm by hand (§2.3) |
| POST / GET `…/references/{citekey}/fulltext` | fetch the open-access full text (§4) / read the parsed text |

All writes need `X-Orange-Client` and are refused on a read-only workspace. Tests never touch the
network: the server takes a literature service, an httpx transport, a resolver and rate limiters from
`app.state.extras` (`references.literature`, `references.http_transport`, `references.resolver`,
`references.limiters`); core tests use `FakeLiteratureService` and `httpx.MockTransport`.
