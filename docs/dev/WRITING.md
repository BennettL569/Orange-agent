# Paper writing, part 1: data model, files, gates, build security

Plan references: §5.1 (`papers/`, `references/`, file authority), §5.10 (evidence ledger,
`orange-values.tex`, `orange lint-numbers`), §5.11 (writing flow, citation gate, figures, AI-use
ledger), §5.12 (review loop), §5.13 (`paper_language`), §5.14 (provenance eval), §5.17 (security
baseline), D10 (LaTeX first, TeX engine order), D11b (M1 reviewers), D11c (AI-use disclosure; Orange
and LLMs are never authors; no generated research images).

## 0. Scope

This part is the **deterministic** writing infrastructure: no language model is called anywhere in
it. Part 2 (after it) is the durable writing job that drafts papers on top of it; part 3 (at the end
of this file) is the review stage: the pre-submission self-check, revisions and the review of someone
else's manuscript. Paper projects, `paper.toml`, the `papers` slice and its state machine, `orange-values.tex` from
the ledger, `lint-numbers`, the citation gate, templates, the LaTeX sanitizer, the safe TeX build,
the AI-use ledger with the disclosure statement, figure provenance, the submittable gates, REST
routes and CLI commands. The durable writing job (outline → sections → build-and-fix loop, B2) and
the reviewers (D11b) build on the service methods `propose_outline`, `write_section` (with an
optional AI-use entry), `record_ai_use`, `start_review` and `finish_review` (§2).

User decision (2026-11): **no experiment executor**. Papers draw numbers only from the evidence
ledger (runs imported with `orange run import`, `docs/dev/COMPUTE.md`), and paper types without
experiments (survey, theory, position) are first-class. The citation gate is the same for every type.

```
orange_core.papers
  .model      PaperToml (paper.toml), PaperAuthor, ValueFormat, Paper (projected), ai_author_reason
  .states     PaperStatus, PaperAction, plan_transition (pure)
  .events     slice "papers"
  .service    PaperService: create, read_toml (+ sync), values, lint_numbers, cite_check, build, export_word,
              gates, mark, propose_outline, write_section, record_ai_use, start_review, finish_review,
              detail, pdf_path, word_report, word_bytes; read-only views for clients: sections,
              section_source, ai_use_view, build_log; save_outline (the user's edit before confirming)
  .scaffold   new paper files (paper.toml, outline.md, sections) in the paper's language
  .values     orange-values.tex / values.json
  .lint       lint-numbers
  .cite       citation gate, [@key] conversion, library.bib
  .texscan    TeX source scanner: control words, comments / verbatim text / URL arguments, code view
  .sanitize   LaTeX source sanitizer (strict mode for sections, template mode for templates)
  .templates  template discovery (project / user / built-in), bibliography fallbacks
  .templatefiles  a publisher's zip, folder or upload, read without unpacking it (§5a)
  .templatemap    the publisher's sample paper → main.tex with Orange's markers; pure (§5a)
  .templatestore  official templates of the user: add, try, replace, remove (§5a)
  .figures    figure provenance (.provenance.json)
  .aiuse      ai-use.jsonl, disclosure statement
  .build      prepare → materialize → compile; main.tex rendering
  .wordtex    pure LaTeX flattening and Word rewrites with a source line map
  .worddoc    stdlib DOCX style patching, validation, text and coverage checks
  .word       pandoc discovery, figure conversion, CSL options, sandboxed export and report
  .word_filter.lua  Orange's own Lua filter (media bag, references, citation script, CJK joins)
  .wordlook   how wide LaTeX prints each picture, which parts stand side by side, the rules in a table
  .wordfinish the finished DOCX: picture sizes, rows of parts, tables, braces, ends of proofs
  .cjk        CJK characters in an English paper: when to load CJKutf8, the preamble, the files it needs
  .engine     TeX engine discovery (D10 order), argv, environment, limits, run
  .recorder   the recorder check: what TeX, BibTeX / biber and xdvipdfmx read and wrote, every pass
              (._texpass runs each pass and keeps its record), the XDV check
  .texlog     .log / .blg parsing
content/templates/article-en, article-zh-cn       built-in templates (Apache-2.0, written for Orange)
orange_server.routes.papers                       REST
orange_cli.commands.papers                        orange paper new|list|show|values|lint-numbers|
                                                  cite-check|build|export-word|mark, orange lint-numbers
orange_cli.commands.templates                     orange template add|list|update|remove
```

## 1. Files and file authority

```
papers/W0001-neurips/          <ID>-<venue slug> (venue/neurips → neurips); papers/<ID>/ without a venue
  paper.toml                   manifest                                   user-editable (validated on every read)
  outline.md                   outline (confirmed by the user)            user-editable
  sections/<name>.tex          section text                               user-editable
  figures/<file>               figures, each with <file>.provenance.json  produced by code (§7)
  ai-use.jsonl                 AI-use ledger                              append-only, written by Orange
  main.tex                     from the template                          GENERATED (header)
  orange-values.tex            ledger values                              GENERATED (header)
  values.json                  the same values for tools                  GENERATED ("generated_by")
  library.bib                  exactly the cited verified entries         GENERATED (header)
  disclosure.tex               AI-use statement macros                    GENERATED (header)
  submission/ai-disclosure.txt plain statement for forms / cover letters  GENERATED (plain text to paste)
  reviews/round-<N>/           one pre-submission self-check round (part 3) written by Orange (review.json,
                               review.md, visible-text.txt, hidden-text.json, response.json / .md)
  reports/<job>.md             reports of the writing and review jobs     written by Orange
  build/                       build folder, rebuilt from scratch          git-ignored (papers/*/build/)
  export/<ID>.docx             one-way Word export                         written by Orange, git-ignored
  export/word-report.json      its complete result and diagnostics         written by Orange, git-ignored
```

Generated files are rewritten whenever Orange regenerates them and only when their content changed
(the plan's rule: hand edits of generated files are overwritten). `papers/*/build/` and `papers/*/export/` are in the
default `.gitignore` of new workspaces and are added to older ones when a paper is created or exported.

**Links in the paper folder** (`papers/files.py`). A paper folder may come from someone else — a
cloned or shared repository keeps symbolic links — so `outline.md` could be a link to
`~/.ssh/id_ed25519` and `sections/introduction.tex` one to `~/.orange/server.json`. Orange never reads
through, writes through or replaces such a link: every read of a paper file whose text goes to a model
or a client (`outline.md` and `outline.json` in the writing job, the outline view and save, the
confirmation; the section files the section writer, the compile fixer and the reviser are shown; the
section view; the files of a review round — `review.json`, `response.json`, `response.partial.json`
and the Markdown —; the TeX sources the build reads, §6; `ai-use.jsonl`) goes through
`files.read_text` / `read_bytes`, and every write Orange makes in the folder (`outline.md`, sections,
`orange-values.tex`, `values.json`, `library.bib`, `main.tex`, `disclosure.tex`,
`submission/ai-disclosure.txt`, `outline.json`, `claims.json`, the files of a review round under
`reviews/round-<N>/`, the job reports `reports/<job>.md`) through `files.write_text`; the AI-use
ledger is appended to with `files.append_line`. A file that is a link — even one to another file of
the paper — or whose real path lies outside the paper folder (a linked `sections/` or `submission/`)
is refused with `papers.file_link` (422, `details.file`: the paper-relative path, `details.reason =
link`); the last component is opened with `O_NOFOLLOW | O_NONBLOCK` and only a regular file is read.
A write goes to a temporary file created with `O_CREAT | O_EXCL` under a random name in the target
folder (`tempfile.mkstemp`; the old fixed `.<name>.tmp` let a planted link of that name redirect the
write to any file), is flushed and `fsync`-ed (a crash leaves the old file or the new one, never an
empty one: the durability the review stage's writer had) and is moved into place with `os.replace`; no
folder is created and nothing removed outside the paper folder. `append_line` opens `ai-use.jsonl`
with `O_NOFOLLOW` (a link is never appended to), only appends to a regular file, adds the newline a
crashed writer left out and `fsync`s the line.

**Folders Orange makes** (`files.check_folder`). `reviews/`, `reviews/round-<N>/` and `reports/` hold
only Orange's generated files, so a link there is refused wherever it points — outside the workspace
or to another folder of the paper — and so is a folder below one (`papers.file_link`, `details.file`
the linked folder): the review job's round files, its record of an interrupted revision and its
response, and the reports of the writing and the review job are never written through it, and the
review rounds are never read through it — a linked `reviews/` has no rounds for the views
(`review_rounds`, `review_round` → `papers.review_not_found`) or the job, a linked `round-<N>/`,
`review.json` or `response.json` is no round or no response, a linked `response.partial.json` or
section file is not reused when an interrupted revision resumes. (A linked folder that stays inside the
paper is followed by `files.write_text` / `read_text` elsewhere, e.g. `sections/` → `chapters/`; it
is never one of these.) The external review writes its results folder with the same rules, the folder
being its own root; its modes are set on regular files only (a link put there is skipped, its target's
mode never changed).

**Before a job exists.** The writing job checks `outline.md`, the sections it will write, `reports/`
and `ai-use.jsonl` (`check_writable`); the review job `reviews/`, `reports/` and `ai-use.jsonl`
(`check_reviewable`) — the server runs both checks before it creates the job, and the jobs again as
their first step. A link planted later is refused by the read or write it would redirect, so the job
fails (`papers.file_link`) before the content could reach a model or a generated file could go
through it. A linked `ai-use.jsonl` is refused by the ledger view and the build too (`papers.file_link`,
nothing written; a statement built from another file, or from nothing, would misreport the AI use);
the paper's detail is still shown, with `ai_use_entries: 0` and `ai_use_error`. The build's sanitizer
refuses a linked section or `\input` file the same way (`file_link`, §6); the recorder check (§6) is
unchanged.

Not covered (open): `paper.toml` is read by the TOML reader, which follows a link (its content is
validated as `PaperToml`, unknown keys refused, and only its fields are used); `GET …/jobs/{id}/report`
reads the report by workspace containment (`resolve_inside`), so a report file replaced by a link to
another workspace file after the job wrote it is followed; a folder swapped for a link between the check
and the write (a race with a process on this computer, not a link from a repository) is not caught: the
writes do not use `openat`. The writing pack's default folder `papers/packs/` follows a linked `papers/`
on purpose (a workspace whose papers live on another disk; `test_pack_into_a_linked_papers_folder`): a
package is a new file or folder under a fresh name and never overwrites (`WRITING-PACK.md` §4).

**Ids.** Display ids with their own prefix, default `W` (`W0001`), allocated by the foundation
counters from `paper.created`. A paper may use another prefix (`--prefix TH` → `TH0001`): 1–3
upper-case letters that no other entity kind uses (not `P Q A J X E R`). `w1`, `W1` and `W0001` are
the same paper.

**`paper.toml`** (`PaperToml`, `schema_version = 1`, unknown keys are refused so typos are caught):

| Key | Meaning |
|---|---|
| `id`, `title` | paper id (must match the folder's paper), title |
| `type` | `empirical` \| `survey` \| `theory` \| `position` (decides the default sections) |
| `paper_language` | `en` \| `zh-CN` (`zh`, `zh_CN`, `zh-Hans` normalize to `zh-CN`); default: the project's `locale.paper_language` |
| `venue` | target venue or tier profile id (its `ai_policy` decides the disclosure; its `template` may name a template id) |
| `template` | template id (resolved at creation: explicit, else an official template of the venue for the language (§6b), else `article-en` / `article-zh-cn`) |
| `points`, `experiments`, `runs` | research points, experiments and runs the paper uses (§3) |
| `authors` | `[{name, affiliation?, email?, orcid?, corresponding?}]` — humans only (below) |
| `keywords`, `sections`, `appendix` | keywords; section names in reading order (`sections/<name>.tex`; `abstract` goes into the abstract, `acknowledgements` before the references); appendix sections |
| `[values."<key>"]` | `precision`, `unit`, `scale` of one value key (§3) |
| `[review] max_rounds` | review rounds of one review job: the revise → re-review loop stops after this many (default 2; `orange paper review --rounds` overrides it per job; part 3) |
| `[review] panel` | `true`: self-check rounds use the review panel and area chair (default `false`; `--panel` / `--no-panel` override it per job; part 3 §5a) |
| `[format] page_limit`, `page_limit_counts` | the page limit of this paper, 1 to 1000, which goes before the one in the venue's profile, and what it counts: `main_text` (default), `with_references`, `all` (§6b). Left out of new papers; a version of Orange before this key refuses a `paper.toml` that has it |
| `[format] short_title` | the title for the page head, at most 100 characters; printed only where the template has a place for one (§5a) |
| `[format] names` | the author names in the PDF: `print`, `omit`, or `auto` (the same as no key: left out when the venue's profile says that it reviews blind; §6c) |
| `[disclosure] statement` | the authors' own AI-use statement (plain text, typeset as written; §7) |
| `[disclosure] ai_text_rewritten_on` | optional date (`YYYY-MM-DD`) on which the authors confirm they had rewritten all model-written text (clears `ai_text_prohibited` when not in the future and no section entry is dated after it; a date later than today in both local time and UTC fails `ai_text_rewrite_future` without making `paper.toml` invalid; never set by Orange; stripped from `paper.toml` when computing `sources_sha256` so recording it does not make a finished review outdated — including the dotted key, an empty `[disclosure]` table with or without a trailing comment, and the inline table form `disclosure = { ... }` whether empty, date-only, or alongside `statement`, while masking multi-line TOML strings `"""..."""` / `'''...'''` first — skipping comments and single-line strings — so matching lines inside multi-line strings are preserved and the hashed bytes of files without multi-line strings or these forms stay unchanged; §8) |

`read_toml` validates on every operation (`papers.config_invalid` with `details.errors`); when the
file's SHA-256 differs from the last recorded one, a `paper.updated` event records the changed keys
(including `disclosure.ai_text_rewritten_on` with its date value, `disclosure.statement`,
`review.*`, `format.*`, `keywords`, `sections`, `appendix`, `values`, and `authors` without storing author
names; older events without the extra fields still replay, and a setting that such a paper's events
never recorded is not named at the next change, except the rewrite date). Marking a paper `submittable` records
any unsynced `paper.toml` change as `paper.updated` immediately before `paper.status_changed`
(checking `expected_revision` against the revision the caller saw first). GET routes read without
recording: `PaperService.detail` and `PaperService.list` (so `GET …/papers`, `GET …/papers/{id}` and
`orange paper list`) overlay the settings that come from `paper.toml` (`title`, `type`,
`paper_language`, `venue`, `template`, `points`, `experiments`, `runs`, `keywords`, `sections`,
`appendix`, `authors` count via `pevents.metadata_data(toml)`) from the file on disk when it can be
read and is valid, falling back to the recorded values if the file is broken (never failing the list
because of one broken paper); `status`, `history`, `revision` and `toml_sha256` stay as recorded.
`detail` also gives `toml_file_sha256`, of the file as it is now.

**Changing a setting** (`tomledit.set_value`). Orange changes `paper.toml` and a user's `template.toml` one key
at a time and keeps every other byte: comments, order, line ends. A key that is there gets a new value (its
comment stays), a new one goes to the end of its table, `None` removes the key with its line. The result must
parse to exactly the same data but for that key; a file where that fails (a table written in one line,
`format = {…}`, a key given twice) is refused with `papers.toml_not_editable` and stays as it is.

**Authors.** Orange and language models can never be authors (D11c). `ai_author_reason` refuses
model references (`anthropic:claude-…`), names of AI systems as a whole name (`Orange`, `ChatGPT`,
`Claude`, `Gemini`, `通义千问`, `豆包` …), names containing AI words (`AI`, `LLM`, `agent`,
`assistant`, `bot`, `model`, `大模型`, `助手` …), "Orange" together with such a word, a model family
followed by a tier or product word (`Claude Sonnet`, `Gemini Pro`, `Qwen Max`, `Mistral Large`,
`Llama Team`, `Grok Beta` …), and names with digits (`GPT-4o`, `Qwen2.5`). People whose names merely
contain a model's word pass (`Claude Shannon`, `Hannah Orange`, `Max Claude` — the tier word comes
first). Enforced at creation (`papers.ai_author_forbidden`, 422) and on every
read of `paper.toml`. Author data stays on this computer: it is typeset into the PDF, never sent.

## 2. Slice `papers` and the state machine

| Event | Data |
|---|---|
| `paper.created` | `display_id, dir, title, type, paper_language, venue, template, points, experiments, runs, authors (count), toml_sha256` |
| `paper.updated` | the same metadata + `changed`, `toml_sha256`; the metadata has `format` (`page_limit`, `page_limit_counts`, `short_title`, `names`) only when it is set |
| `paper.outline_proposed` / `paper.outline_confirmed` | `sha256` of `outline.md` |
| `paper.section_written` | `section, sha256`; from the writing job also `job_id`, `needed_references` (`[{description, reason}]`) |
| `paper.built` | `ok, stage, engine, program, template, bibliography, errors, warnings, pages, pdf, pdf_sha256, sources_sha256, duration_ms, undefined_citations, undefined_references, issues` (the first 20 errors, then the first 20 warnings: `{severity, stage, code, file?, line?, column?, key?, token?, detail?, message?}`, text fields shortened; `errors` / `warnings` stay the full counts; projected as `last_build.issues`); `template_sha256` of the template's files; `format?` of a successful build: facts about its PDF (§6a), without a word of the paper |
| `paper.word_exported` | `ok, stage, file, sha256, bytes, pandoc_version, csl, reference_doc, figure_converter, sources_sha256, equations, figures, tables, cited, layout_ignored, timed_out, duration_ms, errors, warnings, issues` (errors / warnings are counts; the first 20 of each in `issues`; custom CSL / reference paths are recorded only as `custom`) |
| `paper.linted` / `paper.cite_checked` | summary counts (recorded only when they differ from the last one) |
| `paper.review_started` | `round, job_id?` (part 3) |
| `paper.reviewed` | `round, job_id?`, and either `aborted: true` (the job stopped while reviewing) or `blockers, majors, minors, open_blockers, dropped, downgraded, hidden_pieces, sources_sha256, pdf_sha256, path`; a panel round adds `panel` (number of reviewers), `disputed` (blocker ids), `set_aside` (count) |
| `paper.review_accepted` | `round, items, reason` — the user accepts open blockers of the latest round; round `0` before any round: the self-check is waived; with `cause: "format_changed"` Orange (actor system) says that the round still stands after a new template or page limit (§6b) |
| `paper.format_accepted` | `gate, reason`, and for `names_printed` the `venue` and the setting `names` it is accepted for, for `not_anonymous` the `places` (hashes) and how many `more` the build only counted — the user accepts an open gate about the author names (§6c). Projected as `Paper.format_accepted[gate]`; the timeline has the number of places |
| `paper.ai_use_recorded` | `entry_id, target, ref, action, model` |
| `paper.status_changed` | `from, to, action, status_before?, status_before_cancel?, sources_sha256?, reason?` |

Every event except `paper.ai_use_recorded` also appends an entry to `Paper.history`, the paper's
timeline (`{seq, ts, type, actor: {kind, id}, data}`, `type` without `paper.`, `data` a small summary
per type: status changes `from, to, action, reason?`; builds `ok, stage, errors, warnings, pages`;
sections `section, job_id?`; Word exports `ok, stage, errors, warnings, csl`; review rounds
`round, blockers, majors, minors, aborted?` …), capped at the
newest 300 entries (`HISTORY_KEPT`; the event log keeps everything). It is a pure function of the log,
like the rest of the slice.

Status changes come only from `paper.status_changed`, planned by `plan_transition` (pure, exhaustively
tested in `test_paper_states.py`):

```
draft | outline_pending | outline_confirmed --propose_outline--> outline_pending
draft | outline_pending      --confirm_outline-->  outline_confirmed   (user only; outline.md neither empty nor the scaffold)
outline_confirmed | drafting | built --write_section--> drafting
revising | submittable       --write_section-->    revising
outline_confirmed | drafting | built --build (ok)-> built
draft | outline_pending | reviewing | revising | submittable --build--> unchanged
built | revising             --start_review-->     reviewing   (rounds left in the job: part 3)
reviewing                    --finish_review-->    revising
built | revising             --mark_submittable--> submittable (every gate of §8 passes)
submittable                  --reopen-->           revising
<active>                     --cancel-->           cancelled   (status_before kept)
cancelled                    --resume-->           status_before
<any but archived>           --archive-->          archived    (status_before kept)
archived                     --restore-->          status_before
```

User actions (`POST …/papers/{pid}/mark`, `orange paper mark`): `confirm_outline`,
`mark_submittable`, `reopen`, `cancel`, `resume`, `archive`, `restore`. The others belong to the
writing job and the reviewers. When every gate passes and the status does not allow `mark_submittable` yet, the refusal says what comes first (reason
`outline_first` or `build_first`), and so does the checklist of the paper's page. A cancelled or archived paper cannot be built or written.
`confirm_outline` refuses an empty `outline.md` and the untouched scaffold of `create` (reason
`no_outline`): confirming the scaffold would let the writing job skip the outliner and draft every
section from empty plans. The scaffold is recognised by comparing the file with `scaffold.outline_md`
of the current `paper.toml` (line ends and surrounding blank lines ignored); a scaffold whose
`paper.toml` changed since (another title, other sections) is no longer recognised.
`PaperService.outline_view` reports `scaffold` and, for a cancelled or archived paper, `confirmed`
from the status it had before (`status_before`, `status_before_cancel`).

Archiving a cancelled paper keeps the status before the cancellation (`status_before_cancel`), so
`cancel` → `archive` → `restore` → `resume` returns to it (`restore` puts it into the event's
`status_before`). `mark_submittable` records `sources_sha256` of the sources that passed the gates
(`Paper.submitted_sources_sha256`); a build of a submittable paper whose sources differ records
`submittable → revising` (action `reopen`, reason `sources_changed`, actor system), as does one with other
template files than the build before it (`template_sha256`), and
`detail()` / `orange paper show` list the gates a submittable paper fails now (`failing_gates`). Snapshot
triggers (`snapshots.py`): `paper.created`, a successful `paper.built`, `paper.status_changed`.

## 3. `orange-values.tex`

**Which ledger entries.** Runs *linked* to the paper — runs of its `points`, of its `experiments`,
and runs listed in `runs` — and of those: runs marked `for_paper`; an unmarked run only when
`paper.toml` lists it in `runs` (the author chose it explicitly); a **void run never**, even when
listed (a void run cannot be listed at creation: `run.not_citable`). Entries of imports that never
committed are ignored (`ExperimentService.ledger`). `values.json` lists the excluded runs with the
reason (`void`, `not_marked`, `not_found`); the build warns about listed void / unknown runs.

**Keys** are stable and TeX-safe (`[A-Za-z0-9.-]`): `<run>.<metric>[.<split>][.s<seed>]`, e.g.
`R0003.bleu.test.s7`. Metric and split are slugged (lower-case `a-z0-9` runs joined by `-`; a name
without such characters, e.g. Chinese, becomes `m` + 8 hex digits of its SHA-256). Entries of one run
that slug to the same key get `-2`, `-3` … in ledger order; the ledger is append-only, so a key never
moves to another entry (`test_keys_stay_stable_when_the_ledger_grows`).

**Formatting is stored with the key** in `paper.toml` `[values."<key>"]`: `precision` (decimal
places), `unit` (`""` hides the ledger unit), `scale` (e.g. `100` with unit `%`). Defaults: integers
as integers; other values rounded half-even to at most 4 decimals with trailing zeros dropped; values
below 0.001 in scientific notation with 3 significant digits; negative numbers with a math minus; `%`
directly after the number, other units after a thin space.

**Macros.** `\ov{key}` prints number and unit, `\ovn{key}` the number only; both are robust and stop
the build with `Package orange-values Error: Unknown value key` (with `-halt-on-error`), parsed as
`unknown_value_key`. The build checks the keys statically first (stage `prepare`, with file and
line). `\orangeraw{…}` prints numbers the author asserts by hand; `lint-numbers` lists them.
`\newcommand` first: a class or package that already defines one of these names stops the build.
Both files are a pure function of the ledger, the marks and `paper.toml`; regenerating without a
change writes nothing.

## 4. `lint-numbers`

Scans the body — every section file and every `.tex` file it `\input`s, exactly the texts the
sanitizer checked — with comments stripped (a `%` inside `\verb`, a verbatim environment or a URL
argument is no comment, as for TeX: `texscan.strip_comments`), and reports every number not written
as `\ov{}` / `\ovn{}`, with file, line, column, the number, the context (`text`, `math`, `listing`)
and a suggestion (a key whose value prints as that number, if any). Non-zero exit in the CLI; the
`lint_numbers` gate blocks `submittable`. Every build runs it before the compile (plan §5.10) and
reports the findings as `unsourced_number` warnings (stage `prepare`, with file, line, column, the
number as `token`, the suggestion as `key`, the context as `detail`); they do not stop a build.

Never scanned: arguments of `\ov`, `\ovn`, `\orangeraw` (listed as `raw`), `[@…]` citations (the
gate allows only a page or part as locator, §5), `\ref`-family and `\label`, link targets that look
like URLs (`\url`, `\nolinkurl`, `\path`, the target of `\href`: a scheme, `www.` or `#`; anything
else there is printed text and scanned), `\input` / `\include` / `\includegraphics` (with options),
`\todo`, the counter name of `\setcounter` / `\addtocounter`, the name and argument count of
`\newcommand` & co., macro parameters (`#1`, `##2`), layout arguments (`\hspace`, `\vspace`,
`\setlength`, `\resizebox`, `\scalebox`, `\rule`, `\multicolumn` / `\multirow` spans, `\cmidrule` /
`\cline` ranges, `\\[…]`, colour specifications, `\renewcommand{\arraystretch}{…}`), column
specifications of `tabular` / `array`, float placements, dimensions after spacing commands and length
registers (`\kern2pt`, `\parindent=0pt`), penalties, the `comment` environment.

Scanned because they are printed: `\item[…]` labels, the value of `\setcounter` / `\addtocounter`
(a typed number becomes `\theacc`), the default value of an optional argument (`\newcommand\x[1][95.3]`),
the optional arguments of `\footnote` / `\footnotemark` / `\footnotetext`, and `\tag{…}`, where
integers are exempt (equation numbers) and every other number is reported.

**Text mode** exemptions: years (four digits 1900–2099; also `1990s`, `2019年`); hand-typed
cross-references right after Section / Sec. / § / Chapter / Appendix / Figure / Fig. / Table / Tab. /
Equation / Eq. / Algorithm / Line / Theorem / Lemma / Corollary / Proposition / Definition / Remark /
Example / Assumption / Step / Part / Item / Listing / Case / Stage / Phase / Row / Column / Page (and
plurals, lower case) — the word must start a word: "baseline 72.4", "notable 12.3", "online 95.2"
are reported —, 图 / 表 / 式 / 公式 / 定理 / 引理 / 推论 / 命题 / 定义 / 算法 / 附录 / 步骤 / 章 / 节 —
a one-character word must not end a compound: after another CJK character only 如 见 由 从 在 于 和 与
及 或 、 参 据 按 依 照 至 附 子 即 详 另 同 各 该 此 其 对 比 自 may precede it, so "代表 95.3" and "方式 7" are
reported —, ordinals after 第 (a number with a thousands separator is never a reference). Further
numbers of the same list are exempt only when they are plain integers joined by `,` `and` `or` `&`
`--` `–` `-` `to` `、` `，` `和` `与` `及` `至` `或`, and after a comma only when the reference word is
plural or the number is followed by a list continuation (another joiner, `)`, `.`, `;`, `:`, the end,
所示, 中): `Sections 3 and 4`, `Figures 2, 3`, `Figure 3, 4 and 5`, `图 2、3` pass; "Table 2, 81.3 of
the samples", "In Figure 3, 72 percent" and "Sections 2.1 and 2.2" (dotted numbers never continue a
list; write `\ref`) are reported;
names (a number glued to a preceding Latin letter — `ResNet50`, `F1`, `L2` —, joined to a word by a
hyphen — `GPT-4`, `COVID-19` —, ordinal or dimension suffixes `1st`, `3D`); enumeration labels
`(1)`…`(20)`. Everything else is reported, also numbers glued to a unit or factor (`10x`, `5k`,
`3GB`), percentages, hand-typed numeric citations (`[12]`) and numbers in code listings
(`verbatim`, `lstlisting`, `minted`, `\verb`).

**Math mode** (`$…$`, `$$…$$`, `\(…\)`, `\[…\]`, `equation`, `align`, `gather`, `multline`, `flalign`,
`alignat`, `eqnarray`, `math`, `displaymath`; `\ensuremath{}`) closes the loophole of results typed
as formulas: only **integers 0–10** and **integers inside sub- and superscripts** (`x_{12}`, `2^{16}`,
`10^{-3}`) are exempt; every decimal and every larger integer is reported (`$\gamma = 0.99$` →
`\orangeraw{0.99}` or a ledger value). `\text{…}` / `\mbox{…}` inside math is text mode again.

**Strict mode** (`lint_text(..., strict=True)`, used only by the writing job on text a model wrote,
part 2 §3). The exemptions above were made for the author's own text; a model told (or tricked) to hide
a result must not be able to use them. In strict mode a *decimal* never gets the name, suffix or
cross-reference exemption ("Step 44.4", "x55.5", "GPT-95.3", "Footnote 95.3", "Section 3.2" are
reported — the model writes `\ref`); the argument of `\todo{…}` is scanned (its optional argument is not
printed); the optional argument of `itemize` / `enumerate` / `description` and the `@{…}` / `!{…}` /
`>{…}` / `<{…}` parts of column specifications (`tabular`, `array`, `\multicolumn` …) are scanned; numeric
characters outside ASCII that the number pattern does not read (`⁹⁵`, `₉`, `½`, `①`, `Ⅸ`) are reported; a
printed URL (`\url`, `\nolinkurl`, `\path`) with a digit is reported as a whole; a *name* is glued to a
letter TeX prints, never to the end of a control word (`\relax95`, `\null-95`: the `x` of `\relax`
prints nothing, so "95" is reported); and an exempt number that prints **glued** to another digit, to a
`.` and a digit, or to a printed value (`\ov`, `\ovn`, the `\ref` family) is reported, as is a `\ref` /
`\ov` right after another one: `$9 5$`, `$9$.$5$`, `$9{}5$`, `${9}{5}$`, `Table 95.\ref{x}`,
`\ov{a}2019`, `\ref{a}.\ref{b}`, `$9\relax5.\relax3$`, `\ensuremath{9}\ensuremath{5}`, `\ov{a}\relax7`.
Glue is what prints nothing between two digits: braces (but `}{` between two arguments of a command
such as `\frac{1}{2}` is not), `$`, `\(` `\)`, thin spaces, white space in math, format characters and
combining marks (`U+200B`), wrappers that print only their argument (`\mathrm`, `\mathbb`, `\text`,
`\ensuremath`, `\underline`, `\textsuperscript`, `\hat`, size and shape switches …: `lint._FONT_GLUE`),
commands that print nothing (`\relax`, `\null`, `\empty`, `\protect`, `\leavevmode`, `\nobreak`,
`\begingroup`, `\nonumber`, `\/`, `\-`, `\*` …: `_SILENT`), with their arguments (`\label{…}`,
`\hspace{0pt}`, `\phantom{…}`, `\color{…}`, `\textcolor{…}{`, `\raisebox{…}{`, `\llap{` …:
`_SILENT_ARGS`), spacing that may be zero (`\kern0pt`, `\hskip`, `\penalty0`), null delimiters (`\left.`
`\right.`); `,` joins in text without a space and in math only as `{,}`. The scan does not need to know
every command: next to an exempt number, a command counts as glue unless it is known to print a
visible mark that is no digit — operators, relations, Greek letters, functions, delimiters, `\frac`,
`\sqrt`, `\quad`, `\\`, `\item`, `\footnote`, `\caption`, `\todo`, display environments
(`lint._SEPARATORS`, `_DISPLAY_ENVS`) —, so an unknown command or an inline environment (`tabular`,
`minipage`, `math`) next to an exempt number reports it. A reference that prints a bare counter value
(`\ref`, `\pageref`, `\vref`, `\labelcref`) is treated like a typed integer: exempt only right after a
reference word (`Table~\ref{…}`, `page~\pageref{…}`, `图~\ref{…}`, `第~\ref{…}~节`) or as a further item
of such a list ("Figures~\ref{a} and~\ref{b}"), else reported ("Accuracy is \ref{x} percent" prints any
counter value); `\eqref` prints its parentheses, `\autoref` / `\cref` the name of what they refer to.
Commands that compute or print numbers from TeX state (`\the<counter>` included) and definitions
(`\newcommand` & co.) are refused before the lint runs (`lint.NUMBER_COMMANDS`, part 2 §3).

Known limits (documented, tested): a 4-digit integer 1900–2099 in text counts as a year ("batch size
2048"); in strict mode a counter that allowed commands advance invisibly (`\phantom{\footnotemark}`, items
or equations in a box scaled to nothing) still changes the number a reference, a footnote mark or an
equation tag prints — always after a reference word, as a superscript mark or in parentheses, where a
hand-typed integer is exempt too; `\orangeraw{}` is an escape hatch the author (or a model) can use — the lint lists every raw
number, the methods reviewer gets each one to check and Orange lists each as a self-check item (part 3); numbers spelled as words are not detected; `\verb`
content is taken as code (and reported as `listing`); a hand-typed list of dotted references after a
comma is reported. A bare `%` is a TeX comment: "95%" hides the rest of the line from TeX and from
the lint alike.

## 5. Citation gate and templates

Section text cites **only** as `[@citekey]`: one key, several (`[@a; @b]` or `[@a, @b]`), or one key
with a locator. A locator is a label and one page or part, or a range of them — `p.`/`pp.`/`page`
with integers or roman numerals (`[@a, p. 12]`, `[@a, pp. 3–5]`), `sec.`, `§`, `ch.`, `fig.`, `tab.`,
`eq.`, `thm.`, `lem.`, `prop.`, `cor.`, `def.`, `alg.`, `app.`, `line`, `vol.`, `no.` … with a part number
such as `3`, `3.2`, `A.1`, `IV` (`[@a, sec. 3.2]`), `第 3 页`, `第 2 章`, `第 4.1 节` —, nothing else
(`cite.locator_ok`): `[@a, accuracy of 95.3 on test]` is malformed, so no result hides in a locator. A `~` in it is a
space that does not break, as in LaTeX (`[@a, Sec.~3]`), in the PDF and in Word; without one the first blank is.
The gate runs on the code view of the body (`texscan.code_view`: comments, verbatim text and URL
arguments left out, so a `[@key]` or `\cite` in a code listing is printed, not checked) and resolves
every key against `references/library.json` (`Library.list()`):

| Finding | Severity |
|---|---|
| `unknown_citekey`, `unverified_citekey`, `retracted_citekey` | error |
| `retraction_unknown` (no DOI / unknown DOI / `retraction_unchecked` issue), `expression_of_concern` | warning (shown to the user) |
| `raw_cite_command`: every control word whose case-folded name contains `cite` (`\cite`, `\citep`, `\Citealp`, `\citetalias`, `\cites`, `\textcites`, `\volcite`, `\nocite` …), `bibliograph` or `bibresource` (`\bibliography`, `\nobibliography`, `\addbibresource` …), `\bibitem`, `\bibentry`, and `thebibliography`: they would bypass the gate | error |
| `malformed_citation` (`[@]`, `[@ x]`, unclosed, a locator with several keys) | error |
| `todo` (`\todo{}`; a missing citation is written as a `\todo` while drafting) | allowed in builds; blocks `submittable` |

Errors stop a build (stage `citations`); warnings do not. Citations or `\ref`s TeX could not resolve
in the last successful build (`[?]` / `??` in the PDF: `undefined_citation` / `undefined_reference`
log warnings, counted in `paper.built`) block `submittable` (§8). `convert_citations` rewrites each span into
the template's cite command at the same offsets (`[@a, p. 12]` → `\citep[p.~12]{a}`), so line numbers
of the build copy are those of the source. `library.bib` holds exactly the cited, citable entries,
sorted by key; its header contains no `@` (BibTeX starts an entry at every `@`, also in comments).
`orange paper cite-check` writes it too. Before the gate runs, `cite-check` (REST and CLI) re-checks the
retraction status of the cited entries not checked within a day, so a work retracted after it entered
the library becomes `retracted_citekey` here (`--no-retraction-check` / `{recheck_retractions: false}`
skips it; the report is returned as `retractions`; `docs/dev/REFERENCES.md` §3). Library entries are also
added, confirmed by hand and removed outside the writing job: `orange ref …` (`docs/dev/REFERENCES.md`).

**Templates** (`content/templates/<id>/template.toml` + `main.tex` with markers; README in that
folder). Built-in: `article-en` (pdfLaTeX, natbib + BibTeX `plainnat`, `\citep`) and `article-zh-cn`
(XeLaTeX + `ctexart`; GB/T 7714-2015 via `biblatex-gb7714-2015` with biber; fallbacks: the `gbt7714`
BibTeX package `gbt7714-numerical`, then `unsrtnat`, numeric but not GB/T 7714). A setup is used
when its program exists **and runs** and its `requires` files are found by `kpsewhich`; otherwise the
next fallback, with the build warning `bibliography_fallback`. `template.toml` `environments = [...]`
lists body environments the template's class or packages define (`acks`, `lstlisting` …): section
text may use them in addition to the built-in list (§6). `files` lists the other files of the template; each must be
there. `venues = ["venue/…"]` says whose official template it
is (§6b). A template's files are read once (`Template.data`), and `Template.sha256` covers all of them. (On the development Mac, biber 2.20 of
TeX Live 2026 is installed but cannot start — its self-extraction fails at `lipo` on macOS 27 —, so
`biber --version` is probed and the Chinese template falls back to `gbt7714`; `orange doctor` says so
(check `tex_biber`). The biber path itself is compiled by the `tex` CI job, which installs biber, and in
the TeX Live Docker image by `tex-docker.yml`.) Layers: project
`.orange/templates/<id>/` > user `~/.orange/templates/<id>/` > built-in. A venue's official class is
added by the user and stays in the user layer (§5a); no third-party style file is bundled. A profile's `template` that
is a URL is informational only. Templates are checked in *template mode* (§6).

`main.tex` is rendered from the markers: `@@ORANGE_PREAMBLE@@` (values, disclosure macros, a `\todo`
macro — no `todonotes`, which would load TikZ —, the bibliography package before `hyperref`),
title and authors (LaTeX-escaped from `paper.toml`), abstract, keywords, body (`\input` of the listed
sections), back matter (acknowledgements, the AI-use statement, references, appendix). Without
citations no bibliography is set up.

**CJK characters in an English paper** (`cjk.py`). The English template uses pdfLaTeX with Latin
Modern, which lacks CJK glyphs. Keeping pdfLaTeX preserves the template's punctuation and
compatibility with venue classes. When needed, `main.tex` loads **CJKutf8** with the Arphic Type 1
fonts. It tries `gbsn` (simplified) first and falls back per character to `bsmi` (traditional and
many name characters, including 臺 灣 昇 玥 珺).

Orange adds the preamble for `en` papers on `pdflatex` when the template has no CJK support of its
own and `build._printed_texts` finds a CJK character. It checks the title, author fields, keywords,
the printed section text, cited library entries and disclosure. `texscan.printed_text` leaves out
comments and arguments that are not printed: the target of `\href`, keys of `\label`, `\ref` and
`\cite`, and file paths. It includes a ledger unit
when the value's key occurs in the comment-free sections. Template detection ignores comments
and recognizes `CJK` (including `xeCJK`) or `ctex` without a preceding ASCII letter, so `\doctext`
does not interfere.
Plain English papers keep a byte-identical `main.tex`. Chinese papers and XeLaTeX / LuaLaTeX
templates supply their own fonts.

`cjk.CJK_PREAMBLE` goes before the bibliography package. It saves LaTeX's UTF-8 byte definitions
before `\begin{CJK}` and restores them afterwards so labels, link targets and `\MakeUppercase`
keep working. Only the final typesetting step goes to CJK. LaTeX releases before June 2022 keep
CJK's own byte definitions. The preamble disables `CJK@addcmap` when pdfTeX writes `/ToUnicode`,
uses `CJK` to preserve spaces after Chinese words and closes the group before natbib compares
citations. Chinese in headings and `\textbf` uses normal weight because CJK bold would print
each glyph three times (`引引引言言言` in extracted text).

`kpsewhich` checks `CJKutf8.sty`, `c70gbsn.fd`, `gbsnu4e.tfm` and `gbsnu4e.pfb`. Only a CJK
character outside GB 2312 triggers checks for `c70bsmi.fd`, `bsmiu4e.tfm` and `bsmiu4e.pfb`.
The plane-4e files represent each font. A missing file stops the build at `prepare` with
`cjk_support_missing`. A character neither font can print fails the build with `missing_character` (§6).

**Formulas.** Direct Chinese text in a formula such as `$L_{训练}$` raises `missing_character`
because the math font could print a different glyph. Use `$L_{\text{训练}}$` or `\mbox{…}` to
switch to text mode. In zh-CN papers and English papers with Orange's CJK preamble the protected
`\todo` command puts its contents in `\mbox` automatically in math mode, including in `align` cells.

## 5a. Official templates

The user downloads the template of a journal or conference; Orange reads it, turns the publisher's sample paper into a
template and builds a trial paper with it (`PaperService.add_template` → `templatestore.add`). Orange downloads
nothing, asks no model, and no list of venues is built in: without a venue a template works the same.

**Reading** (`templatefiles.py`). A zip, a folder (the CLI reads it, the web sends its files) or what a browser sent
becomes a `Source`: names and bytes in memory, nothing is unpacked. A member that could land outside its folder, a second
one of the same name, an encrypted one, more than 2000, 200 MB in all, 20 MB of TeX files or 50 MB in one zip refuse the whole archive
(`papers.template_unsafe`, `template_too_large`); a request holds 10 MB. The mapping's work grows with the length of the text, not with its
square (`texscan.group_end`): a file of 2 MB made to be slow takes some 15 s, in which the server answers. Hidden files are passed over. What no build can
use (fonts, `.eps`, `.dtx`, scripts, Word files, links) is named, never read. A Word template, `.rar`, `.caj` … get a
sentence of their own (`template_file_type`).

**The sample** (`templatestore.samples`): each `.tex` with `\documentclass` and `\begin{document}`; with `biblatex` or a
LuaLaTeX package it is not usable, and the reason is given. Several usable ones are a question to the user
(`template_choose_sample`, 409, `candidates`): Orange does not guess. One that is best alone by the order of `samples` is `proposed`, and the web page
chooses it beforehand; between equals (Elsevier's three reference styles, the conferences and journals in IEEE's zip) nothing is chosen. `bibliography` is the reference style that
the import would take, also one that only a comment of the sample names. The class is among the files or in this
computer's TeX Live, else `template_class_missing` (a kit with only `.dtx` / `.ins` is named; an installer is never run).

**The files.** Class and style files lie flat next to `main.tex`, as TeX finds them; those the sample names with a path keep it.
`\input` files and pictures only when `main.tex` or a style names them. Of two different files of one name the one
nearest to the sample counts (note `files_differ`). Text that is not UTF-8 is converted: GB 18030 only for a kit
with Chinese support, else Latin-1. Names that Orange uses in `build/`, and `dvipdfmx.cfg`, `texmf.cnf`, `latexmkrc`, are
never taken. A style file with a command that no template may have refuses the template, except when neither the sample, nor what it loads,
nor a part of a paper names the file (elsarticle's `pdfwidgets.sty`, for the manual): then it is left out and listed (`refused`).

**The mapping** (`templatemap.convert`). The preamble is edited in place: title, authors, abstract, keywords, running heads
and made-up values (`\journal`, `\acmDOI`, `\date` …) are replaced or taken out, everything else stays byte for byte.
The document part up to the first heading is built anew from what Orange knows (`KEPT`, `WRAPPERS`); what is left out is named.
Everything behind it is the paper. How the class writes authors is read from the sample (`\IEEEauthorblockN`, `\ead`,
`\institute` with `\inst` …), not from the name of the class, and stored as data in `template.toml`:

```toml
[front]
authors = "llncs"        # article | names | rows | ieee | elsarticle | cas | acm | llncs | aaai | icml | none
abstract = ["\\begin{abstract}", "\\end{abstract}"]
keywords = ["\\keywords{", "and", "}"]   # opening, separator (comma | semicolon | sep | and), closing
short_title = "\\titlerunning{"
short_authors = "\\authorrunning{"
```

Only these fixed forms are accepted (`templates.Front`). `rows` is for classes whose sample has `\And` or `\AND` between two authors (ACL, ICLR, NeurIPS): these set each
author in a column of its own, in one row that runs over itself from three authors on, so Orange writes the names in rows, then the numbered affiliations, then the addresses. In `names` and `rows`
the rows of names are joined by `\newauthor`, which MNRAS has and Orange defines as a new line elsewhere. `author_option = true`: the sample has `\author[…]{…}`, so the short authors for
the page head stand in the bracket (MNRAS prints the whole author block there without them). `none` means that Orange cannot write the author block of this
class. The corresponding author is marked in every style but `ieee`, whose class allows no `\thanks` in a conference paper, and `none`. In `names` the sentence says who and gives the address, because
IEEE's journals print `\thanks` without a mark; a comma stands before the mark, which has no width in some classes, and a space behind it. `\affiliation` of `elsarticle` and `cas` gets an empty `op`: without one the class
ends it with a comma. `icml` always has one and an affiliation, because the
style prints an error into the paper without them, and `cas` always gets a `\shorttitle`, if need be an empty one: without it the class prints "Short Title of
the Article". `@@ORANGE_RUNNING@@` and `@@ORANGE_TITLE_OPTION@@` are two more markers, both optional. `[front]` is for LaTeX only: the Word export has its own
title block. `package = "class"` in `[bibliography]` says that the class brings its citation commands: Orange loads no
natbib, `cite_command = "\orangecite"` is `\citep` where the class has it, else `\cite`, and `CLASS_PREAMBLE` loads only what is
missing of graphicx, xcolor, amsmath, amssymb, booktabs and url (never `hyperref`, which classes load in their own order). `style = "-"`:
a style file, or the class in TeX Live, sets the reference style; a second one would stop BibTeX, so correct `style` here when that happens. When the sample names none, the archive's only `.bst`, the one known for the class
(`splncs04`, `elsarticle-num`, `ACM-Reference-Format`, `<class>.bst`) or `unsrt` is taken, with the note `style_unknown`.

**The trial.** A fixed paper (title, two authors, abstract, keywords, a figure, a table, a formula, two citations, an appendix)
goes through the same `prepare` and `compile_build` as every paper: the same source check, no shell escape, a clean
environment, the recorder. It is good when TeX finishes, every citation is resolved, title, abstract, a heading and
a reference are in the text of the PDF, the end of the main text is known, and none of the words of the title and authors of the publisher's sample is
in it (words that the class or a style file prints itself do not count: AAAI's copyright notice). A command of the sample's preamble that
the mapping does not know stays, with its text: a line whose words are in the PDF or its properties is named in the note `sample_lines`, and the template is
`ready`, for a line such as the name of the conference belongs there. `class_values` names what the class says of itself where
`main.tex` says nothing, when its words are in the PDF (acmart: `\acmConference (Conference'17 / July 2017 / …)`). `title_suppressed`: the page head of the trial paper, whose title is long, has a sentence of the class instead (§6a). These notes and `switches` are made at each trial from the `main.tex` of then;
those of `OPEN_PLACES` stand in the box of every paper with the template, with the path of its `main.tex`. `Template.state`: `ready`, `failed`, or `changed` (the files are not those of the last trial). Only a `ready` template
can be given to a paper, and a paper whose template is not has the gate `template_not_ready`. A template without
`import.json` was made by hand and is `ready`. The trial says nothing about the venue's rules, and a template that works
may still look wrong: the report offers the sample PDF to compare with the publisher's.

**Storing.** `~/.orange/templates/<id>/`: `template.toml`, `main.tex`, the files, `import.json` (the report) and `orange-sample.pdf`,
readable by the owner only. Work is done in `.incoming/<random>/` (mode 0700) and a finished template is renamed into its place under the lock
of the folder; a replaced one waits as `.incoming/<id>.<random>.old`, and `recover` puts it back when Orange stopped in
between. The id comes from the name (`ICLR 2027` → `iclr-2027`), so that the later year wins (§6b); each word in other letters than a–z becomes
eight characters of its SHA-256 (`力学学报 2026` → `<hash>-2026`), so two journals never share an id. What the user reads is the name, also in `template_exists`. One that takes the place of another keeps the
venues of that one. The result of a trial is dropped when the template was replaced, edited or deleted meanwhile. `version` is `sha256-…` of
the files: the same archive under the same name gives the same template on another computer.

**Repair by hand.** A failed template is kept and its folder is named in the report; its errors count lines of its own `main.tex`.
After an edit the state is `changed` until it is tried again (`orange template update ID --try`, "Try again"). The box of a paper whose own
template (layer `user`) is not ready shows the same report with that button.

**The files stay here.** They belong to their publisher. They are in no event, no replication package and no export:
`orange export` and the backups take of `papers/*/build/` only `main.*` and `sections/` (`archive.is_excluded`), and git ignores that folder. Only the
backup of `~/.orange` (UPDATES.md) has them, which stays on this computer. What is in a paper is its own
`main.tex`, whose preamble is that of the sample, as in every submission. A template put by hand into a project's `.orange/templates/` does travel with it.

**Tried with** the classes of TeX Live (IEEEtran, elsarticle, acmart, llncs, mnras, Elsevier's cas) and with the
style files of ICLR, ICML, ACL, AAAI and CVPR, as real papers on arXiv carry them, each with a small sample; not with NeurIPS, and not
yet with archives as the publishers offer them. Not supported: biblatex, LuaLaTeX, REVTeX and achemso (they write
a second `.bib` during the build, which the recorder refuses; the report says so). Limits: a class may print placeholders
of its own where the sample's values were taken out; AAAI's style refuses the CJK package, and with it every paper that has a Chinese
character; AASTeX stops with one; a title command whose bracket holds options (`\title[mode = title]`, cas) has no place for the short title there; parts that a venue asks for (checklist, statements, highlights) are named, not written.

## 6. Build and build security

`PaperService.build(pid, engine="auto", timeout_s=180)` — synchronous; the durable job comes in B2:

1. `prepare` (no writes, no TeX): read `paper.toml`, collect values, run the sanitizer over every
   body file, the citation gate, lint-numbers (unknown `\ov` keys are errors, unsourced numbers
   warnings), figure provenance, the disclosure, render `main.tex`, fingerprint the inputs
   (`sources_sha256`: paper.toml, body files, figures and their provenance, generated values / bib /
   disclosure, template id, version, layer and main text; of an official template (`[front]`) only id, layer and `[front]`, because its files have
   the fingerprint `template_sha256` and are no text that a reviewer judged; the page marks of §6a are in `main.tex` only).
   Every body file is read **once**, by the
   sanitizer (`SanitizeReport.texts`); the gate, the lint, the fingerprint and `build/` use exactly
   those texts, and each figure is read once (its provenance hash, the fingerprint and the copy in
   `build/` see the same bytes): no time-of-check / time-of-use gap. `build()` prepares twice (the
   second time with the engine, for the bibliography fallbacks) and checks the second result again.
2. Any error → the build stops before TeX (`stage`: `prepare`, `sanitize`, `citations`, `figures`);
   generated files are still written, `build/` is not touched. Recorded as `paper.built` `ok: false`.
3. Engine discovery (D10 order), then `materialize`: generated files into the paper folder (only
   when changed), a fresh `build/` (refused if it is a link: `papers.build_dir_invalid`) with the
   converted sections, inputs, figures and template files.
4. `compile_build`: run, check the recorder files of every pass (below), parse `main.log` /
   `main.blg`, map build paths back to the paper's files. `ok` needs exit 0, no timeout, a PDF, no
   parsed error and no recorder violation. A per-paper lock refuses a parallel build
   (`papers.build_running`, 409); the build is recorded (`paper.built`) while the lock is still held,
   so no other build can replace `build/` between the compile and its record. `GET …/pdf`
   (`PaperService.pdf_bytes`) reads `build/main.pdf` once (`O_NOFOLLOW`, a regular file) and serves
   those bytes only when their SHA-256 is the one of the last successful build — a running build
   rewrites `build/`, and a successful build without a recorded hash (a legacy or hand-made event) is
   refused, not served unchecked; the response holds the bytes that were hashed (a file response
   would open the file again). The self-check reads the PDF the same way.

**Reproducible builds; a build step that runs twice.** The same sources give a byte-identical PDF,
so that a durable job's build step can run again (steps are at least once, ARCHITECTURE.md §6) without
leaving a record that no longer describes `build/`. Two things TeX would take from the clock are fixed:
* **the trailer `/ID`**: Orange's preamble in `main.tex` (`render_main`, never model or section text —
  the sanitizer refuses `\special` and `\pdf…` there) sets it to the first 32 hex digits of
  SHA-256(`sources_sha256` + the rest of `main.tex`): pdfTeX `\pdftrailerid{…}` (it writes the MD5 of
  the string), LuaTeX `\pdfvariable trailerid{[<…> <…>]}`, XeTeX the xdvipdfmx special
  `pdf:trailerid [<…> <…>]` on the first page (`\AddToHook{shipout/firstpage}`). Changed sources give
  another `/ID`; a `/ID` is still written (PDF 2.0 requires one);
* **the dates**: TeX runs with `SOURCE_DATE_EPOCH` = the paper's creation time (`paper.created`,
  recorded with the paper, the same for every build — never the build's clock; 1980-01-01 for a
  paper without one) and `FORCE_SOURCE_DATE=1`, in the clean environment of TeX Live and the `-e`
  options of a Docker build. The PDF's `/CreationDate` / `/ModDate` and TeX's `\today`, `\year`,
  `\time` are that time (user-visible: `\today` prints the paper's creation date). A
  `SOURCE_DATE_EPOCH` of the user's shell never reaches TeX.

Verified with TeX Live 2026: pdfLaTeX (`article-en`, natbib + BibTeX) and XeLaTeX (`article-zh-cn`,
ctex, the `gbt7714` fallback) build byte-identical PDFs from the same sources, one second or more
apart, and LuaLaTeX does at the engine level (a LuaLaTeX paper build is refused by the recorder check
here: luaotfload writes a probe file into its font cache under `~/Library/texlive`).

When a build step with an idempotency key runs again and the log already holds `paper.built` under
that key, `_record_build` compares the new build with the paper's last recorded build (outcome, stage,
counts, issues, pages, PDF SHA-256, sources; not `duration_ms`): the same → nothing is written (a
reproducible build); different (sources changed meanwhile, another TeX, a template that is not
reproducible) → the new build is recorded under `<key>:rev<revision>` (the paper's revision it
supersedes, so an execution that finds the same state again writes nothing), with the status changes a
build makes; the last build then describes `build/` and `GET …/pdf` serves its PDF. The step returns
the result of the build it ran. A user's builds (no key) are each recorded, as before.

**Engines** (`engine.py`). System TeX Live first (`latexmk` and the template's engine; without
`latexmk` the engine and BibTeX / biber are run directly, a BibTeX warning exit does not stop the
passes), searched on `PATH` and in `/Library/TeX/texbin`, `/usr/local/texlive/<year>/bin/*`. Then the
TeX Live Docker image (`ORANGE_TEX_DOCKER_IMAGE`, default `texlive/texlive:TL2025-historic@sha256:3d914d7a…`; used only
when `docker version` answers and the image is already present — the build never pulls it; `orange
component install texlive` does, on request, `docs/dev/COMPONENTS.md`). The `TL<year>-historic` tag holds a
finished TeX Live year but is **not frozen**: Docker Hub rebuilds it now and then (on 2026-12-01 it was
`sha256:3d914d7a…`; the image is linux/amd64 only, so Apple-silicon Docker runs it emulated). Every build
therefore records the digest it ran in (`engine.image_digest` in the result, `image_digest` and
`engine_version` in `paper.built` / `last_build`), and `ORANGE_TEX_DOCKER_IMAGE=name@sha256:…` pins exact
bytes; the default itself is pinned by digest (COMPONENTS.md §8). Then Tectonic (`-X compile
--untrusted --only-cached`; BibTeX templates only). None → `papers.tex_not_found` (424, `details.tried`).
The Docker path is exercised against the real image by the workflow `.github/workflows/tex-docker.yml`
(it pulls the image first, then runs the `needs_docker_tex` tests: both templates build, the digest is
reported, two builds give the same PDF); Tectonic only by unit tests (argv). **Tectonic builds are
refused** (`inputs_unverified`, stage `compile`, before TeX runs): Tectonic writes no recorder file
and runs without a sandbox, so nothing would confine or check what it reads (below). It is still
discovered (D10 order) so that the refusal says why; it can be enabled once it runs under an OS
sandbox. To build without a system TeX, use the Docker image.

**`orange doctor`** (`GET /doctor`, check `tex`) uses `engine.engine_report()` — the same discovery as a
build (`PATH` plus the folders above), not `shutil.which` alone: per engine kind what was found (TeX Live
version and programs with their paths, biber `works` / `broken` / `missing`; Docker found, daemon answering,
image present, its digest; Tectonic found, builds refused), and which engine an `auto` build of each template
program (`pdflatex`, `xelatex`) would use. `tex` is `info` when TeX Live or the Docker image can build and
`warn` with a hint otherwise (install TeX Live; `orange component install texlive` when Docker answers but
the image is missing; only Tectonic found); `tex_biber` (biber installed but not starting: the Chinese
template uses `gbt7714`) and `tex_tectonic` (builds refused) are added when they apply. The probes have
timeouts and the report is reused for 60 s by the server.

**Every run:** `latexmk -norc` (no `latexmkrc` — they are Perl code — from the system, the user or the
build folder), `-interaction=nonstopmode -halt-on-error -file-line-error -no-shell-escape -recorder`,
every pass run through `python -I -S _texpass.py <program> %O %S` (standard library only): the TeX
passes (`-pdflatex=` / `-xelatex=` / `-lualatex=`) and BibTeX and biber (`-e '$bibtex = …'`,
`-e '$biber = …'`, the command hex-encoded so that no path needs Perl quoting), so that every pass
leaves a record (below) — without latexmk (or when a path contains `%`, which latexmk would read as a
placeholder) Orange runs the passes itself, through the same wrapper. **XeLaTeX** writes an XDV file
(`latexmk -xdv`, `xelatex -no-pdf`) and Orange runs xdvipdfmx itself (`xdvipdfmx -q -E -o main.pdf`,
the XDV bytes on standard input, as XeTeX runs it) only after the recorder check of the passes so
far and the XDV check (below) found nothing: xdvipdfmx has no recorder, and a special such as
`pdf:fstream` would make it read and embed any file. xdvipdfmx derives the font subset tags from the
file names it is given, so the names are fixed (`-o main.pdf`, standard input) and the PDF is the
one XeTeX itself would write, byte for byte; a clean
environment (`PATH` with the TeX binaries, `HOME`, `TMPDIR`, locale, user; never Orange's secrets,
`TEXINPUTS` or `TEXMFOUTPUT`; `SOURCE_DATE_EPOCH` / `FORCE_SOURCE_DATE=1` from the paper, above);
kpathsea `shell_escape=f` (also disables the restricted command
list), `openout_any=p` (no writes outside the build folder, no dot files; tested), `openin_any=p`,
`MKTEXTFM=0` (no `mktextfm`: an unknown character range would otherwise make kpathsea run it, and it
writes into the user's TeX tree, `~/Library/texlive/…`), `max_print_line=1000`; POSIX limits via
`/bin/sh -c 'ulimit -f … ; ulimit -t …; exec "$@"'` (file size
512 MiB — 1 GiB where the shell counts 1 KiB blocks —, 900 CPU seconds); a wall-clock timeout
(10–1800 s, default 180) that kills the process group (and `docker kill`s a container); stdout /
stderr go to `build/orange-build.{out,err}` and only their last 64 KiB are read back. For logs larger
than 16 MiB, `read_log` prepends the lost-character lines of the discarded head to the last 16 MiB and
sets `truncated`. It skips repeated, `nullfont` and invisible characters and keeps at most 1,000 lines
or 256 KiB; when that is not enough the build fails with `missing_characters_truncated`.
Docker uses `--network none --read-only --tmpfs /tmp:rw,exec,nosuid,nodev,size=256m`
(biber's PAR::Packer unpacks shared libraries into /tmp; Docker tmpfs is noexec by default),
`TMPDIR=/tmp`, `--cap-drop ALL --security-opt no-new-privileges --pids-limit 512 --memory 2g`,
the host uid / gid, only `build/` mounted.

**Finding: `openin_any` is a no-op since TeX Live 2026.** `texmf.cnf` of TL 2026: "as of 2026,
openin_any no longer has any effect; the underlying kpse_in_name_ok and related functions always
return true". Verified on this machine: with `openin_any=p`, `\input{/etc/hosts}` and
`\input{../x.tex}` are read. TeX can therefore read any file the user can read — `~/.orange/server.json`
with the server token, SSH keys — and typeset it into a PDF that may be shared, or into log messages
that the writing job (B2) would pass to a model. Two barriers stand against that: the sanitizer, which
refuses section text that could reach files or build commands from strings, and the recorder check,
which does not depend on how the source looks. TeX Live before 2026 — Ubuntu 24.04 ships TeX Live
2023, the TeX of the `tex` CI job — still honours `openin_any=p` ("p (paranoid): as `r` and disallow
going to parent directories, and restrict absolute paths to be under `$TEXMFOUTPUT`", its
`texmf.cnf`): there an absolute or `..` name is refused before it is opened and the build fails with a
TeX error instead. Neither barrier relies on that. The tests of the recorder check run TeX with
`openin_any=a` (`_tex_reads_anywhere` in `test_tex_build.py`), so that every TeX Live reads the file
and the check has to stop it; `test_the_recorder_stops_reads_the_sanitizer_missed[as installed]`
takes the installed TeX as it is (the file is read and the build stopped, or the name is refused and
nothing of the file reaches `build/`).

**Recorder check** (`recorder.py`, `_texpass.py`). TeX's recorder file lists every file a pass opened
(`INPUT`) and wrote (`OUTPUT`). The wrapper writes `pass-NNN.start` before each TeX pass, removes the
old `main.fls` (so that a pass that writes none never gets the previous one's) and copies the new one
to `pass-NNN.fls` after it; for each BibTeX / biber pass, which has no recorder, it writes
`bib-NNN.fls` in the same format — the `.aux` files BibTeX reads (`\@input`), the `\bibdata` /
`\bibstyle` files and biber's `.bcf` data sources as kpathsea finds them (`kpsewhich -must-exist
-format=bib|bst`) — all in a folder outside `build/` (TeX cannot write there with `openout_any=p`).
A build is accepted only when every file read lies inside `build/` or a TeX tree —
`kpsewhich -expand-path=$TEXMF:$TEXMFCNF:$TEXMFROOT:$OSFONTDIR` (real paths; a tree that is the
file-system root, the home folder or one of its parents, or that contains the paper, is dropped) — or
a system font folder (macOS `/System/Library/Fonts`, `/System/Library/AssetsV2`, `/Library/Fonts`,
`/Network/Library/Fonts`, `~/Library/Fonts`; Linux `/usr/share/fonts`, `/usr/local/share/fonts`,
`~/.fonts`, `~/.local/share/fonts`; Windows `%WINDIR%\Fonts`,
`~\AppData\Local\Microsoft\Windows\Fonts`; each only when it exists), or is `/dev/null`, never the
paper folder outside `build/`; and every file TeX wrote lies inside `build/` and is no `.tex`, `.fls`,
`.bib`, `.bbl`, `.bst`, `.sty`, `.cls`, `.cfg`, `.def`, `.fd`, `.lua`, `.map`, `.enc`, `.cnf`, `.conf`
… (any case; a document must not rewrite the input of its next pass, e.g. `orange-values.tex`, a
`dvipdfmx.cfg` xdvipdfmx would read, or a `biber.conf` biber would read from the build folder). Each
pass counts: a file read only in the first pass and carried on through `.aux` is gone from the last
`main.fls` (`test_the_recorder_file_of_every_pass_is_kept`).

Folders are compared **by identity** (device and inode of the path and each folder above it), not by
spelling: on a case-insensitive file system (the macOS system volume) `~/Paper` and `~/paper` are one
folder — a workspace opened as `-w ~/research` for `~/Research` no longer fails every build, and a tree
spelled in another case, or through the `/System/Volumes/Data` firmlink, is still recognised as the
home folder, one of its parents or a folder holding the paper (also by joining the tree with the end
of the home folder's path: a firmlink or bind mount of a parent). Reported paths shorten the home
folder to `~` in any spelling.

**Fail closed.** A record that cannot be checked is a violation, `recorder_invalid`: it cannot be read;
it does not start with a `PWD` line whose folder is `build/` (absolute; a relative or missing `PWD`
would be resolved against Orange's own folder); a TeX pass's record does not read `main.tex`; or a
line is not `PWD` / `INPUT` / `OUTPUT` with a path, or holds a control character (a document that
rewrites `main.fls` with `\openout` leaves NUL bytes; a path with NUL made `os.path.realpath` raise).
`recorder_missing`: a TeX pass started (`pass-NNN.start`) left no `pass-NNN.fls`, or there is no
record at all, while TeX produced anything in `build/` (a log or `.aux` can quote what was read, not
only a PDF). An error inside the check itself is `recorder_invalid` (`check failed (<error>)`), and an
error or interrupt during the run deletes `build/` before it propagates: an unchecked build never
stays, and `GET …/build/log` never serves its log as the previous build's.

**BibTeX and biber.** The wrapper refuses before the program runs — nothing is read, nothing is fetched
— a `\bibdata`, `\bibstyle` or `\@input` name (in `main.aux` and every `.aux` it inputs, also with
leading spaces, in any case, `\r` as a line end: BibTeX itself honours a command only at the start of a
line) that is not a relative `[A-Za-z0-9_./+-]` name without `..` (absolute paths, `..`, kpathsea's `$`,
`~`, `!`, braces), and for biber a `.bcf` that is no plain biblatex control file (a DOCTYPE, entities,
XInclude, another namespace or a `datasource` element its parser does not read), a remote (`http:`,
`ftp:` …), globbed or unsafe data source, an option naming a file or folder, and a `biber.conf` in
the build folder (biber reads it from there). A refusal is `read_outside_build` (a name) or
`special_refused` (what else was refused); the files a pass will read are checked like TeX's. A name
that resolves outside through an unusual `BIBINPUTS` of the installation is caught after the fact by
the record. makeindex (which latexmk runs when there is a `.idx`) reads only `build/main.idx` and
the style named on its command line (none): it is not wrapped. latexmk itself hashes the files named
in the `.fls` and the `.aux` `\bibdata` into `build/main.fdb_latexmk` (a hash, not the content); a
refused build deletes it with `build/`.

**XDV check** (`check_xdv`, before xdvipdfmx runs). The file must be XDV 7 (TeX Live 2016 and later)
with the structure xdvipdfmx relies on — it reads the pages backwards from the postamble, so every
`bop` must point to the one before it, the postamble to the last, and nothing may follow the trailer
(`recorder_invalid` otherwise). Every special must be on an allowlist (`special_refused` otherwise,
the command as detail): the `pdf:` specials that read no file and change no configuration
(annotations, destinations, outlines, `docinfo`, `docview`, objects, `put`, `stream` with inline data,
literal content, colours, transformations, forms, `pagesize`, `majorversion` / `minorversion`, Orange's
`trailerid` …), XeTeX's `x:` graphics state, `color` / `background`, `papersize=` / `landscape`, and
`dvipdfmx:config` only for `C` / `z` / `g` with a number (hyperref and l3backend write them; `D`, the
Ghostscript command, `f`, a map file, and the rest are refused). Refused: `pdf:fstream`, `pdf:mapline`,
`pdf:mapfile`, `pdf:tounicode`, `pdf:include`, `pdf:img`, `pdf:epdf`, `pdf:encrypt`, `x:fontmapline`,
`x:fontmapfile`, `ps:`, `PSfile=`, `header=`, `html:`, `postscriptbox`, `em:` and everything unknown — an
allowed form must start the special (after spaces): xdvipdfmx also skips `%` comments there, which
never match. `pdf:image` (graphicx's `xetex.def`, l3backend, `\XeTeXpicfile`) is accepted only in the
form those write — keywords and numbers, the file as a literal string without escapes or
parentheses, an optional dictionary of names and numbers — and its file must be relative to `build/`
(no `..`, no kpathsea expansion) and present there, or absolute inside the rules above. Native font
files (`native_font_def`) must be absolute inside the rules or present in `build/`; a TFM font name
may not hold a folder. So a XeLaTeX figure is a file in `build/` (Orange copies every figure there)
or, by absolute path, a file of a TeX tree; a template that embeds files with `pdf:fstream` (the colour
profile of `\DocumentMetadata{pdfstandard=…}`) cannot be built with XeLaTeX.

A violation (`read_outside_build`, `write_outside_build`, `recorder_missing`, `recorder_invalid`,
`special_refused`; at most 20) fails the build at stage `compile` with only those findings — no log
messages, which could quote what was read — and deletes `build/` (PDF, `.aux`, `.toc`, log). Reported
paths shorten the home folder to `~` (no user name in a message that may reach a model; recorder codes
never do reach one: they end the writing job's fix loop). It is a check after the fact: a document
able to open files for writing could forge the list, which is why writes are refused by the sanitizer
and confined to `build/` by `openout_any=p`. Limits: XeTeX opens the font files it loads without
recording them (only those an XDV file names are checked; a file that is no font does not load), and
the files a TeX pass wrote into `build/` without a refused suffix (a CMap, a font) are inputs a later
pass or xdvipdfmx may read. Docker builds are confined by the container instead (only `build/` is
mounted) and are not checked (`record_dir` is `None`; `test_docker_builds_are_confined_not_recorded`).
An OS sandbox for local TeX (sandbox-exec, bubblewrap, Landlock) would make the barrier preventive; it
is not planned (decided 2026-12-12: sandbox-exec is deprecated on macOS and each platform would need its
own; a build that must be confined uses the Docker engine).

The trees differ by installation. MacTeX (TeX Live 2026 on the development Mac): `/usr/local/texlive/2026`
and its `texmf-dist`, `texmf-var`, `texmf-config`, `bin/universal-darwin` (`$TEXMFCNF` holds the
binary folder: TeX records the `texmf.cnf` it read), `/usr/local/texlive/texmf-local`,
`~/Library/texlive/2026/texmf-var`. Debian / Ubuntu (the `tex` CI job; 26.04 with TeX Live 2025 on 2026-11-29): the
`texmf.cnf` of the noble packages sets `TEXMFROOT = /usr/share/texlive` (`texmf-dist` below it),
`TEXMFDEBIAN = /usr/share/texmf` (Latin Modern), `TEXMFSYSVAR = /var/lib/texmf` (formats, font maps,
`ls-R`), `TEXMFSYSCONFIG = /etc/texmf`, `TEXMFLOCAL = /usr/local/share/texmf`,
`TEXMFCNF = /etc/texmf/web2c;/usr/local/share/texmf/web2c;/usr/share/texlive/texmf-dist/web2c`,
`OSFONTDIR = /usr/share/fonts` and `~/.texlive2023/texmf-{var,config}`, `~/texmf` (each only when
it exists); the compiled-in default of `libkpathsea6` adds `$SELFAUTOPARENT/share/texmf/web2c`, which
is `/share/texmf/web2c` there and does not exist. No tree is `/usr`, `/usr/share` or `/`, so the
rules need no Linux exception. Files linked out of a tree (Debian links fonts between `/usr/share/texmf`,
`/usr/share/texlive` and `/usr/share/fonts`) are judged by their real path and stay inside. This was
read from the packages (`texlive-base`, `libkpathsea6`, `tex-common` of noble) on 2026-11-29; the
`tex` job prints the expanded trees of the runner in its log.

**Sanitizer, strict mode** (`sanitize.py`; section files and every file they `\input`; refusals stop the
build at stage `sanitize`). Names are read as TeX reads them in the document body: letters only, `@`
is not a letter (`\gdef@x` is `\gdef` followed by `@x`). Refused:

* control words that read or write files, run code or reach PDF / engine internals (`\write`,
  `\immediate`, `\openout`, `\openin`, `\read`, `\readline`, `\directlua`, `\latelua`, `\special`,
  `\font`, `\ShellEscape` …); **any** control word whose name contains `input`, `include`, `file`,
  `write`, `openin`, `openout`, `shell`, `lua`, `special`, `csname`, `catcode` (and the other code
  tables), `import`, `catchfile`, `verbatimout`, `string`, `detokenize`, `meaning`, `escape`, `uchar`,
  `scant`, or that starts with `pdf`, `XeTeX` or `every` (so commands of packages and engine primitives
  not listed are caught: `\lstinputlisting`, `\verbatiminput`, `\includepdf`, `\CatchFileDef`,
  `\pdfunescapehex`, `\pdfmatch`, `\XeTeXpicfile`, `\everypar`, `\csstring`; allowed exceptions:
  `\input`, `\include`, `\includegraphics` with a safe path, `\LuaTeX`, `\LuaLaTeX`, `\XeTeX`,
  `\XeLaTeX`, `\specialrule`, `\texorpdfstring`);
* `\tracinglostchars`, which could silence the warnings about lost characters; the hook commands
  (`\AddToHook`, `\RemoveFromHook` …) and the `CJK.sty` commands that read files or define glyphs
  (`\CJKcaption`, `\CJKchar`, `\CJKenc` …);
* everything that changes how TeX reads input or builds names or text that TeX reads again:
  `\catcode` and the other code tables, `^^` notation (`^^5c` is a backslash), `\csname`,
  `\ifcsname`, `\UseName`, `\csuse`/`\csdef`…, `\scantokens`, `\endlinechar`, `\makeatletter`,
  `\ExplSyntaxOn`, `\NewCommandCopy` …; `\string`, `\detokenize`, `\meaning`, `\pdfunescapehex`,
  `\Uchar`, `\Ucharcat` (they spell a backslash, and the text goes to `.aux` / `.toc` / `.lof`, which
  TeX reads back with `@` as a letter: `\string\i nput` becomes `\input`); `\addtocontents`,
  `\addcontentsline`; `\lowercase`, `\uppercase`; `\pagenumbering`, `\fontencoding`, `\usefont`; and
  every control sequence with `@`, also `\@` itself (`\@` followed by letters is a new name once
  `.aux` is read back);
* TeX primitive definitions (`\def`, `\gdef`, `\edef`, `\xdef`, `\let`, `\futurelet`, `\global`,
  `\chardef` …); preamble, package and font commands (`\usepackage`, `\RequirePackage`,
  `\documentclass`, `\setmainfont`, `\fontspec` …); `\graphicspath`, `\DeclareGraphicsRule`; PDF forms
  and actions (`\hypersetup`, `\Acrobatmenu`, `\TextField` …); bibliography commands; redefining with
  `\newcommand` & co. Orange's macros (`\ov`, `\ovn`, `\orangeraw`, `\orangedisclosure`, `\todo`),
  the commands the checks rely on (`\begin`, `\end`, `\input`, `\include`, `\includegraphics`,
  `\href`, `\url`, `\path`, `\verb`, `\label`, `\ref`, `\protect` …), the commands that print a CJK
  character or report a lost one (`\CJKsymbol`, `\PackageError`, `\iffontchar` …) or any refused name;
  the defined name
  must be a literal control word (`\renewcommand{#1}` inside a macro would let `\x{\ov}` redefine
  `\ov`);
* **environments**: `\begin{…}` / `\end{…}` must name the environment literally (`[A-Za-z]+`,
  optionally `*`, in braces; `environment_name_invalid` otherwise — LaTeX runs
  `\csname <name>\endcsname`, so `\begin{input}{/etc/passwd}` is `\input{/etc/passwd}` and
  `\begin{gdef}` is `\gdef`), and the name must be on the list `sanitize.BODY_ENVIRONMENTS` (the LaTeX
  kernel's body environments, amsmath, common theorem-like names and common package environments —
  one the template does not define is a TeX error, not a risk), in `template.toml` `environments`, or
  defined in the body with `\newenvironment` / `\NewDocumentEnvironment` / `\newtheorem` (in the same
  or an earlier body file; LaTeX itself refuses a name that already exists);
  `\renewenvironment` & co. may change only such environments (`environment_not_allowed`).
  `filecontents`, `luacode`, `VerbatimOut`, `thebibliography`, `document`, names containing `file`,
  `write`, `lua`, `shell`, and names whose command or `end…` command is refused are
  `forbidden_environment`;
* links whose target is not braced (`\href\t{…}`, `\url|…|`), contains a control word or a macro
  parameter (`\newcommand\x[1]{\href{#1}{…}}` would link whatever `\x{…}` gets), or is not
  `http(s)://`, `mailto:` or `#anchor`: `\href` (its optional `[…]` is skipped), `\url`, the
  four-argument `\hyperref{url}{…}{…}{…}`, `\hyperimage`, `\hyperbaseurl` (`\href{run:…}` creates a PDF
  launch action);
* control characters; files over 2 MiB or not UTF-8.

Paths of `\input`, `\include`, `\includegraphics` must be braced, relative, `[A-Za-z0-9_./-]`, without
`..`, empty or hidden segments, resolve (real path, links followed) inside the paper folder and not
in `build/`; inputs are `.tex` and are checked recursively (depth ≤ 8, cycles skipped); figures are
`.pdf`/`.png`/`.jpg`/`.jpeg` (no `.eps`: its conversion needs a shell) from the paper folder or, for
`figures/<name>`, from the workspace's `results/figures/`.

**Links.** A section file or an `\input` file that is a link is refused — `file_link` (stage
`sanitize`, an error: the build stops before TeX, the `sources` gate fails), even when it points to
another file of the paper — as the writing job, the reviser and the section view refuse it
(`papers.file_link`, part 1 §1), so the build and the writing job accept the same files. The
sanitizer reads every TeX source through `files.read_bytes` (`O_NOFOLLOW`, a regular file only; a link
planted after the check is refused too). A section file that is a dangling link is a link, not a
missing section (`body_files` lists it, the sanitizer refuses it). A linked folder that stays inside
the paper (`\input{sections/more/c}` with `sections/more` → `chapters/`) is followed, as by
`files.read_text`; one that leads outside is `path_outside_paper`. Figures keep the rule above (real
path inside the paper folder or `results/figures/`): they are bytes for TeX, not text a model reads.

**What is scanned.** Refused tokens, environments, links and path syntax are checked on the **raw
text** — comments and verbatim text included. The scanner's idea of a comment can differ from TeX's
(for TeX a `%` inside `\verb|…|`, a verbatim environment or `\url{…}` is no comment, so
`\verb|%|\input{/abs}` would hide the `\input` from a comment-stripping check), and a refused word in a
comment only costs the author an edit. Only what needs files — following `\input`, finding figures,
missing files — uses the code view (`texscan.code_view`: comments, verbatim text and URL arguments
blanked, `%` in verbatim text and URLs not treated as a comment), so a commented-out `\input` of a
missing file is not an error, but a commented-out `\input{/etc/passwd}` is. Control symbols are
skipped, so `\\input` is a line break followed by the word "input".

**Why a token list is not enough.** TeX writes text into `build/` (`.aux`, `.toc`, `.lof`, `.out`) and
reads it back with `@` as a letter, so the sanitizer would have to foresee every way of spelling a
command as text; the review found three (`\begin{input}`, `\verb|%|`, `\string\i nput` through
`\addcontentsline`), all closed above and kept as tests (`test_review_exploits_never_reach_tex`). The
recorder check is the barrier that does not depend on the scanner
(`test_the_recorder_stops_reads_the_sanitizer_missed` switches the sanitizer off and the build still
fails, with `build/` deleted; `test_tex_recorder.py` does the same for XeLaTeX — a read TeX records
and a `pdf:fstream` xdvipdfmx would follow —, for a `\bibdata` BibTeX would follow, with and without
latexmk, and for a write). Below both: no shell escape and `openout_any=p`, verified by a real
compile (`test_engine_blocks_shell_escape_and_writes_outside`).

**Template mode** (template `main.tex` and its TeX files) is a lint, not a barrier — templates are
code the user installs: it refuses `\write18`, `\ShellEscape`, Lua, `\openin` / `\read`, PDF file
primitives, and unsafe paths in `\input`, `\include`, `\includegraphics`,
`\InputIfFileExists`, `\IfFileExists`, `\graphicspath` (codes prefixed `template_`). `\special` is allowed there, because
IEEE's class has it: pdfTeX reads no file for one, and with XeTeX the XDV check refuses every special that does.

**Printed URLs.** In an English pdfLaTeX paper, `\url`, `\nolinkurl` and `\path` can print the
individual bytes of a CJK character as unrelated glyphs. Even if the template loads its own CJK
support, `prepare` reports `missing_character` with the file, line and first such character in each
address, also with other delimiters (`\path|…|`). Use percent encoding in the source. The target of `\href` is allowed because only its
link text is printed. For `library.bib`, `cite.render_bib` percent-encodes non-ASCII characters in
a copy of each cited item's URL and DOI, preserving printable ASCII and existing percent escapes.

**Log parsing** (`texlog.py`): `file:line: message` errors (`-file-line-error`), `! …` errors with
the line of the following `l.<n>`, `unknown_value_key`; warnings `undefined_reference`,
`undefined_citation`, `duplicate_label`, `overfull_box` (with its amount, first and last line and whether
the box holds words), `underfull_box`, `float_too_large`, `page_too_tall`, `undefined_references_summary` (the file of a warning comes from TeX's `(file … )` nesting, a
heuristic; the words TeX prints below the message of a box are skipped, since they may hold parentheses); `.blg` of biber (`ERROR -`, `WARN -`) and BibTeX (`Warning--…`, `…---line N of file F`,
`I couldn't open …`); the page count from `Output written on …`.

A character no font can print is `missing_character`, recognised in LaTeX's `Unicode character …
(U+…)` error, the CJK fonts' `Package orange-cjk Error: No glyph for character <plane>/<code>` and
`Font C70/…/<plane>=… not loadable` errors (a whole plane, no single character), and **every**
`Missing character: There is no … in font …` line, including lines ending in `.` or `!`. The message
must start the line (after `! ` or `<file>:<line>: `), so the same words quoted from the paper do not count.
In all engines and languages, a lost character fails the build and `compile_build` removes
`build/main.pdf` so the incomplete PDF cannot be opened by mistake. The parser ignores `nullfont`
and invisible characters (control and format characters, spaces and variation selectors U+FE00–FE0F).
It reports a known character once across fonts and an unknown character once per font. A
`==> Fatal error occurred` line is kept only when it is the first error.

`build._place_character` uses the section file and line named in the log when available. Otherwise
the first match in `_printed_texts` (including units from `orange-values.tex`) gives the file and,
for a section, its line. If there is no match, the log's location is kept. Unless
`\tracinglostchars=3` adds one, XeTeX's lost-character line has no location, so the first occurrence
Orange names may differ from the one that failed. The key is the character and its code point
(`喆 (U+5586)`), or just the code point for a surrogate or a value above U+10FFFF. A font-plane error
names no character: the key lists up to five of that place in the plane, those outside GB 2312 if there
are any (the simplified font prints GB 2312 but for ― and ・), else the plane's range.
For `missing_character`, `missing_characters_truncated` and `cjk_support_missing` (§5), the writing report
(`writing_report.py`) prints the localized `papers.build.<code>` message.

## 6a. What the last build looks like (`layout.py`)

After a successful compile, `layout.examine` reads `main.aux`, `main.log`, `main.bbl` and `main.pdf` and
returns facts (`LayoutFacts`: `pages`, `issues`, `more`, `unchecked`), recorded as `format` of `paper.built`
and projected as `last_build.format`. They hold no word of the paper and no name: an issue is a code, the
kind of thing, its number or citekey, file and line, and amounts. The log is permanent and travels with an
exported project. A check that fails never fails the build; it is named in `unchecked` (`boxes`, `figures`).

**Pages.** `render_main(marks=True)` adds `layout.PAGE_MARKS` to the preamble, `\orangepart{back}` after the
sections, `{refs}` before the references, `{appendix}` and `{done}`. Each ends the part before it with a mark
`\orangemark{end|break|float}{<part>}{<page>}{x,y,top,left,\columnwidth,\textwidth,\textheight}` in `main.aux`, and
every float writes one with the part it began in: `\@endfloatbox`, which closes the box of every kind of float, is
wrapped, so sideways floats and those a template defines (`\newfloat`) count too. `\pdfsavepos` and a delayed
`\write` take the page and the position when the page is put out; the mark goes *before* the last vertical
space (`\lastskip` is taken back and repeated), else a page that is just full carries it to the next one.
Nothing on the page moves (`test_the_marks_change_nothing_on_the_page` compares the page contents); do not
use `\protected@write` (it takes the page number too early) and keep the `\par` before a float's mark.
`page_facts`: `text_end` is the page of the end of `main`, `main` the larger of it and the pages of its
floats, `with_references` also the parts `back` and `refs`, `used` the share of page `text_end` above the
end (two columns: half a page each). A mark `break` (the page or column was still empty: `\pagegoal=\maxdimen`), or one at
the top of a page or column, stands behind a break (`\clearpage`, or a page that is just full): the text ended on the page
before, and `used` is left out, because how far down is not known. The kind is needed besides the height: a float at the
top of the new page pushes the mark down. `\orangemark{on}` is written at the start: when a later mark is missing then, it was put out with no page,
because nothing followed it, and that part ends on the last page. LaTeX before 2020-10 and LuaTeX have no marks: the
pages are not counted. Not seen: a footnote of the last main page that runs on to the next one (the count is then
one page too low); a `\clearpage` at the end of the text while figures still wait for their place (`text_end` is then the last page of those figures, not that of
the text; the counted pages are right); a page that is just full behind a list or formula, when the next section has no heading and a
float at the top (one page too high; with a heading it is right); and the full-width floats of ACM's `sigchi-a` format, which close their box in their own way.
The sanitizer protects both names; the Word export has no marks.

**The end of a section.** In `build/`, every section file that `main.tex` reads, except the abstract, gets a
last line `\par`: TeX reports a wide paragraph only where it ends, which would be in the next file. So a
section that ends with a displayed formula has no empty line after it, text cannot run on from one
section file into the next, and a space that TeX used to put behind the last line of a section is gone (a nearly
full last line is spaced a little wider). Line numbers after the user's last line are set back to it.

**What sticks out.** A box that is at least 1 mm (`MIN_BOX_MM`) too wide, a float or a page that is too tall.
`_Sources.issue` names it: the innermost float around the last line of the report, also through the file that
`\input`s it (`tables/*.tex`), with the number `\newlabel` gives its last label, or, when the float has several
captions, the minipage, `subfigure` or `subtable` the box is in, with its own; a display, numbered only when it
has exactly one label, and never when TeX says that the box is `in paragraph` (the words before a display end at its
first line); else the last paragraph between the two lines, or that of the file it `\input`s last. A number is kept
only when it looks like one: a `\tag` may hold a word. In `main.bbl` it is the `\bibitem`
above the line (biblatex sets the list in `main.tex`: the entry is not known); in `main.tex` the title block, the
AI-use statement (`statement`), text of the template, or the abstract, whose last paragraph ends there. A box with words inside a float is text that is too wide
for its cell (`inner`), not the table for the page. One issue for each thing, the largest first, 30 kept
(`LAYOUT_ISSUES_KEPT`). Such a box is no longer a warning of the build; a smaller one still is `overfull_box`.

**Figures and fonts.** A walk over the page contents with pypdf. A PDF figure is recognized by the SHA-256 of
its drawing commands (pdfTeX and XeTeX keep them; every page of the file counts, for `page=2`), a PNG or JPEG by its
pixels. The PDF does not say which file or place a drawing comes from: when a file is shown in several places, or files
have the same drawing or number of pixels, the issue names the page and the files (`picture`). `small_text`:
the font size times the scale on the page, below 6 pt for at least a tenth of the characters;
`low_resolution`: below 150 dpi as printed; `font_not_embedded` and `font_type3` for the figure, or for the
`document`. These limits are common values, not the rules of one venue. The walk reads at most `_MAX_STEPS` drawing
commands, about 10 s (drawings nested in each other can ask for hours of work in a file of 2 KB), and no drawing above
6 MB or nested deeper than 8; what was left out, and a PDF figure of the sources that is not found in the PDF, puts
`figures` into `unchecked`.

`scaled` on a `small_text`: an `\includegraphics` of the figure has no `width=`. Such a figure is printed narrower when its file is
narrower, so drawing it again does not help before the paper gives it a width.

*A chart that Orange drew* (its `/Producer` says so) has its file in `chart` and the SHA-256 of that file in `chart_sha256`, and a
`font_not_embedded` of it also the `width_mm` of its `small_text`. The view turns that into `chart: {name, state, width_mm?,
papers?}` for a chart of `results/figures/`:

| `state` | |
|---|---|
| `redraw` | the clients offer `POST …/figures/{name}/redraw` with `width_mm` (§7): the printed width, or the least one that Orange can draw this chart in (`least_width_mm` in its `.chart.json`, 60 at least) when 7 pt there are still 6 pt in the paper. `papers`: the others whose sections show the chart; it changes there, too |
| `changed` | the file is no longer the one that was built: build again. By its SHA-256, so it is right without `build/` (an imported project) and after a rollback |
| `scaled`, `narrow` | no button: the paper must first show it with `[width=\linewidth]` instead of `scale=`, or wider; `width_mm` is the width to write there (52 mm at least, more for a chart with many runs) |

A chart that the paper has in its own `figures/` is the user's: no `chart`.

**The page head.** `title_suppressed`: Springer's class prints "Title Suppressed Due to Excessive Length" there when the title is too
long. It is looked for on pages 2 and 3; a `short_title` helps.

**The title block.** An overfull box of TeX in the part of `main.tex` before the first section is `too_wide` or `too_tall` of the kind `title`: a style with a title
block of fixed height (`\titlebox` in acl.sty) prints more authors than fit there over the text. What helps is fewer lines (leave the addresses out) or a higher block in the template's `main.tex`.

**Not checked**, and the page says so: overlaps, things that TeX does not report because they are centred or moved with
`\centerline`, `\makebox` or negative space, text inside pixel pictures, pictures inside a PDF figure, tables made
smaller with `\resizebox`.

**The view.** `PaperService.format_view` (`format` of `GET …/papers/{pid}` and of the build result) adds what is never
stored: what the pages mean (§6b), and `what` for each issue: the caption or the first 8 words (16 characters
in Chinese), read from `build/`, whose lines the issue counts, as long as its PDF is the recorded one (after a
rollback it is not), else from the paper's own file. The texts are
`papers.format.*`, used by the CLI (`_print_format`) and the web (`PaperFormat.tsx`).

## 6b. Venue, template and page limit

**The limit** (`PaperService.page_limit` → `layout.PageLimit`) is the paper's own (`[format] page_limit`), else the
venue profile's (`length.pages`, `counts`, `uncounted_sections`; VENUES.md §1). It counts for pages in the venue's
own format, so it is compared only when the template is an **official one of the venue**
(`templates.venue_templates`): the one whose id the profile names in `template`, or one with the venue in
`venues` of its `template.toml`, and for the paper's language. With several, the first is the automatic choice: the
one the profile names, then the later id (`conf-2027` before `conf-2026`). An own limit is also compared
with a template that is not linked to a venue, never with the two general ones.

**The verdict** (`layout.verdict`, pure, worked out on every read, so a corrected profile counts at once); the first
row that fits:

| Verdict | When | `state` |
|---|---|---|
| `outdated` | no facts (a failed build, one from before them), or they were counted with another template or other files of it, other uncounted sections or the other choice about the author names (§6c) than now | not compared |
| `not_counted` | the end of the main text is not known | not compared |
| `no_venue` / `no_limit` | neither venue nor own limit / no number anywhere (also: the profile cannot be read) | not compared |
| `general_template` | the template is `article-en` or `article-zh-cn` | not compared |
| `template_not_linked` | the venue's limit, and no official template of it | not compared |
| `counts_unknown` | the profile does not say what the limit counts, the main text is within it and all pages are not | not compared |
| `within` / `over` | the counted pages are at most / more than the limit; without `counts` only when that is so by every rule | `passed` / `failed` |

Without the facts that fit (`outdated`) the view has no pages and no issues: those of another template would mislead.
Next to the verdict it gives `venue {id, name, url}` (`name`: in the language of the project, not that of the client; `url`: where the profile says the official template is),
`limit`, `own_limit`, `profile_limit`, `counts`, `counted`, `uncounted` (titles), `text_within` (over, but only by a figure or table later than the text), and
`template`, `template_name`, `template_layer` of the paper as it is now.

**Sections that do not count** (`build.uncounted_sections`): the last sections of the paper that the profile names, as
long as no counted section stands behind them; `render_main` puts them behind the mark `back`. Recorded as
`pages.uncounted`. They stand before the references, so a profile can name them only when its limit counts the main
text or does not say what it counts (`venues.profile.error.uncounted_sections`).

**Changing them** (`set_format`; `PUT …/format`): `venue`, `template`, `page_limit`, `page_limit_counts`, `short_title`, `names`, only the keys
given; `null` removes one. `toml_sha256` of the file the client saw (`toml_file_sha256`) makes a later edit by hand
a conflict (409). The venue must have a profile, the template must be there, fit the language and be `ready` (§5a). A limit is
always written with what it counts: as given, else the rule the paper's own limit had, when the venue stays, else the
rule of the (new) venue's profile, else the main text. `page_limit_counts` without `page_limit` is refused, also in the
file. An older paper without the keys keeps its bytes. Only the user's own templates can be linked to a venue there (`PATCH …/papers:templates/{id}`
`{venues}`, `set_template_venues`; a venue that is added must have a profile, and nothing is written when the file would
not be valid); a project's `template.toml` is edited by hand, because it is shared.

**The self-check after such a change.** `sources_sha256` covers `paper.toml` and the template, but the reviewers judged
the text, for a venue. So when the latest round stood for the sources before, the venue is the same, and
the text and the figures are byte for byte those of before, `set_format` records `paper.review_accepted` with
`cause: format_changed` for the new fingerprint: no round is paid again for a page limit. A reason the user gave
earlier stays. A new venue, or a change made by hand in the file, makes the round outdated as before. So does leaving a template that is gone or broken: nothing can be
prepared with it, so there is no fingerprint to compare. A changed file of an official template, its `main.tex` too, changes only `template_sha256`: a new build, no new round. The user accepts the round for the current sources (`review/accept`), which costs nothing.

**A template that is gone or broken** (`papers.template_not_found`, `template_invalid`, `template_language`).
`Template.check` decides it for the gates, the jobs and the view: `template.toml` and the main file can be used, every
one of `files` is there, and the source check of a template (§6) finds nothing (`Template.findings`, which a build
reports too). The details of `template_invalid` (`reason`, and `file`, `line` … it names) are also the `problem` of its gate; each
client has the words for it in its language (`errors.papers.template_invalid.reason.<reason>`).
The paper still opens; its gates are `template_*` and those that need no template, and nothing else is shown as
passed. `format` is then there before the first build too, with the gate's name as the verdict, `state: failed` and
`problem` or `detail`, next to the pages of the last build. A folder that cannot be read is broken only for the papers that use it. The writing and the review job are refused before they exist (`check_writable`, `check_reviewable`): they would
pay for text and then fail to build it. An error of TeX in `main.tex` or in a file of the template is not
given to the compile fixer, which can only change sections.

## 6c. Author names (`anonymity.py`)

**The choice** (`anonymity.Names`): `[format] names`, else the venue (`author_names: hidden` in its profile). ICLR and NeurIPS
say `hidden`. Without a venue, or when the profile does not say, the names are printed.

**Left out** (`prepare(omit_names=…)`, `render_main`): TeX is never given a name, so no file it writes and no property of the PDF can
hold one. Nor is it allowed to write where a figure comes from (`build.NO_FIGURE_INFO`): pdfTeX and LuaTeX put the file name and the properties of each PDF figure beside it. `papers.tex.anonymous` ("Anonymous Authors", 匿名作者) stands in the author block of every style (§5a), without
affiliation, e-mail, ORCID or `\thanks`; authors whom the user wrote into the `main.tex` of a template of style `none` are taken out of it (`templatemap.without_authors`: the commands that the import took
out of the sample); the page head has no short authors (the cas classes get an empty `\shortauthors{}`, else they print "First
Author et al."). The acknowledgements are not read by TeX (`thanks`: a section or appendix whose name begins with `acknowledg`; its file is still copied to
`build/`), unless another section reads that file; the AI-use statement stays and is searched like the text. The gate `authors` still wants the real authors, and the Word export always prints them, with the acknowledgements.

**The search** (`anonymity.check`, called by `layout.examine` after a successful build) returns places, each once:

| Code | | What |
|---|---|---|
| `name_in_text`, `email_in_text`, `orcid_in_text` | blocks | in a section that TeX reads, or in the title, short title, keywords or statement of `paper.toml`: `file` and `line`. Only in the PDF (an e-mail address or an ORCID): `page` |
| `name_on_page` | blocks | in the PDF, and no place in the sources explains it: a macro, a figure, the template. `page` |
| `name_in_metadata` | blocks | in the properties or the XMP of the PDF; with `file`: in what a figure brings into it (the file in the project, `results/figures/…` or the paper's own). `_hidden` walks the finished PDF: `/Info`, every `/Metadata` (of a page, a picture), `/PieceInfo` (the private data of a drawing program) and the names of layers; also the head of a JPEG (UTF-8 or UTF-16). What only the file of a figure holds is not reported: it is not in the PDF |
| `name_alone` | blocks | a name of two Chinese characters that stands alone (`方程 (3)`, `高峰和低谷`): a name or a word, the user says it once. One place for the whole text, and one for what only the PDF has; `count` |
| `name_maybe` | hint | such a name inside other words (高峰流量), or a name of one Latin word; `count` as above |
| `thanks_printed` | hint | acknowledgements that are printed all the same: a heading in another section, or a file that another section reads |
| `link_may_identify` | hint | a link to GitHub, GitLab, Bitbucket, Hugging Face, ORCID or Google Scholar (`host`), to a page `/~name`, or with the full name in it |

A name is found in the usual orders (`Ada Lovelace`, `Lovelace, Ada`, `A. Lovelace`, `Lovelace, A.`), with accents, particles,
initials (also a middle one that `paper.toml` does not have), also across a line end and through `\textbf{…}`. Titles, degrees, suffixes and marks in `paper.toml` ("Dr.", ", MD", ", Jr.", `*`) are
no part of the name. `Ada Lovelace <ada@x.org> (Example University)` in `name` is taken apart when `paper.toml` is read (`PaperAuthor`); in "Ada Lovelace, Example
University" and "李雷，某某大学" each part that may be a whole name is searched for (`whole_names`). The sources come first, because they give a line; the PDF is the net below. A name in the PDF is explained when the letters next to it
are those next to one in the sources. **The reference list is not searched** (`_reference_list`: from its heading, or from the top of its first page
when no heading is known, to the appendix): citing your own work is allowed, and in "F. Li, Y. Wu" nobody is called Y. Li. So a figure that TeX puts
between the references is not searched either. Not found, and said on the page: names in that list, the authors' affiliations, a
family name alone or without its particle (Jan Berg for Jan van der Berg), another spelling (李伟 as Wei Li), names in pixel pictures, "our earlier work [3]".

**What is recorded** (`LayoutFacts`): `names` (`print` / `omit`), `names_in_pdf` and at most 50 `places` (`NAME_PLACES_KEPT`, those that
block first; `more_places`). A place has no word of the paper and no name, except that a file is called by its name: who names a figure or a section after
an author has that name in the log of the project (here, and as `key` of §6a). `author` is the number of the author in `paper.toml`, `hash` the SHA-256 of its code,
file, name and sentence, and which of them it is when the sentence names the author twice (`name_alone`, `name_maybe`: of code and name). When the search fails, `names` is in `unchecked`; without authors in `paper.toml` there is nothing to search for (`authors`). `names_in_pdf` is false when the names are to be printed and the first two pages do not have
them before the first heading: the template hides them (ICML, ACL); `null` when not even the title can be read there.

**The gates** (§8). `names_printed` looks only at the setting and the venue, not at the build. `not_anonymous` counts the blocking places that were not
accepted. Both are accepted with a reason (`accept_format`, `POST …/format/accept`): the first for this venue and this setting,
the second for exactly the places of the last build, by hash. A place that moves to another line stays accepted; a new sentence does
not, but a word that was accepted (`name_alone`) is, wherever it stands. Blocking places that were only counted are accepted by their number (`more`): one more asks again. `revision` makes the
acceptance one of what the client showed.

**The view** (`author_names` of the paper and of `format`): `setting`, `venue`, `blind`, `case`, `accepted`, `outdated` (the last PDF has the
other choice, or was built with other files of the template; `hidden` is then not said, for it was true of that PDF), `acknowledgements_left_out`; for `hidden`, `switches` and `main`: the lines of the template that decide, and its
file on this computer. Orange never changes them. `format.places` adds `blocking`, `accepted`, the `name` of the author, read from `paper.toml`, and `words`, the
place with a few words around it: read again from the section for each view (`words_at`), so that two places in one line can be told apart, and never recorded. A place only in the PDF has none.
A `name_maybe` counts as accepted when the same name alone is. `orange paper export-word`
and the box Word say that the Word file prints the names when the PDF does not.

## 7. AI-use ledger, disclosure, figures

`papers/<ID>/ai-use.jsonl` (append-only, under the paper's lock, fsynced; malformed lines skipped):
`{schema_version, id, target: section|outline|code|figure|review, ref, model, prompt_id, prompt_version,
date, action: generated|revised|reviewed, script?, note?}`. A `review` / `reviewed` entry is one answered
reviewer or area-chair call of a self-check round (`ref: reviews/round-<N>/review.json`; part 3 §5a). Those entries are
**left out of the generated statement** and of its fingerprint: a reviewer writes no text of the paper.
A venue that asks for any use of AI needs the authors' own sentence (`[disclosure] statement`). `PaperService.record_ai_use` and
`write_section(…, ai_use=…)` write it; a `paper.ai_use_recorded` event mirrors each entry. It is
appended to (`files.append_line`) and read through `papers/files.py`: an `ai-use.jsonl` that is a link
is refused (`papers.file_link`) — never appended to, never read into the statement (part 1 §1).

**Figures** are never produced by generative models (D11c). A `figure` ledger entry must name the
plotting `script` the model wrote or revised (`papers.generated_figure_forbidden` otherwise): the image
itself comes from code. Every included figure needs `<file>.provenance.json` (or
`<stem>.provenance.json`): `{generator: code|author, script (code), ledger_entries, runs, sha256}`.
`code` is a plotting script over the ledger (`figures.write_provenance`, the only way Orange records a
figure; inputs from `PaperService.figure_inputs()`): it must name at least one ledger entry or run,
and each must exist and not be void — `write_provenance` raises `papers.figure_inputs_invalid`
(`details.reason`: `no_ledger_link`, `unknown_run`, `void_run`, `unknown_entry`) and the build refuses
such a figure (`figure_provenance_invalid`, detail `ledger_<reason>`). `author` is an illustration the
human author drew (no ledger link). Any other generator is refused
(`figure_generated` when it names a generative model, else `figure_provenance_invalid`), as is a
missing file (`figure_provenance_missing`) or a changed image (`figure_provenance_mismatch`). The
build stops at stage `figures`.

**Figures and tables of the workspace** (`orange_core.results`, plan §5.10 "从账本一键生成图表", §5.11; REST
`/figures`, `/charts`, `/tables`; CLI `orange figure …`, `orange table …`). Files only, no events (like a paper's
files); `results/ledger.jsonl` is never written here. *Orange charts* (`ResultsService.generate_chart`,
`ChartSpec`): `bar` (one group per run or per run label, one bar per metric) or `line` (x a numeric run label);
values are selected from the ledger (`results/select.py`: explicit runs must not be void — `run.not_citable`
otherwise —, without runs every citable run that has a metric; several splits for one run and metric without a
chosen split → `results.ambiguous_values` with `details.splits`; several seeds → mean ± sample standard
deviation; at most 6 metrics, 40 runs). `width_mm` (60 to 200, absent: 127) is the width in the paper: letters, lines and
margins keep their size, the plot takes what is left (`charts._frame`), titles and names of axes that are longer than their side of
the chart are broken into lines, and a chart that has no room for its runs or names is refused (`results.chart_too_narrow`,
`details.min`). Without a width a chart looks as in version 1 apart from such titles and names (golden files in
`tests/results/golden/`), and it is never refused: about 40 runs with a long y name make it some millimetres wider. The drawing is Orange's own (`results/draw.py`: a few vector primitives
to PDF 1.4 and SVG, Okabe–Ito colours, no new dependency). The PDF embeds `content/fonts/OrangeChartSans.pfb` whole, 29 KB
in each chart: the ASCII characters of TeX Gyre Heros, which has the widths of Helvetica (GUST Font License, a new name as
the license requests; `scripts/build_chart_font.py`, `--check`). It writes no author into the PDF. Text is printable ASCII
(metric names / label values that are not become `m1` … / `v1` … with the warning `label_ascii_fallback`; a
non-ASCII title or axis label is refused — captions belong in the paper). Same spec and entries → byte-identical
PDF and SVG. Written, by one request at a time: `results/figures/<name>.pdf` + `.svg` (preview) + `.chart.json` (spec, the least
width the chart can have, and the plotted values with their entry ids) + `.pdf.provenance.json` through `figures.write_provenance` (`generator: code`,
`script: "orange:chart@2"` — a built-in name, the spec being in `.chart.json`; 1 had no embedded font —, the runs and entries), so the
build checks it like any code figure. *Drawing a chart again* (`redraw_chart(name, width_mm=)`, `orange figure redraw`): from
the spec in `.chart.json` and exactly the ledger entries of the provenance, so a run imported later does not change what the
paper says about the chart; refused (`results.chart_not_redrawn`) unless the provenance is `ok`. The bytes of the figure are part
of the paper's sources (`sources_sha256`), so a finished self-check asks again, also in other papers that show it. If Orange is
stopped between the picture and its provenance, the chart is a `mismatch`: it is drawn anew with `overwrite`. *Registration*
(`register_figure`): the user's own image under `results/figures/` (PDF, PNG, JPEG, ≤ 200 MB) gets a provenance
file — `code` with a workspace-relative script (its SHA-256 is recorded; `list_figures` reports
`script_changed`) and runs / entries, or `author`; a generative generator is refused as before. *Tables*
(`generate_table`, `TableSpec`): `results/tables/<name>.tex` (a bare `tabular`; every cell `\ov{<key>}` of one
ledger entry with the paper's key scheme `values.ledger_keys`, `--` for a missing value, never a derived
number) + `.csv` + `.tex.provenance.json`; with `paper` also `papers/<ID>/tables/<name>.tex`, refused
(`results.table_value_not_in_paper`) unless every key is one of the paper's values, so `\input{tables/<name>}`
passes lint-numbers. A user's own figure or table is never overwritten; Orange's only with `overwrite` or a redraw
(`results.figure_exists` / `results.table_exists`). `list_figures` / `figure_detail` give each image's
provenance status (`ok`, `missing`, `invalid`, `mismatch`, `generated`) with the runs and their marks; the
preview endpoint serves an Orange chart's SVG or a PNG/JPEG (`results.no_preview` otherwise; SVG with
`Content-Security-Policy: sandbox`).

**Disclosure** (`aiuse.build_disclosure`), in the paper's language (catalog `papers.disclosure.*`):
one sentence per model listing what it drafted or revised (sections by heading, figure plotting code,
code, outline); a sentence naming the models that explored and assessed the research points the
paper builds on (their `provenance.models` and reasoning reviewers); the authors' responsibility;
"generative AI tools are not authors"; "no figure was created or altered with a generative AI model".
It is included whenever something was recorded, the venue requires a statement
(`ai_policy.disclosure_required`) or the authors wrote one. Orange knows only its own ledger and
never asserts that no tool was used: with nothing recorded and a requirement, the authors' own
statement from `paper.toml` `[disclosure] statement` is used as written (LaTeX-escaped); without one
the statement is a `\todo{…}` asking for it (`Disclosure.needs_statement`, build warning
`disclosure_missing`, gate `disclosure_missing`). An author statement given while something was
recorded is added after Orange's sentences.

Placement from the venue profile's new optional field `ai_policy.disclosure_placement`
(`acknowledgements`, `methods`, `dedicated_section`, `submission_form`, `cover_letter`; empty or no
policy → `dedicated_section`): acknowledgements → `\orangedisclosure` in the acknowledgements;
`dedicated_section` → an unnumbered section right before the references; `methods` → the author puts
`\orangedisclosure` into the method section (warning `disclosure_not_placed` and a gate until it is
there; the control word counts only in the code of a body file — not in a comment or verbatim text —
and Orange accepts it in **any** body section: it cannot tell which section is the method part of a
survey or a position paper); `submission_form` / `cover_letter` → `submission/ai-disclosure.txt`, written whenever a
statement is included. Built-in profiles: ICLR `dedicated_section` + `submission_form`, JCP
(Elsevier) `dedicated_section`, NeurIPS `methods` — taken from the policy summaries already in the
profiles (same source and review status as `ai_policy`).

## 8. Gates of the submittable state

`PaperService.gates(pid)` (read-only; `GET …/papers/{pid}/gates`) — `mark_submittable` is refused
(`papers.invalid_transition`, reason `gates_failed`, `details.failing`) unless all pass:

| Gate | Fails when |
|---|---|
| `authors` | `paper.toml` names no author |
| `lint_numbers` | a number of the body does not come from the ledger |
| `citations` | a citation fails the gate |
| `retractions_unchecked` | a cited, citable entry with a (non-arXiv) DOI had no successful retraction check in the last 7 days (`items`: the citekeys; `docs/dev/REFERENCES.md` §3). Marking the paper submittable re-checks the cited entries first, so it fails only when the check cannot run (offline, sources down) |
| `todos` | a `\todo{}` is open |
| `sources` | a body file is unsafe, a figure lacks valid provenance or a listed section is missing |
| `venue_profile_missing` | `paper.toml` names a `venue` whose profile cannot be read here (`items`: the venue id; also blocks writing with `papers.venue_profile_missing` and skips self-check revision with stop reason `venue_profile_missing`) |
| `ai_text_prohibited` | the venue's `ai_policy.ai_text_allowed` is `false` and `ai-use.jsonl` has a `generated` / `revised` `section` entry for a section the paper still has, dated after `[disclosure] ai_text_rewritten_on` (or with no date set; `items`: the section names) |
| `ai_text_rewrite_future` | the venue's `ai_policy.ai_text_allowed` is `false` and `[disclosure] ai_text_rewritten_on` is later than today in both local time and UTC (`items`: the ISO date; `paper.toml` itself stays valid) |
| `disclosure_not_placed` | the venue wants the statement in the method section and it is not there |
| `disclosure_missing` | the venue requires a statement, nothing was recorded and `paper.toml` has none |
| `build` | there is no successful build |
| `build_outdated` | the inputs changed since the last successful build (`sources_sha256`) |
| `undefined_citations` / `undefined_references` | the last successful build left `[?]` / `??` in the PDF |
| `review_missing` | no pre-submission self-check round was finished and the user did not waive it (part 3) |
| `review_blockers` | the latest finished self-check round has blockers the user did not accept (`items`, `round`) |
| `review_outdated` | the sources changed since the latest finished self-check round reviewed them, and the user did not accept that round for the current sources (`round`) |
| `pages_over_limit` | the verdict of §6b is `over` (`count`, `limit`, `counts`, `own`, `items`: the venue's name) |
| `format_unchecked` | the pages could be compared with a limit, or the author names are left out, but the last build does not say it for the rules of now (not listed next to `build_outdated`, which asks for the same); with `detail: names`: the PDF could not be searched for the names |
| `names_printed` | the venue reviews blind and `[format] names = "print"`, and the user did not accept that (§6c; `items`: the venue's name) |
| `not_anonymous` | the names are left out, and the last build found places that show who the authors are and that the user did not accept (§6c; `count`) |
| `template_missing` / `template_invalid` / `template_language` / `template_not_ready` | the paper's template is not on this computer / cannot be used / is not for the paper's language / was added, and its trial paper does not build or its files changed since (§5a; `problem`: `failed`, `changed`) (`items`: the template id; `problem`; `detail`: the language). Citations, `\todo`, sources, disclosure and whether build and self-check are current are not checked then |

What was not compared with a limit does not block: the checklist, the message after marking and the CLI say so
with the sentence of the verdict. `build_outdated` also covers changed files of the template (`template_sha256`).

The gates are checked when the paper is marked; afterwards §2 applies (a build of changed sources
moves it back to `revising`, `show` lists the gates it fails now).

## 9. API and CLI

| Method & path | CLI | Purpose |
|---|---|---|
| GET `/workspaces/{ws}/papers?all=` | `orange paper list [--all]` | papers (archived only with `all`) |
| POST `/workspaces/{ws}/papers` | `orange paper new "<title>" [--type] [--paper-lang] [--venue] [--template] [-p P7] [-e E1] [-r R3] [-a "<name>"] [-k kw] [--prefix W]` | create → 201 detail |
| GET `/workspaces/{ws}/papers:templates?venue=&language=` | `orange template list` | templates of all layers, with `state` and the `papers` of this project that use them; with `venue` each has `official` (for papers in `language`), the automatic choice first |
| POST `/workspaces/{ws}/papers:templates` `{name, content_base64 \| files, venue?, title?, sample?, replace?}` | `orange template add PATH [--venue V] [--name N] [--sample FILE] [--replace]` | §5a: add and try, synchronous, some seconds → 201 `{template, report}`, also when the trial fails (CLI exit 1). `files`: `[{path, content_base64 \| null}]`, null for a file that is only named. 409 `papers.template_choose_sample` (`candidates`), `papers.template_exists` (`papers` that use it) |
| GET `/workspaces/{ws}/papers:templates/{id}`; GET `…/sample` | — | a template with its report; the PDF of its trial |
| POST `/workspaces/{ws}/papers:templates/{id}/trial` | `orange template update ID --try` | try again |
| DELETE `/workspaces/{ws}/papers:templates/{id}` | `orange template remove ID [--yes]` | remove one of the user's own; papers that use it keep their last build |
| PATCH `/workspaces/{ws}/papers:templates/{id}` `{venues}` | `orange template update ID --venue V…\|--no-venue` | of which venues a template of the user's own folder is the official one (404 for a project's or built-in one, and for an added venue without a profile) |
| PUT `…/papers/{pid}/format` `{venue?, template?, page_limit?, page_limit_counts?, short_title?, names?, toml_sha256?}` | `orange paper format W1 [--venue V] [--template ID] [--page-limit N\|none] [--counts main_text\|with_references\|all] [--short-title TEXT\|none] [--names auto\|print\|omit]` | §6b, §6c → detail; the CLI shows the format and the limit without options, says when nothing changed, and takes a venue's official template along when `--template` is not given |
| POST `…/papers/{pid}/format/accept` `{gate, reason, revision?}` | `orange paper accept-format W1 --gate names_printed\|not_anonymous --reason "…"` | §6c → detail; 409 `papers.format_nothing_to_accept` when the gate is not open |
| GET `/workspaces/{ws}/papers/{pid}` | `orange paper show W1` | paper, `toml` (or `toml_error`), `files`, `actions`; `toml_file_sha256`, `page_limit {pages, counts, own}`; `format` (what the last build looks like, §6a and §6b; `null` before the first build, unless the template cannot be used); `author_names` (§6c); `failing_gates` for a submittable paper (and failing venue-policy gates for active non-submittable papers; omitted for `cancelled` and `archived`); `ai_use_error` (`papers.file_link`, `ai_use_entries: 0`) when `ai-use.jsonl` is a link |
| POST `…/papers/{pid}/values` | `orange paper values W1` | regenerate; `{values, runs, excluded, unused_formats, file}` |
| POST `…/papers/{pid}/lint-numbers` | `orange paper lint-numbers W1`, `orange lint-numbers W1` | `{ok, files, findings, raw, keys_used}`; CLI exit 1 on findings |
| POST `…/papers/{pid}/cite-check` `{recheck_retractions?: true}` | `orange paper cite-check W1 [--no-retraction-check]` | `{ok, submittable, cited, bib_keys, findings, errors, warnings, todos, bib, retractions, retractions_error?}` (the retraction re-check made first; `null` when nothing needed it; a re-check that could not run never fails the call); CLI exit 1 on errors |
| `/workspaces/{ws}/references…` | `orange ref list\|show\|add\|from-point\|confirm\|remove\|check-retractions\|fetch\|text` | the reference library outside the writing job (`docs/dev/REFERENCES.md` §7) |
| POST `…/papers/{pid}/build` | `orange paper build W1 [--engine auto\|texlive\|docker\|tectonic] [--timeout 180]` | build result (200 also when it fails: `ok`, `stage`, `errors`, `warnings`, `pdf`, `log`, `engine`, `bibliography`, `disclosure`, `format` as in the paper); CLI exit 1 on failure; the SDK waits `timeout_s + 120` |
| POST `…/papers/{pid}/word` `{csl?, reference_doc?, timeout_s?}` | `orange paper export-word W1 [--csl ID\|PATH] [--reference-doc PATH] [--timeout 120]` | one-way Word result (200 also when it fails: `ok`, `stage`, `file`, `sha256`, `bytes`, counts, style, `layout_ignored`, errors and warnings); no pandoc → 424, bad options → 422, parallel export → 409; CLI exit 1 on failure; the SDK waits `timeout_s + 120` |
| GET `…/papers/{pid}/word` | — | the last `export/word-report.json` (404 when there is none) |
| GET `…/papers/{pid}/word/file` | — | the last successful DOCX, served only when its bytes have the recorded SHA-256 (attachment, `nosniff`; 404 `papers.not_found` with `reason: no_word` otherwise) |
| GET `…/papers/{pid}/gates` | (shown by `mark submittable` when refused) | failing gates |
| POST `…/papers/{pid}/mark` | `orange paper mark W1 confirm-outline\|submittable\|reopen\|cancel\|resume\|archive\|restore [--reason]` | `{action, reason?, revision?}` → detail |
| GET `…/papers/{pid}/pdf` | — | the last successful PDF: the bytes whose SHA-256 that build recorded (404 `papers.not_found` otherwise, also without a recorded hash) |
| GET `…/papers/{pid}/build/log` | — | `{log, bytes, truncated, stage, ok, file, running}`: the last 256 KiB of `build/main.log` of the last build; `log: null` when that build stopped before TeX ran (the file would be an older build's), when there is none, when it is a link, and while a build of the paper runs (`running: true`: the per-paper build lock is held, and the file is that build's partial log, not yet checked by the recorder) |
| GET `…/papers/{pid}/sections` | — | `{items: [{name, kind: section\|appendix, file, exists, link, written_by_orange, bytes, sha256}]}` in reading order (every `sections/*.tex` when `paper.toml` lists none); `link: true` (and `exists: false`, nothing read): the file is a link (§1) |
| GET `…/papers/{pid}/sections/{name}` | — | `{name, kind, file, exists, text, bytes, truncated, sha256}` (at most 512 KiB, read-only); not a section of the paper → 422 `papers.section_invalid` (`details.reason = unknown`); a link or a file outside the paper folder → 422 `papers.file_link` (`details.file`, `details.reason = link`; §1) |
| GET `…/papers/{pid}/ai-use` | — | `{items: [ledger entry], disclosure: {include, required, placements, in_paper, outside, recorded, needs_statement, text}, file, submission_file}`: the statement the next build typesets, computed by `prepare` (nothing written); an invalid `paper.toml` → `disclosure: null` + `disclosure_error` |

In a read-only workspace, `values` (write), `build`, `export-word` and `pack` are refused, and `cite-check` still
runs but does not write `library.bib`.

Every message is localized (`papers.*`, `errors.papers.*`, `cli.paper.*`, en + zh-CN); findings
travel as codes with arguments.

## 10. Tests

`packages/orange-core/tests/papers/`: `test_paper_states.py` (every status × action),
`test_anonymity.py` (names left out and the search for them, §6c), `test_paper_project.py` (creation, refusals, AI authors, paper.toml sync and validation, rebuild,
marks and gates, writing hooks, AI-use), `test_values.py`, `test_lint_numbers.py`,
`test_cite_gate.py` (also locators, every cite command, verbatim), `test_sanitize.py` (malicious
inputs including `\tracinglostchars=0`, environment tricks, name builders, links, verbatim / comment
tricks on raw text, paths, a section or `\input` file linked inside the paper refused, template mode),
`test_tex_build.py` (discovery order, Docker never pulled, argv, clean environment including `MKTEXTFM=0`
locally and in Docker, log parsing including missing characters, planes, keys, `nullfont`, invisible
characters, deduplication across fonts, invalid code points, period-terminated lines, lost characters
in the head of a cut log and fatal summaries, the recorder rules, Tectonic refused, the review's
exploits never reaching TeX,
`SOURCE_DATE_EPOCH` from the paper only (never the user's shell; Docker too), a build step executed
again recording what `build/` holds — the same PDF once, another PDF under `<key>:rev<n>` and served,
a failed build then fixed —, and real compiles: shell escape and outside writes blocked, timeout, the
recorder file of every pass kept (latexmk and plain passes), the recorder stopping a read with the
sanitizer switched off, an English paper with citations, values and a figure, unsafe sources never
reaching TeX, the macro failing on an unknown key, a Chinese paper with GB/T 7714, an English paper
with a Chinese title, authors, affiliation, distinct keyword, heading, `\textbf` and a cited Chinese
reference (every glyph printed once, the same PDF twice), Chinese in labels, link targets
and `\MakeUppercase`, raw Chinese in math rejected and `\text{…}` extracted, Chinese `\todo` markers
in prose, formulas, `align` cells and headings, a character no font has reported with
its place (an author name in `paper.toml`, a Hangul character in a section of a Chinese-titled paper, a
Vietnamese character in a section of an English paper), the incomplete zh-CN PDF removed, the
submittable state following the sources and blocked by `??`, two builds of the same sources byte-identical with
pdfLaTeX / XeLaTeX (English / Chinese template; the fixed `/ID`, `/CreationDate` and `\today` the
paper's creation time) and with LuaLaTeX at the engine), `test_layout.py` (§6a: the page of the last text at 20 heights near the foot of a
page, in one and two columns; the page contents with and without marks; what counts and what does not, with every kind
of float; every last paragraph with its file and line; each kind of thing named once; figures and fonts as printed; what
is too much to read; the verdicts row by row; no word of the paper in the event; older and damaged events),
`test_paper_format.py` (§6b: settings, conflicts, the gates, the self-check after a change, a missing, damaged and
changed template, official templates, old events, the compile fixer), `test_templatefiles.py`, `test_templatemap.py` and
`test_templatestore.py` (§5a without TeX: archives, folders, the mapping of samples of our own, storing and recovery),
`test_template_trial.py` (§5a with TeX: small classes of our own, each with one property of a publisher's class, and the
classes of TeX Live where they are installed; no publisher's file is in the repository, and a test that needs one is run by hand), `test_tomledit.py` (the other bytes stay), `test_tex_recorder.py` (the recorder rules
one by one: trees that are the root, the home folder or a parent of it, or hold the paper; whole-folder
containment; real paths through links; every refused written suffix in any case; the font folders;
records that cannot be checked — empty, `PWD` only, relative, missing or foreign `PWD`, unknown or NUL
lines, unreadable —; a case-insensitive file system (skipped on a case-sensitive one); the XDV
allowlist, pictures, fonts and structure; BibTeX `.aux` names and biber `.bcf` data sources, refused
before the program runs; the wrapper never keeping an old record; the XeLaTeX and BibTeX command
lines; `compile_build` failing closed — no record, a pass without one, a write, an invalid record, a
refusal, more than 20 violations without log text, an error inside the check, Docker not recorded —;
the PDF served only with its build's hash; and real builds with the sanitizer off: XeLaTeX with a
figure, then a read and a `pdf:fstream`, a `\bibdata` with and without latexmk, a write of
`orange-values.tex`, an ordinary XDV file passing), `test_aiuse_templates.py` (also the fixed `/ID`
of `main.tex`), `test_cjk.py` (template detection, units of used and unused values, math-safe `\todo`,
plain English `main.tex` byte-identical, conditional traditional font checks, printed URLs and
`\href` targets, bibliography URL encoding, bilingual advice, `_place_character`'s three
branches; the writing report localizing the character errors);
`packages/orange-server/tests/core/test_papers_projects_api.py`;
`packages/orange-cli/tests/cli/test_cli_paper_projects.py`. Tests that compile carry a marker
(`orange_core.testing_tex`, loaded by the root `conftest.py`): `@pytest.mark.needs_tex` (also
`needs_tex("xelatex")`, `needs_tex("lualatex", "luaotfload-tool")`) is skipped where `latexmk` /
`pdflatex` or a program named is not on `PATH`; `@pytest.mark.uses_tex` runs without TeX too and
checks the build where TeX is installed (`if tex_installed():` — the writing and review jobs, the
replay tests, the demo server jobs, the provenance set). With `ORANGE_REQUIRE_TEX=1` none of them can
pass by not running: missing programs fail the test, a marked test skipped for any other reason is
reported as failed, and a test module skipped as a whole is a collection error. The `python` CI job
(`ubuntu-latest`, `macos-latest`) installs no TeX, so `needs_tex` tests skip there; the **`tex` job**
(`.github/workflows/ci.yml`, `docs/dev/CI.md` §2) installs TeX Live from Ubuntu's archive (24.04: TeX
Live 2023) and runs exactly the marked tests with `ORANGE_REQUIRE_TEX=1`, then
`evals/run.py provenance --runtime demo --offline` with every paper built and read from its PDF. Which
tests compile was checked on 2026-11-29 by recording every TeX command of the whole fast suite: 57
cases, all marked. Run locally: `ORANGE_REQUIRE_TEX=1 uv run pytest -m "needs_tex or uses_tex"` (58
cases, 167 s on the development Mac, TeX Live 2026; the Chinese tests there exercise the `gbt7714`
fallback because biber does not start, §5). The `tex` job installs biber (Ubuntu's `biber` package, matching
the archive's biblatex), so there the Chinese template takes its first choice, biblatex-gb7714-2015 with
biber, and `test_a_chinese_paper_builds_with_biber_and_gb7714_2015` (`needs_tex("xelatex", "biber")`)
asserts that path. `orange_core.testing_tex` treats a biber that is installed but does not answer
`--version` as missing, so that test skips cleanly on the development Mac and fails in the `tex` job if
biber cannot start there. A new test that compiles needs one of the markers, or the `tex` job does not run
it. Builds in the TeX Live Docker image are marked `needs_docker_tex` (run only where `docker` answers and
the image is present; with `ORANGE_REQUIRE_DOCKER_TEX=1` a skip is a failure) and run in
`.github/workflows/tex-docker.yml` (`packages/orange-core/tests/papers/test_tex_docker.py`).

## 11. Word export

`orange paper export-word W0001` and **Export to Word** on the paper page write
`papers/<ID>/export/<ID>.docx` and `export/word-report.json`. **This is one-way: LaTeX stays the only
source. Edits made in Word do not come back into Orange.** The export changes neither the paper's
status nor the submittable gates, and does not touch `build/`.

Pandoc is an external program the user installs (GPL; no binary, Python package or GPL-derived
reference DOCX is bundled). Orange requires **pandoc 3.1 or newer with Lua support**; the export as it
is described here has run with 3.9.0.2 only. `papers.pandoc_not_found` (424, `details.reason`: `missing`, `too_old`, `no_lua`)
carries install commands for macOS, Debian/Ubuntu and Windows. `orange doctor` reports the same
states (`pandoc`; missing is informational because the feature is optional). Orange otherwise works
without pandoc.

### Pipeline

1. `PaperService.export_word` validates the options and finds pandoc, takes the per-paper `word`
   lock, then calls the same `_prepare` as a PDF build: sanitizer, citation gate, lint-numbers,
   figure provenance and AI-use disclosure. Gate errors return `ok: false` with the build's stage
   and codes, without a DOCX; build warnings stay in the Word report. No TeX engine is needed.
2. `wordtex.flatten` renders an Orange-owned minimal article template with `render_main` (the title,
   authors, abstract, keywords, body, disclosure, references and appendix in the PDF's order). It
   joins the checked `\input` files to depth 8, rewrites the text (below), and keeps
   `line_map: flat line → workspace file:line`. The venue preamble and its TeX macros are not given
   to pandoc. The bibliography print command becomes a section title and the `orange-refs` marker.
3. `worddoc` patches pandoc's default `reference.docx` in memory, validates custom DOCX files and
   later checks the printed text of the result. `word` writes only the required inputs into a fresh
   0700 temporary folder: `main.tex`, `references.json`, optional `style.csl`, `reference.docx`,
   `word_filter.lua` and `fig-N.png|jpg`.
4. One pandoc process runs with an argument list (never a shell command), `--sandbox`, an empty
   `--data-dir`, a clean environment from `engine._base_env()` plus the paper's
   `SOURCE_DATE_EPOCH`, stdin closed and output to files. The process has a wall-clock limit and is
   killed with its process group on timeout. The temporary folder is removed on success, failure
   and timeout.
5. `check_reference_docx` requires a ZIP with `word/document.xml` and `word/styles.xml`, at most
   20 MiB packed / 100 MiB unpacked and no macro part. `wordfinish.finish` then puts right what pandoc cannot
   write ("The finished file" below); the checks that follow see its result. `missing_passages` compares the source's
   printed token n-grams with `document.xml` and `footnotes.xml`: dropped sentences, cells and
   captions become `text_missing` warnings (at most 50, then `text_missing_more`). Words inside a command
   that pandoc's log already names as skipped get no second entry. The warnings of stage `word` come first
   in the report and the event, before those of the paper checks. Two exports of unchanged sources with the same pandoc produce the same DOCX bytes.
6. The service writes the DOCX and report atomically without following links, then appends
   `paper.word_exported` under the same lock. A failed export leaves an older DOCX in place, but the
   new report and event describe the failure. `word_bytes` serves only bytes whose SHA-256 equals
   `last_word.sha256`, read once with `O_NOFOLLOW`.

`papers.word_running` (409) refuses a parallel export. `papers.word_option_invalid` (422) names
`details.field` (`csl` or `reference_doc`) and `details.reason`. A custom CSL is an absolute / `~`
path to a regular, non-link file of at most 1 MiB: UTF-8 XML without DOCTYPE/ENTITY, with a CSL
`style` root, and no `independent-parent` (the parent is named when one is refused). Custom DOCX
paths follow the same no-link and size rules and the package checks above. User paths never appear
in the event, report or DOCX: those record `csl: custom` and `reference_doc: custom`.

### Rewrites before pandoc

pandoc drops much of what it does not know without a word. Orange therefore makes the structure
explicit itself, in six modules:

| Module | Task |
|---|---|
| `wordscan` | One text with the origin of every line. Comments go; verbatim text, inline code, addresses and kept definitions become one private character each, so no rewrite can see into them. `Source.edit` is the only way to change the text: it keeps neighbours apart (`\bf` + `words` or `在`, `\\` or `\item` + `[95\% CI]`), makes no blank line and keeps the lines right. All reading (arguments, calls, environments, formulas, cell and row ends) is here too. |
| `wordmacros` | One pass from left to right over the macros, as TeX reads them, with groups, table cells and conditions; before it, trial passes that tell which words are conditions. |
| `wordunits` | The units of siunitx as symbols. |
| `wordnumbers` | One walk that counts as LaTeX does, gives every `\label` the thing it stands for and leaves a private character at each counted thing. |
| `wordtables` | Each outermost table is taken out, worked on alone and put back. |
| `wordtex` | The passes (`_PASSES`, in the order they run), each of which makes one kind of construct explicit and prints the numbers `wordnumbers` found. |

A pass describes its changes as edits and never pads them. **A rare construct gets a report entry, not a
case of its own**: what no pass knows stays as it is, and pandoc's log or the coverage check names it.

* **Macros.** All of them are expanded and their definitions removed: macros, own environments,
  `\newcolumntype` (also inside `*{n}{…}`), `\DeclareMathOperator`, `\DeclarePairedDelimiter`, and `\NewDocumentCommand` and its kin
  with plain arguments (`m`, and one `O{…}` in front), for environments too. An environment started by its commands (`\theorem … \endtheorem`,
  the usual recipe for one of a theorem with a number of its own) is read as `\begin{theorem} … \end{theorem}`, but only when an `\endtheorem` ends it in the
  same group: a loose `\center` stays a command. None is left to pandoc, so no pass has to know what a
  macro may hide. Only the forms of numbers (`\thetable`, `\labelenumi`) stay, for `wordnumbers`, with their conditions decided (`form`), and two private
  characters show it where the group of an own environment begins and ends. A
  definition holds to the end of its group, environment or cell. The space of `\xspace` is a private character too, until the
  formulas are known: in one it is nothing. The lines of a `\makecell` and its kin are cells, too. Behind a `\centering` a `\\` may end a line of its cell or the row: what was set in the
  cell before it is unsure from there on. A `\provide…` (`define`, `set_switch`, `declare`) leaves alone what the text or the main file defined before it. Any other name is certainly
  defined behind it, but the class, a package or a file of the template may have defined it before, and LaTeX keeps that: its text is `unsure`, unless the main file defines it and nothing else names it (`Main.sure`), and a switch is unknown until something sets it.
  Such a macro is expanded all the same, for `\providecommand{\R}{\mathbb{R}}` is common. Only when another file of the template names it (`_brought`: `\x`, `\csname x`, `\csdef{x}`, an environment, the commands of a switch) does its first use get `macro_not_expanded` (`first_use`); one whose whole text is an `\if…` is an undecided condition. `\else`, `\or` and `\fi` are never an argument. `\expandafter` is carried out (`expand_after`) when the
  text of the macro behind it is certain. It is not for a macro of the main file, a robust one, one with an optional argument, one that something may have changed (`unsure`), and a command Orange does not know: such a command is a private character (`waits`) until it is read itself, and a condition that tests it is undecided.
* **Conditions** are decided in one place (`_Expansion.condition` and `choose`), where they stand or, inside a macro, where it is used, turned round behind `\unless`; the branch that does not print goes.
  Two forms: those that end with `\fi` (`\newif` switches, `\iftrue`, `\iffalse`, `\ifdefined`, `\ifx`), and those whose branches are arguments (`CHOICES`: ifthen, etoolbox, xstring, xparse, babel): `\ifthenelse` with `\equal` or
  `\boolean`, `\ifbool`, `\iftoggle`, `\ifdef`, `\ifundef`, `\ifdefempty`, `\ifblank`, `\ifstrempty`, `\ifstrequal`, `\IfBlankTF`, `\IfStrEq` and their opposites. Any other, such as one on a number, is undecided.
  `\if` is decided for two characters that are certain, one of them a digit or a letter, each written out or the whole text of a macro without arguments (`\if0\blind{…}`, `character`). When the text of the macro is not certain, the two are still the test, so the group behind them is text of the branch and not an argument of `\blind`.
  * **Switches** (`\anontrue`, `\setboolean{anon}{true}`, `\booltrue{anon}`, `\toggletrue{anon}`) hold until the group ends; a value only the template knows makes one unknown.
    Those of the main file hold in the sections. `read_main` expands it like the text, with `\AtEndPreamble` and `\AtBeginDocument` where the document begins; a switch is known only when it has the same
    value at every `\input` and at the end, and no command says something else that LaTeX may not carry out (another hook, an undecided condition, the body of a macro) or that stands in another TeX file of the template (`Prepared.template_files`).
    For this `_said` looks at the words alone: a command that defines the switch or its `\anontrue` (`\let`, `\def`, `\cslet`, …) and a value it cannot read (`\setbool{anon}{#1}`, `\csname anon#1\endcsname`) say something else, too. So does every command Orange does not know that gets the name of the switch, as an argument or as a key or value in one
    (`_handed_on`: `\pgfkeys{/v/anon=true}`, `\csuse{toggletrue}{anon}`), or that stands directly before its setter (`taker`), for nobody can tell whether the setter is carried out (`\let\blind\anontrue`, `\aftergroup\anontrue`); in the text such a command makes the switch unknown in all of it. A macro may stand for the name or the value (`\setbool{\n}{\v}`): when its text is not certain, every switch of that kind is unknown from there on, or the one that gets the value. When the main file reads a file that neither the template nor Orange brings, all its switches are unknown.
    What it sets between two sections, or in the body of a macro, counts against what a section sets (`lasting`). Whether a command Orange does not know (`\IfFileExists`, `\AtBeginDocument` in the text) runs its argument
    nobody can tell: a switch set in it is unknown from there on, a macro defined in it is so for `\ifdefined` and `\ifx`, and one redefined in it is expanded as it was before, with an entry. One set within a formula, a `[…]`, an argument of an environment (`\begin{list}{}{…}`) or of `\texorpdfstring`, or the format of a column is unknown from there on, too, until the group or the table ends (`astray`): how far it holds is not followed; a macro defined there is unsure.
  * **Texts.** A test of the text of a macro is decided only when nothing else can have defined it (`certain`). A command Orange does not know may change a macro that it gets (`hand_over`: `\appto\who{x}`, `\StrLeft{abc}{1}[\who]`, `\pgfmathsetmacro{\n}{1+1}`, bare behind its arguments in `\StrCut{a-b}{-}\who\x`, and by its name in `\csappto{who}{x}`; when the text defines a `\do`, it may run that, `\docsvlist{a,b}`),
    so no such test is decided behind it, also behind the group; `\ifdefined` still is, unless the command is an `\undef`. The same holds behind a macro that stays unexpanded, for what its text sets or defines (`unread`), and for every macro whose name stands in what Orange does not follow of the main file (`Main.named`: the text of its macros, a `\def`, another file); a test in the main file itself is undecided when it asks for a macro that another TeX file of the template names.
    So is what is set in a group that begins or ends in an undecided condition, when that group ends. The arguments of `_GROUPS` (`\textcolor`, `\centerline`, …) are groups; `\center … \endcenter` without `\begin` is none.
  * **Which words are conditions.** TeX's own, those of the engines (`\ifpdf`, …) and the switches that the text or the main file declares are. For any other `\if…` word a trial tells (`_conditions`): the text is expanded without them, and when an `\else` or a `\fi` is left over, the nearest such word before it is one. Only the expansion can tell, for a macro may open
    (`\newcommand{\blind}{\ifanon}`), divide or end a condition as often as it is used. A word that is only named (`\ifdefined\iffinal`) and a macro of the paper or the main file with such a name are none. One with two groups or more behind it is taken for one that ends with `\fi` only when there is no other, and a branch that is dropped with such a word in it is always reported, for its `\else` may be the one that ended the branch;
    else its last two groups are its branches (`\ifmine{A}{B}`). Both kinds belong to the class or a package and are undecided.
    In a branch that is passed over, a condition that is only named counts, as in TeX (`\iffalse \ifdefined\iffinal … \fi\fi`), but not inside an undecided one.
  * **`\ifdefined`** is certain for what the paper or its main file defines (undefined before a `\newcommand` that stands in no condition and in no braces; the trial tells that, too) and for LaTeX's own
    commands (`_LATEX`). It is undecided for a name that the main file defines only under a condition, with `\def` or `\let`, or uses without defining it, and for one that another TeX file of the template names. Any other name belongs to the template or a package, which Orange does not read: one Orange knows counts as defined, another
    (`\IEEEPARstart`) not, and either is reported, for the other branch may hold what the author hides.
  * **`\ifx`** compares two tokens by what TeX stores: number of arguments, `\long` and the text of a macro (`tokens`); a macro with an optional argument, a robust one and one of
    `\NewDocumentCommand` are like no other; `\undefined` asks as `\ifdefined` does. With a command Orange cannot know, and for two commands of LaTeX (`\le` is `\leq`), it is undecided. The tests of a text compare in the same way, and one with a command whose text is not known or not certain (a robust macro, one that an undecided branch or a formula may have changed) leaves the condition open.
  * **An undecided condition never picks a branch in silence**, for the other one may be what the PDF hides (a name in an anonymous version). Both branches stay in the text and print, with a `condition_undecided` that names the condition; of a macro that they define the last definition holds.
    The `\if…` with its test, the `\else` and the `\fi` are private characters (`condition`) until `wordnumbers` has read them, never commands in the text, for pandoc refuses `\iftoggle` of a toggle it does not know, and drops what stands behind a switch as its argument (`\ifpdf{…}`, `\ifpdf 2026`); in a copy of a text (a short title, `label=`) `restored` drops them.
    What `\ifdefined` assumes has the same entry, and so have the conditions in an environment that is not expanded (`+b`), for its text shows whatever they say. When each branch begins an environment, that of the last branch goes on and the ones before it end at once (`group_not_closed`).
* **What cannot be carried out.** A missing argument,
  other argument kinds of `\NewDocumentCommand` and endless macros are reported as `macro_not_expanded` (as is a macro that is expanded, but may have another text in the PDF) and stay
  in the text: an endless macro shows its name, but pandoc drops a macro
  with arguments of another kind (`s m`, `o m`) with its words (`command_skipped`). `\def`, `\let` and names with `@` do not occur: the sanitizer refuses them. A macro that is the
  argument of an accent, a font or a fraction without braces (`\hat\vx`, `\frac\cD2`, `\textbf\ours`) gets
  them (`TAKES`); so do the single tokens after `\multicolumn` and `\multirow` (whose counts may be macros; one that TeX would compute, `\numexpr…`, is reported and counts as one) and in the specification of a table (`l*{3}c`, `>\centering p{3cm}`), which pandoc cannot read. A space behind a control
  word that a macro leaves there prints, so `{}` goes between them (`_STOP`), but not behind the end of a row or a rule, and at the start of an argument (`\caption#1`) only before a word: a brace or a bracket may belong to the command. An entry about a place in a long argument (`\revise{…}`) has the line of that place.
  Groups and environments fit together afterwards, for pandoc makes no file otherwise: a `{` or an environment
  still open at the end of the paper is closed there, an environment still open where the one around it ends is closed there, each reported as `group_not_closed` with its place, and an `\end` or a `}` that ends nothing, because it began in a branch that is gone, goes (`command_skipped`).
* **Units.** pandoc knows only some units of siunitx, so the unit of `\SI`, `\qty`, `\si`, `\unit` and the range
  and list forms is written in symbols (`W~m^{-1}~K^{-1}`, always with powers, whatever `per-mode` says), with
  the paper's `\DeclareSIUnit` and macros. A unit nobody knows shows its name, with `unit_unknown`.
* **Orange's own commands.** `\ov`, `\ovn`, `\orangeraw` and the disclosure use the checked texts; `\todo` is
  bold; `[@key]` becomes `\citep`. Only cited, citable entries reach `references.json`, with `id = citekey`,
  no `abstract`, `note` or `custom`, and a language inferred from the title when absent (Han → `zh-CN`,
  kana → `ja`, otherwise `en-US`).
* **Shown as source.** Algorithms, TikZ, listings and the like become `verbatim` below their caption
  (algorithms and listings are numbered, a listing by its options `caption=` and `label=`, which are read as text and not as code, but shown as they are written), with `environment_as_source`. A formula pandoc cannot convert stays as TeX
  with `math_as_tex`.
* **Pictures.** `wordlook.picture_places` notes for each picture how wide LaTeX prints it (below); what it cannot read
  (rotation, a length nobody defines, `trim` without `clip`) is named by `figure_option_ignored`. PNG and JPEG bytes come
  from `Prepared.figure_data`; the first page of a PDF is converted at 300 dpi by the first of
  `pdftocairo`, `pdftoppm`, Ghostscript and macOS `sips` (`figure_low_resolution`). A failure leaves a visible
  placeholder and `figure_not_converted`. The Lua filter admits only `fig-N.<ext>` into pandoc's media bag.
* **Layout and boxes.** Lengths, vertical space, page breaks and the like go and are counted in
  `layout_ignored`. Boxes (`\resizebox`, `\fbox`, `\parbox`, `\colorbox`, …) become their content, `\text{…}` in a
  formula; a `\setbox` goes with its text when no box is used, with a `command_skipped`, for that is a way to hide text; a `minipage` outside of a float becomes paragraphs. `\text{…}` outside of a formula is such a box too, opened
  after the tables are read, for only then a column of formulas (`>{$}c<{$}`) is one. The star of `\\*` goes with
  its length, everywhere at once. Horizontal space outside formulas becomes a
  real space; zero and negative space joins. Common symbols pandoc drops become characters. After a command
  without arguments (`\ttfamily 81.3`, `\small [a]`, `\selectfont{…}`) the last pass writes `\/`: pandoc
  would take what follows for an argument and drop it. The same keeps the words of `\ce{…}`, `\smash{…}` and the
  like, set plainly and reported. Colours go: the first `\textcolor` and the first `\color` of a paper are
  reported as `colour_lost`, for all of them.
* **Formulas.** `\ensuremath` becomes `$…$` first (a group in a formula or in a cell of a column `>{$}c<{$}`), so that the passes see the formula. Old font switches and names
  pandoc does not know are rewritten; lengths, layout commands and the position of `aligned`, `alignedat`, `gathered`
  and `array` (`[t]`) go. `split` has no such option: LaTeX prints it, and so does Word. Text in a formula (`\text{…}`) can only be plain in pandoc:
  a `\textbf` or `\emph` in it, or in a `\tag`, is reported as `command_skipped`, its words stay. A `\mbox` in a column of formulas is not opened: the cell is `math_as_tex`.
* **Lists.** `enumerate` keeps Word's own numbers for the labels Word can count (`1.`, `(a)`, `i)`, …), with
  `start`, `resume` and `\setcounter`, in a list within a list too; other labels (`label=RQ\arabic*`, `[Step 1:]`, `\chinese*`, an own
  `\item[…]` everywhere) become the first words of bulleted items. An own label in a numbered list becomes a
  paragraph of the item before, for LaTeX does not count it. `\ref` prints what enumitem prints: the label,
  or `ref=`; at an `\item[…]` the item counted before it. `label*=` starts with the label of the item around it. Lists in the line become text.
  The items of `list` and `trivlist` become paragraphs, each with its label in front; `\usecounter` says what the items count.
* **Tables.** Stacked text (`\makecell`, `\thead`, `\shortstack`, …, also outside of tables), boxes and one-column tables in a cell become
  lines; a nested table with more columns becomes text, with `nested_table_as_text`. A cell with a `\multirow` (also in the
  `\multicolumn` it stands in) is a merged one with all its text, also what stands beside the command and what the format of that `\multicolumn` prints (`_Table.beside`). It is cut to the empty cells below it, and a negative
  one moves up as far as the cells are empty; an empty `\multicolumn` below it that is wider becomes single cells, for pandoc takes away every cell it covers. A negative one behind other words (`Next \multirow{-2}{*}{x}`) becomes plain text in its row, for those words stand there, reported as `command_skipped`. A `\noalign` that is no
  plain rule or space goes, with one entry per table. After `\centering`, `\raggedright`, `\raggedleft`, `\justifying`, or `\center` and its kin used as commands, in a cell or in the `>{…}` of its column, `\\` ends a line and no row, until the cell or
  the group ends or `\arraybackslash` comes; so does each `\\` in braces or in `\begin{small}` and its kin. `line_ends` settles that in one early pass, so that all others, the numbers too, agree on where a row ends. `\RaggedRight`, `\Centering` and `\RaggedLeft` of ragged2e leave the
  `\\` of a table alone. In a last cell without
  `\arraybackslash` LaTeX stops at the next `&` or rule; there the `\\` before it ends the row, as it was meant. A cell of a column `>{$}c<{$}` that brings its own dollars gets none; those in a `\text{…}` and `\$` do not count. Printed text of the column specification
  goes into the cells, but not into an empty one, where LaTeX prints it (`>{(}l<{)}` gives `()`); `@{text}` joins its two columns (`r@{.}l` prints `3.14`) unless a cell spans the seam,
  and an unknown command there is reported once. A column that counts (`>{\refstepcounter{row}\therow}l`) is written into its cells before the
  numbers are given (`counting_columns`), because LaTeX carries it out in each of them; not into the row of a `\caption`, which has none. Rules other than the `booktabs` ones and `\hline` go; colours
  go with one `command_skipped` per table.
* **`longtable`.** The first head and the last foot stay; what is repeated on each page goes. A repeated row
  with words of its own that is not just a continuation mark is reported as `text_missing`. It takes one number
  even without a caption (`longtable*` takes none), and further captions become rows.
* **Floats.** Starred, wrapped and rotated floats become plain ones. Pictures and boxes of one caption stand side by side
  where they do in the PDF, figures with captions of their own one below the other. A float with several captions or tables is split, because pandoc keeps one: behind the boxes that hold only the
  first of two captions, so the order stays. Where the first caption of the float stands above its picture or table it is before the boxes of the second, for what stands between is that of the first, unless
  a picture or table stands before the first, too, or only the first is in a box with its own. A `center` or a group around both is closed there and opened again (`_cut`); `minipage` and `threeparttable` (`_FLOAT_BOXES`) go only then, for their borders tell what belongs together. A picture or table outside the box of a caption is not what the
  caption is for and gets a float of its own, and so does a picture behind the last caption, for pandoc sets the caption of a figure below all its pictures; a sub-figure stays, for it has the number of the next caption. Without a box the kinds tell: a `\captionof` of the other kind keeps the pictures or tables of its kind that stand next to it. Of several
  tables one caption gets one: that in its box, else the next one behind it, else the last. `\captionof` turns its box into a float, with all its captions of that kind. In
  a float of the other kind its box is the smallest one (`minipage`, `center`, `{…}`) that holds what the caption stands for, with the `minipage` around it if nothing of the float is there; it moves before or behind that float,
  so that the captions stay in the order of their numbers, and stays between two captions of its kind that have no box. A box with a caption in another such box
  goes with that one. A group that is the argument of a command leaves `{}` there, and a `\textcolor` around a caption goes before. A sub-figure in the box, before the caption that sets the kind, is one of the float around, as in LaTeX, and
  only what follows it moves. A `\caption` after `\captionof{table}` or `\captionsetup{type=table}` is one too, until the group or the environment ends. A `\captionsetup` that hides or renames the label
  (`labelformat=empty`, `name=`) is not followed and reported as `command_skipped`. `\subcaptionbox` takes its short title and its star;
  a `\subfloat` without `[…]` counts and prints no letter, one with an empty `[]` only the letter, as in LaTeX. Labels move into the caption: beside it they would halve the picture. A float without
  picture or table is its text and its caption, and a table without rows its title. The caption of a table
  with sub-tables stands above, below or between them, as in the source, that of a figure with sub-figures always below, for pandoc takes the last one. The innermost `minipage` around a `\subcaption` is a sub-figure.
  Space at the end of a float or a box goes, for beside it pandoc halves the picture.
  A float with captions only in its parts takes a number, as in LaTeX, and `\caption*` of a part no letter.
* **Theorems.** Environments of `\newtheorem` get their title and number. The usual names (`theorem`, `lemma`,
  `definition`, …) without a `\newtheorem` in the text belong to the venue class, which Orange does not read:
  they get Orange's own title and a counter each, with one `theorem_of_template` per name.
* **Numbers.** Orange numbers everything itself, in one place: `wordnumbers` runs before any other pass takes the text apart and
  walks over it once, as TeX reads it. It keeps what LaTeX keeps: the counters with what each resets (`\setcounter`, `\addtocounter`,
  `\stepcounter`, `\refstepcounter`, `\newcounter`, `\numberwithin`, `\counterwithin`, `\counterwithout`, `\newaliascnt`, `secnumdepth`), the form
  of each number (`\renewcommand{\thetable}{…}`, enumitem's `label=` and `ref=`; until its group ends), and **the thing that was counted
  last**. A `\label` belongs to that thing, wherever it stands: behind a heading, in a later sentence, in an `itemize`. The end of a group
  (`}`, `\end{…}`, a cell, a row of a formula, an own environment) brings back the thing from before it, so a `\label` behind
  `\end{equation}` has the number of the section. No pass looks for labels or counts.
  Each counted thing (`Counted`) stands in the text as a private character (`paper.mark`): in the title of a heading or a caption, behind
  `\begin{theorem}[…]` and `\item`, at the start of a row. The pass that rewrites the thing takes its number from there, so a float can be
  moved or split. The words at a number (the title of a theorem, `label=`, a `\tag`) are out of the text until then; `_words_of_numbers` runs the
  passes for text on them. What only prints elsewhere counts nothing: the short title of a heading or a caption, the second argument of `\texorpdfstring`.
  **What the walk does not know may count.** Behind the `\begin` of an environment that it neither counts nor finds in `_PLAIN`, the list of those that
  count nothing, nothing is the thing counted last: a label in there is unresolved and reported, never the number of the section. An environment that
  only sets the page belongs into that list. The same holds behind a command that no pass handles and that is not in `_SILENT`, the list of commands that count
  nothing (`\textbf`, `\cite`, …): a class may define `\tbl{…}{…}` or `\problem{…}` with a number. What such a command or environment counts, Word does not count.
  A new command that prints or sets something belongs into `_SILENT`, or labels behind it lose their number, unless its name is of a family that never counts (`_SILENT_NAMES`: `\text…`, `\math…`, `…skip`,
  checked against the sources of TeX Live) or `\newlength`, `\newsavebox` and the like declare it. A command of the main file counts nothing when nothing in its body and its arguments does. The settings in `[…]`
  and the note of a theorem stand in a box, so what is counted there does not last. A float is counted once, by its caption: an unknown command behind the caption leaves its number alone, unless its name says
  `sub` or `cap` or the main file defines it with a `\refstepcounter` or the like (`_LABELLING`).
  Of a condition nobody can decide all branches print, but they count once: each starts from what was set before the condition (`_State`), and behind the `\fi` what the last one set holds;
  what was counted last is known there only when it is the same whichever branch LaTeX takes.
  What `\ref` prints is a form of its own (`refsubfigure`: `\thefigure\thesubfigure`; `\labelformat` sets it); without one it is `\thetable`.
  In a class with chapters (`report`, `book`, `ctexbook`, … or a `\chapter` in the text) sections, figures, tables, equations and listings count within the
  chapter; `ctexbook` and `ctexrep` print a chapter as 第二章, and so do heading and reference unless the main file says `scheme=plain`. `number=` and `name=` of `\ctexset`, in the main file and in the text, set
  what headings and references print, until the group ends. How the main file counts is read as well (`read_front`: `\setcounter`, `\newcounter`, `\numberwithin`, `\renewcommand{\thetable}` and the others of
  `_SETTINGS` that it carries out before its first section, but nothing in a group or in an undecided condition, and there is no entry for these), but not what its class sets.
  Outside the `\mainmatter` of a book a chapter has no number. The options `[section]` of `algorithm` and `algosection` of `algorithm2e` (and those for chapters) are followed.
  Rules that are easy to get wrong, all measured with pdflatex:
  a row of a formula is counted at its end, also an empty one after a last `\\`; a label in an `align` or `multline` waits for the next row with a
  number, also one of the next such formula, one in a `gather` does not; `\theequation` in a `\tag` is the number at that place;
  a float takes its number with its first caption or part, and a second caption takes a further one, as does with the package `caption` the first caption or part behind the `\begin` of a `threeparttable`; the content of a `\subcaptionbox` without a width or of a `\subfloat` is set before its part is counted, so counters in it stand as before the box (not followed with the package `subfig`); a label before the caption is `??` with
  the package `caption` and has the number of the section without; `algorithm2e` counts an algorithm where it begins, and a label before the caption has that number, with the package `caption` only behind `[H]`; a float of `subfig` without a `\caption`
  takes no number; with `cleveref` the end of `subequations` in `subequations` sets the equations back to 0; a row of an `align` or `gather` that holds a formula of its own line has none; with `thmtools` the label of a starred theorem has no number and
  a theorem that shares a counter keeps the form it had; the package `enumerate` leaves a reference without what is around the number, and its labels follow a later `\renewcommand{\theenumi}` (packages are looked for in
  the main file, and in what the text could not do without them); `resume` goes on from the last list of the same group that was begun by the same name (`\enumerate[resume]` in an own environment goes on from that environment, `\begin{enumerate}[resume]` in one from every `enumerate`), a named series from the whole paper, and of `start=` and `resume` the later option holds; with the
  package `enumitem` a list fixes its label where it begins, and a later `\renewcommand{\theenumi}` changes only references; a `longtable` is counted where it begins; `\numberwithin`, `\appendix` and `\newtheorem` hold for the whole paper.
  pandoc counts the headings; one whose LaTeX number differs (appendix, `\setcounter{section}`, `\renewcommand{\thesection}`)
  gets its number as text, also a `\subsection` before the first `\section` (`0.1`). A sub-figure is `1a` in a reference and `a` for `\subref`, or `(a)` with
  `\subfloat`, and `1(a)` with the old package `subfigure`. Lines of an algorithm have no numbers in Word, so a reference to one is unresolved. A note has the number Word gives it, whatever `\thefootnote` says. Rows of a formula end in `\qquad\text{(n)}`; `\intertext` divides the formula in two, with the
  words as a paragraph between them.
* **References** (`\ref`, `\eqref`, `\autoref`, `\cref`, `\subref`, `\nameref`, …) become links whose text
  is the number, name or title; in a formula, or when the label is in a part Word does not show, text without a link (what pandoc itself left out, the Lua filter knows). A label in a formula
  becomes a target before it, and of two labels with one name the last one counts. A number or title that holds a reference itself
  (`\tag{\ref{a}$'$}`, `label=(\ref{t}.\arabic*)`, a heading) is resolved before it is printed; one that leads back
  to itself shows `??`. Page forms show `??` (`page_reference`), as do
  labels without a number and `\nameref` to something without a title (`reference_unresolved`). The names are Orange's, not those of `\crefname`; so are those of captions: a `\renewcommand{\figurename}`
  is reported.
* **Footnotes.** A `\footnotemark` and the `\footnotetext` with its number, given or counted as LaTeX counts, become one
  `\footnote` (without numbers, and as many of the one as of the other: in their order). Word numbers the notes, so a second mark of a note
  shows it again under a number of its own. A mark without a text and a text without a mark are reported; the text gets a mark.

The Lua filter also moves the reference list to `orange-refs` (therefore before the appendix),
makes “et al.” / “等” follow the author's script for the two bundled GB/T styles, joins Chinese
source lines (also after —— and …… in a Chinese paper) without inserting a space, and removes citeproc metadata so no local style/library
path ends in the DOCX properties. In a citation the space of `sec. 3` does not break. What pandoc itself drops or cannot read is
reported from its JSON log and from the coverage check. The check compares words outside formulas: it
does not see a change inside a formula or a missing single letter or two. Purely presentational skips are
counted in `layout_ignored`. Every picture Orange handed to pandoc must appear in the text or a footnote of
the result, or it is `figure_missing`.

### The finished file

pandoc shrinks the pictures of a figure with parts to a fraction of the page, puts all parts into one row of a table with
rules, leaves tables at the left margin and writes the brace of an `\underbrace` as a small letter. So `wordlook` reads these
things from the LaTeX text and `wordfinish` sets them in `document.xml` and `footnotes.xml`; all other parts stay byte for byte. It
sets properties of paragraphs, tables and cells, never a style, so it does the same with a template of the user.

* **Widths.** `picture_places` walks through the text while its boxes are still there and follows the lengths as LaTeX does. What the template names is read from its main file and its style files (`_Template`): macros without an argument, lengths and column types; a name that two files define differently counts as unknown. A width of a box or a column that cannot be read leaves the whole line, with a `width_unknown` for the pictures in it. In a `minipage` and
  a `subfigure` `\textwidth`, `\columnwidth` and `\linewidth` are the width of the box, in a `sidewaysfigure` the text height of the page; in a `\parbox`, a `\subcaptionbox` with a width (which is a `\parbox`), a `p`, `m`, `b` or
  `X` column and a `wrapfigure` only `\linewidth` is; in a `\subfloat` none. `figure*`, `multicols`, lists, `\setlength` (to the end of its
  group), `\dimexpr` and sums, `\resizebox`, `\scalebox` and `adjustbox` count too. The page is that of the template's main file (`geometry`,
  a `\setlength` or `\addtolength` of `\textwidth` or `\columnsep` behind it, the class, two columns: the width of a column is counted last, as `\begin{document}` does; `wordlook._PAGES` has width, column and height of the common venue classes). What a `\resizebox` around a table does to a picture in it is an estimate from the widest line in the cells of each column (letters are counted; a few per cent off, more where words alone make the table wide). A picture without a size has that of its file (`natural_size`). The result is a share of the text width, of the
  column in a paper of two, and Word gets that share of its own text width, at most all of it and at most 95 % of the page height. A picture sized in
  `em` or `ex` keeps its points. `trim` or `viewport` with `clip` becomes a crop of Word (`a:srcRect`), so the file still holds the whole picture; without `clip` it is not followed
  (`figure_option_ignored`): the picture keeps its shape and has the width that is asked for, where LaTeX draws it larger, over what stands around it.
* **Lines.** `_goes_on` adds up boxes and the blanks between them and breaks where TeX does: blanks behind a command that is a word (`\hfill`, `\quad`) do not count, no line breaks at `~`, `\hspace*` or a kern, nor in a box as wide as its content
  (`\subfloat`, a `c` column). Bare pictures that LaTeX sets in one line (`Place.line`) get so much smaller that Word's blanks between them fit, too: by 0.7 % for each blank when they fill the line.
* **Parts.** Boxes that LaTeX sets in one line are one row of a table without rules (style `FigureTable`, and the rules set to none
  at the table itself for a template that has no such style), each column as wide as its box; boxes one below the other are paragraphs, their pictures in the style `Captioned Figure`. Two boxes that run over the
  margin in the PDF are made to fit. Parts in a box that has a box beside it stand one below the other in their cell; boxes in a `subfigure` are parts of it, not of the figure. Sub-figures in a `tabular` stay in its rows and columns (pandoc reads them in cells; a `\\` behind one ends the row, so `_space_behind` leaves it there), and a title in a cell breaks at the width of its box. The other way round, pandoc puts the table in a sub-figure into one more table, as wide as one picture; that one goes (`_blocks`). A table of pictures keeps its cells and loses only the rules of the style, unless it has some of its own.
  The columns of a table with pictures (`fit_columns`) hold the widest line of pictures and the longest word; where the table is too wide, first the space between the columns goes, then words break between two of them, and only then the pictures get smaller.
* **Tables.** They stand in the middle, unless the table style of the template says where. Columns without a width are at most as wide as the text of the template together (pandoc writes 7920 twips for any page); Word fits them to their words.
  A table with a share of the line for some column (`p{0.3\linewidth}`) is fixed, and pandoc gives the columns without one the width 0, where Word prints one letter below the other. So `fit_columns` sets all of them: a column with a share is as wide as in LaTeX, the others as wide as what they hold (`_shared`).
  How wide that is is counted by kinds of letters, not measured, and rather too much (`_wide`, `_measured`): for Times New Roman, for typewriter as wide as Courier New, and for formulas with the spaces Word sets around `=`, `<` or `+`. In a template with a wider font a long word can still break.
  Where the line is too narrow for both, the columns with a share give way, down to half of their width, so that the others stay in one line; what would need more is a paragraph, as in an `X` column, and breaks instead. What stands over several columns widens the last one without a share, as far as there is room.
  The marks `orange-table-N` (link targets that `flatten(…, marked=True)` puts into
  a cell) tell which LaTeX table is which: a head of up to four rows, known by its `\multicolumn`, `\multirow` or `\cmidrule`, is repeated on each page with the rule
  below its last row; `\cmidrule` and `\cline` are thin rules under their columns, `\midrule` and `\hline` between rows are drawn. A row never goes over two pages, nor does
  a table with a caption and at most 15 rows. Text behind the last table of a `table` float has the style `Table Note`; a single short note is centred.
  Sub-tables stand one below the other, their titles where they are in the LaTeX: above the table in the style `Table Caption`, below it in `Image Caption`, which has the space of a title below. An empty paragraph divides two tables that meet, for Word would make one of them.
* **The rest.** `m:limLow` / `m:limUpp` with a brace as text becomes `m:groupChr`, which Word stretches, with or without a label. The box at the end of a proof stands at the right margin of the last
  line, behind a formula, a list or a table in a line of its own. An item with a label of its own has no bullet (`orange-label-N`). Neither mark reaches the file or the report (`word._unmarked`). What pandoc writes twice (the alignment, bold in bold) is written once. A style the template does not have is not named (`_only_known_styles`): Word takes its default for it anyway, but LibreOffice takes a table apart whose paragraphs name one.

### Citation styles and the reference DOCX

Bundled ids are `gb7714-2015-numeric` (default for `zh-*`), `gb7714-2015-author-date`, and
`chicago-author-date` (pandoc's built-in, default for English). A custom `.csl` path is also
accepted. The GB/T files are unmodified Citation Style Language project files; provenance,
attribution and CC BY-SA 3.0 are in `content/csl/NOTICE.md` and `third_party/csl-styles/`. Numeric
and author-date output includes the GB/T document marks and script-appropriate “et al.” / “等”,
including for an English paper using a GB/T style. An English paper with no `--csl` gets
author-date references.

The default reference document is generated at export time from `pandoc
--print-default-data-file reference.docx`; its styles, page and settings are changed, and ZIP timestamps
are preserved. The page is A4 with margins of 2.5 cm and its number at the foot (pandoc's file names no page, so Word took Letter), and
`compatibilityMode` 15 keeps Word from opening the file in "Compatibility Mode". Text uses Times New Roman / 宋体, headings Times New Roman / 黑体 in black, Title
18 pt, Heading 1 14 pt, Heading 2/3 12 pt, headings of an English paper bold. Text of a Chinese paper is justified; that of an English one is not, for
its words are not divided. Captions are upright and centred, figures centred, and
the table style has top, bottom and header rules plus non-splitting rows where the format allows
it. Missing styles in another pandoc version are skipped without failing. No binary template is in
the repository or wheel. To use a custom template, edit the styles of an exported DOCX and pass it
with `--reference-doc` or **More options** in the web panel. pandoc copies every picture of a
reference document into its result, shown or not, so Orange first removes all `word/media` parts of a
custom one that no header or footer uses (and their relationships): the figures of the paper the
template was made from do not travel into another file. Fonts are named, not embedded.

### Report codes and limits

The result carries `ok, stage, paper, file, sha256, bytes, pandoc_version, csl, reference_doc,
figure_converter, sources_sha256, equations, figures, tables, cited, layout_ignored, timed_out,
duration_ms, errors, warnings`. The event projects it as `Paper.last_word` (`WordRecord`) and a
history entry; replay gives the same state. The idempotency rule is the build's: an unchanged rerun
under one key records once, a changed result gets `<key>:rev<revision>`. `papers/*/export/` is
git-ignored in new workspaces and added on paper creation/export in existing ones.

| Code (`papers.word.<code>`) | Meaning / what the user can do |
|---|---|
| `pandoc_failed` | pandoc exited nonzero; inspect the included message and named LaTeX construct, then retry |
| `timeout` | the process group was killed at the time limit; simplify the document or raise `--timeout` |
| `output_invalid` | no readable DOCX resulted; retry or use a supported pandoc version |
| `figure_not_converted` | the named figure could not be embedded; install a listed converter or use PNG/JPEG |
| `figure_missing` | pandoc dropped a picture (for example inside `\subfloat`); simplify the command around it |
| `figure_low_resolution` | `sips` supplied the PDF raster; install Poppler / Ghostscript for 300 dpi |
| `figure_option_ignored` | a rotation, a length Orange cannot read or another image option was ignored; change the LaTeX options if needed |
| `width_unknown` | a `subfigure`, `minipage`, table column or other box around a picture has a width Orange cannot read, so the picture is as wide as the line; write the width as a share of `\linewidth`, or define it once, without an argument |
| `math_as_tex` | the formula is shown as LaTeX source; simplify the unsupported math |
| `environment_as_source` | the named environment is shown as source; replace it if a typeset result is required |
| `nested_table_as_text` | a nested table is text in its cell, with columns joined by spaces and rows by line breaks; make it a separate table if the columns matter |
| `command_skipped` | pandoc skipped a non-layout command, or Orange a definition with a `#1` in it (`\newtcolorbox`, `\titleformat`), at which pandoc would stop; check and simplify that construct |
| `macro_not_expanded` | a user macro or environment with structure was not expanded, or the template or an undecided place may have given it another text; compare the place with the PDF, or write it out |
| `condition_undecided` | Orange cannot tell which branch of a condition LaTeX takes, so all of them print and the last definition in them holds, also when the PDF hides it, or, for a command of a package asked for with `\ifdefined`, which one it assumed; compare the place with the PDF, delete what does not belong there, or write the text out |
| `unit_unknown` | a unit is none of siunitx and shows its name; check the number, or declare it with `\DeclareSIUnit` in the text |
| `group_not_closed` | a `{` or `\begin` is never closed; close it where it should end. Orange ends it with the environment around it, or else with the paper |
| `reference_unresolved` | a label has no number Orange can print; reference a numbered target instead |
| `page_reference` | Word has no fixed PDF page number; use a normal cross-reference |
| `text_missing` / `text_missing_more` | a printed source passage is absent; inspect it and simplify its LaTeX |
| `pandoc_message` | another pandoc warning; follow its message |

Known limits: no Word-to-LaTeX path, tracked changes, comments, automatic Word fields, table of
contents or page references; algorithms and `tikzpicture` are source listings, inline `\tikz` is left out; the size of a picture in centimetres or as a share of the text height is wrong where Orange does not know the page: a class or package of the venue
that sets its own and is not in `wordlook._PAGES`, or an option that changes it (`compsoc`, `onecolumn`, `acmsmall`), a page set by `fullpage`, by `geometry` without margins or with its option `twocolumn`, by `\newgeometry` or by an assignment without `\setlength` (`\textwidth=16cm`), and that of a file that names no size of its own; a picture sized in `em` or `ex` keeps its points, so in a paper of two columns it takes about half the share of the line it has in the PDF;
a heading between two rows of sub-figures stands in the last cell of the row above it, below its part; a word wider than the line (a sequence of 60 letters) and many columns that are too wide together make every column of their table narrower, so words and numbers in it can break; a length only TeX can compute (`\ht\mybox`) leaves a picture the size of its file, up to the text width, with `figure_option_ignored`; a `\resizebox{6cm}{3cm}` that distorts its content keeps the proportions, without an entry; the text beside a picture in a `wrapfigure`
stands below it, figures with captions of their own that LaTeX sets side by side stand one below the other; pictures and words of a row of a table start at its top, where LaTeX puts them on one line at their foot; boxes that fill the line to the last point with an `\hspace` between them can break in the PDF, where TeX rounds, and not in Word;
the width of a `p` column given as `\textwidth`, in `cm` or as `.3\linewidth` without the 0 is not read by pandoc, so Word chooses it; `\item[--]` and an item with another dash, dot or star as its label have the bullet of Word; the two bundled GB/T styles have no place for the page or section of a citation (`[@key, p. 12]`), so it is left out, with `text_missing`; vertical rules, the short ends of `\cmidrule(lr)` and the colour of rules are lost; the number of an equation stands beside the formula, not at the margin; the title of a
`\paragraph` stands in a line of its own; notes of a table start at the text margin, not at that of the table; text and cell colours are lost, with report entries; SVG is not used;
first-line indent is not reproduced; without an entry: a title shown by
`\nameref` has the macros as they were at the title, and a note in a `minipage` can take the mark of a `\footnotemark[n]`; enumitem's `\setlist`, a
`start=` that is no number, sum or `\value` and the `\name*` that repeats a `restatable` theorem are reported, not followed; a label in the head of
a `longtable` that is not shown has a number where LaTeX prints `??`; so has a second label in the content of a `\subfloat`, and one at a counted thing in there (an item, a row) has
the number of that thing where LaTeX prints that of the part;
a `longtable` whose last row is its `\caption` has an empty row at the end;
a condition of the class that takes its branches as arguments (`\ifmine{A}{B}`) is given all groups behind it, and the last two count as its branches: with more groups there than it takes, the text of the first ones is missing, and the entry names `\ifmine`;
without an entry: a `\providecommand` of a name that only a class or a package outside the template's files defines prints the text of the paper, unless a test asks for it (then both branches print), and so does one of a name that a style file builds in a way `_brought` does not read; a switch that is set behind the closed arguments
of a command Orange does not know (`\foo{x}\anontrue`) counts as set, also when the command takes the setter; a macro of a style file that sets a switch which a section declares is only a `command_skipped`, and the switch keeps its value;
what an unknown environment or command counts (`IEEEeqnarray`, theorems of `\declaretheorem` or of the venue class under other names, a `\tbl` of the class) is not counted, so an equation behind it can have a number
too low, while labels at it are reported; of a condition nobody can decide both branches print and the second one counts, so numbers behind it can be wrong when the branches count differently; the old package `subfigure` counts
parts behind the caption, or without one, for the next figure, Orange for theirs; in an `eqnarray` a label
does not see that an `\addtocounter` stands behind it, and a row that holds a formula of its own line counts; a label in the title of a run-in heading (`\paragraph`) takes what was counted last where the text behind it starts, and Orange takes the heading, so the two differ when something is counted between them; the `\ctexset` of a class file is not read;
in LibreOffice aligned equations can show their `&` marks, and columns without a width are equally wide there, where Word fits them to the words. The output is checked by unpacking the DOCX and, where available,
converting it with LibreOffice. Microsoft Word 16.118 for Mac was looked at by hand, page by page (2027-01-01, two sample papers, sub-figures, 40 tables, 16 of them Chinese): LibreOffice does not show everything Word does, such as columns of width 0 or the space Word sets between Chinese and Latin letters, so look at new layouts there, too. Not checked with WPS. No venue Word templates are
shipped, and Word numbers can differ from the venue class.

Tests: `test_wordmacros.py` (what TeX would leave of the text), `test_wordnumbers.py` (the numbers of labels, as pdflatex prints them), `test_wordtex.py` (rewrites and line map),
`test_wordunits.py` (units), `test_word_random.py` (random papers with known words, numbers and cells), `test_worddoc.py` (synthetic DOCX styles,
package checks and coverage), `test_word.py` (fake programs, options, logs, figures and process
failures), `test_word_service.py` (gates, event, idempotency, links and ignore rules),
`test_wordlook.py` (lengths, widths, rows of parts, sizes of files), `test_wordfinish.py` (`needs_pandoc`: the look of the finished file, also with templates),
`test_word_pandoc.py` (`needs_pandoc`: real unpacked DOCX content, styles, links, media, both GB/T
styles and reproducibility; an optional LibreOffice-to-PDF step). `orange_core.testing_pandoc`
skips `needs_pandoc` when no usable pandoc exists; `ORANGE_REQUIRE_PANDOC=1` makes that absence a
failure. Server / CLI / web tests use fakes and never start a model or network request.

---

# Paper writing, part 2: the writing job (B2)

The durable job that drafts a paper on top of part 1. **Flow and every gate are deterministic code;
the language model only judges and drafts** (plan §3 principle 2; what the gates do not cover is listed
at the end of §10): an outline, the body of one
section, a compile fix. Nothing a model writes reaches a file before the checks of part 1 ran on it.

```
orange_core.papers
  .writing         write_pipeline (JobKind.WRITE), the step functions, fence(), outline_answer_action(),
                   report_stopped_write_job() (a job the server stopped while it waited)
  .writing_schemas OutlineDraft / SectionDraft / LatexFix (structured outputs), WriteParams / WriteResult
  .outline         Outline (grounded), ground_outline, render_outline_md / parse_outline_md, claims.json
  .drafting        check_section / neutralize / settle_section (the gates on model text)
  .writing_report  the job report (agent language)
  .writing_demo    DEMO stand-ins of the three roles, seed_demo_library
content/prompts/outliner/outline.md, section_writer/{write,repair}.md, latex_fixer/fix.md
orange_server.jobs.workflows   workflow orange.job.write (same run_job body as the explore kinds)
orange_server.routes.papers    POST …/write, GET/POST …/outline, GET …/references, POST …/references/{rid}/{accept,dismiss}
orange_cli.commands.papers     orange paper write|progress|outline|refs|accept-ref|dismiss-ref|report
evals/orange_evals/runners/provenance.py   the §5.14 provenance set on papers the job wrote
```

## 1. The job

`JobKind.WRITE = "write"`, params `WriteParams {paper_id, sections?, engine, timeout_s, budget?}`.
Started by `POST …/papers/{pid}/write` (`orange paper write W1`), which refuses before a job exists:
an unknown paper (404), a cancelled / archived / reviewed paper (`papers.invalid_transition`, 409), a
missing or unreadable venue profile (`papers.venue_profile_missing`, 422), a template that cannot be used
(`papers.template_*`; part 1 §6b), a
venue whose `ai_policy.ai_text_allowed` is `false` (`papers.ai_text_prohibited`, 422; Orange writes
no text for it, D11c), an unknown section (`papers.section_invalid`), a second active writing job of
the same paper (`papers.writing_running`, 409; checked in `JobService.create`). The venue policy is
also re-checked while a job waits or runs (`PaperService.check_writing_policy`, re-reading
`paper.toml` and refreshing the venue registry): confirming a waiting job's outline (through
`…/outline`, the inbox, or `mark confirm-outline` before marking the paper) is refused with the same
error code while leaving the question open and the job waiting (without a waiting job, confirming
the user's own outline stays allowed), and the job itself re-checks inside existing steps before the
outliner revises after a change request (`_w_apply_outline_answer`), before each section is drafted
(`_w_section_input`), and before the compile fixer rewrites sections (`_w_fix_files` for writing
jobs only, leaving `reviewing.py` unchanged), stopping as `failed` with the same error code while
keeping sections already written. Like the explore
pipelines (ARCHITECTURE.md §6):

* one `AgentCall` = one `ctx.step` (`explore.pipelines._llm_step`, one bounded retry inside the step;
  `LlmSpec.language` = the paper's `paper_language`, so the model writes in the paper's language);
* every event write carries `<job>:a<attempt>:<step>[:<item>]` — `PaperService.propose_outline`,
  `write_section`, `build`, `propose_references` take `idem`; an AI-use entry's id is derived from the
  step's key (`aiu_<sha256(idem)[:24]>`), so a step that runs twice appends it once; a build step that
  runs twice builds twice, and the reproducible build gives the same PDF, recorded once (a build that
  differs is recorded under `<key>:rev<revision>`, §6);
* the report (`papers/<ID>/reports/<job>.md`, `report.generated` with `kind: write`; written atomically,
  `fsync`-ed and never through a link: a linked `reports/` or report file → `papers.file_link`, part 1
  §1) and the final `job.progress` are written before the state change; pause / cancel at every checkpoint (before the
  outline call, before each section, before the reference search, before each build and fix, before
  the checks); `BudgetExceeded` pauses (reason `budget`). When the server cancels or pauses a job that
  waits for the outline answer it stops the run itself (the pipeline's handlers never run) and writes
  what they would have written, in the same order, under the job lock (`runner._finish_stopped`):
  first `explore.pipelines.report_stopped_job` — for a cancel `report_stopped_write_job`, which writes
  the report from the job's events (sections written, references proposed, outline proposals) and a
  final progress with phase `done`; for a pause a progress with phase `paused` (once per attempt: the
  key carries `resumes`) —, then the `job.state_changed`. A paused job that is cancelled (the request
  cancels it at once) gets its report and final progress before the request is recorded;
* `job.progress.progress`: `{phase, agents, paper_id, sections_total, sections_done, round (fix
  round), max_rounds, verdict, spent, budget, currency, open_questions}`; phases `starting, outlining,
  waiting, drafting, references, building, fixing, checking, reporting, blocked, paused, done`
  (`explore.phase.<phase>`); activity keys `write_starting, outlining, waiting_outline,
  writing_section, repairing_section, searching_references, building, fixing, checking,
  write_reporting` (`explore.activity.<key>`). Clients follow it over SSE like an exploration.
* a blocked job (the outline question was withdrawn, or the revisions are used up) is **paused**
  (`blocked:outline_unanswered`, `blocked:outline_rounds_exhausted`); resuming asks again.
* a resumed attempt skips the sections this job already wrote and that nobody changed since
  (`paper.section_written.job_id` + the file's SHA-256). The works a section asked for are recorded
  with its `paper.section_written` event (`needed_references`), and the reference step reads them from
  the events (`_w_needs`: the latest write of each section by this job, minus what this job already
  proposed), so a pause or a budget stop between the sections and the search loses nothing.

## 2. Outline (blocking confirmation)

1. **settings** — `PaperService.check_writable` (also: `outline.md` or a section the job writes that is
   a link → `papers.file_link`, part 1 §1), routing of `outliner` / `section_writer` /
   `latex_fixer` (a routing problem fails the job before anything is asked), the job budget, figures
   with valid provenance, the venue's disclosure placement.
2. **evidence** — `orange-values.tex` (`PaperService.values`) and the citable library entries; in DEMO
   mode an empty library is first seeded with works verified against the offline demo corpus
   (`seed_demo_library`). **materials** — the writing package of the paper's points
   (`build_writing_pack`, part of WRITING-PACK.md: the cards and `venue/requirements.md`), or the
   venue profile alone for a paper without points.
3. **outline call** (`outliner.outline`) → `OutlineDraft` → `ground_outline` (pure): only the paper's
   own sections (one plan each, in `paper.toml` order); each claim's supports must resolve —
   `ledger` a value key of the paper, `citation` a citable (verified, not retracted) citekey,
   `figure` a figure with valid provenance, `section` a section of the paper. Unresolved supports are
   removed (`rejected`). A **quantitative or comparative** claim without a `ledger` / `figure` /
   `citation` support is **weakened** to the `weaker` wording the outliner gave (it becomes
   qualitative, `original` keeps the old text) or **dropped** — never defended (paper-drafting rule 3).
   Qualitative and theoretical claims are `kept`. Whether a claim needs evidence is **not** left to the
   outliner's `kind` label: `outline.claim_needs_evidence` classifies the text — a percentage or an
   empirical word ("outperform", "baseline", "state of the art", "SOTA", "beat", "superior",
   "benchmark", "accuracy", 优于, 超越, 领先, 基线, 最优 …) always needs evidence; a digit or a comparative
   word ("than", "better", "faster", "improves", "exceeds", "fewer", 高于, 超过, 提升, 更好 …) needs it unless
   the claim is `theoretical` and has a `section` support (a proof may say "tighter than"). Such a claim
   is treated as quantitative / comparative whatever its label (`labelled_as` keeps the label), and a
   `weaker` wording that is itself flagged does not count (the claim is dropped). The classifier is a
   word list: a comparison phrased without any listed word gets through as qualitative.
4. Files: `outline.md` (the user's view, paper language, `## <heading> {#name}` anchors, claims with
   `` `\ov{key}` `` / `` `[@key]` `` / `` `fig:path` `` / `` `§section` `` evidence, dropped claims in their own
   block), `outline.json` (`{generated_by, source_sha256, outline}`: the grounded outline for exactly
   that text), `claims.json` (the skill's claims-grounding format, only claims with sources; absent
   when none has). `propose_outline` moves the paper to `outline_pending`; an AI-use entry `outline`
   (`generated`, then `revised`).
5. **Blocking question** (category `other` → blocking under every ask policy; stage
   `paper_outline:<ID>`; options: confirm / revise with a note): the job waits (`waiting_input`).
   Nothing is drafted before the answer. `outline_answer_action`: option 0 or a plain confirmation
   word ("confirm", "ok", "确认" …) confirms; option 1, option 0 with a note that is not a plain
   confirmation word ("Confirm — but drop C3") and any other text are change requests (ask, don't
   guess). A change request leads to a new outline call with the note and the current `outline.md`
   (the user may have edited it) as `previous_outline`, and a new question — at most
   `MAX_OUTLINE_ROUNDS = 4` proposals per attempt. An answer given after the last proposal that no job
   applied yet (the job was paused right after it, the question was answered while the job was
   paused, or the last round's change request used up the rounds) is applied by the next attempt
   (`_outline_answer_pending`, from the events): it revises with the note instead of asking about the
   old outline again.
   A proposal never overwrites an edit the user saved while the outliner was running (the web's
   `PUT …/outline`, or an editor): the record step passes the SHA-256 of the `outline.md` the job read
   before the call to `propose_outline(expected_sha256=…)`; when the file changed meanwhile nothing is
   written, and the next round calls the outliner again with the user's text as `previous_outline`
   (within `MAX_OUTLINE_ROUNDS`).
6. **Confirmation** — by the inbox answer, by `POST …/outline {action: confirm}` (answers the question),
   or by `orange paper mark W1 confirm-outline` (the mark route then answers the open question). The
   answer route applies it at once (`confirm_outline`, actor user); the job applies the same answer
   again, idempotently (`PaperService.confirm_outline_answer` tolerates the race). Every route decides
   with `outline_answer_action`, as the job does: `POST …/outline {action: confirm, note: "but drop
   C1"}` stores "Confirm … — but drop C1" (option 0) and is a change request — the paper stays
   `outline_pending` and the job revises with the note; with no question open such a request is
   refused like `revise` (409 `papers.outline_not_pending`) instead of confirming and dropping the note.
   A "confirm" of an outline that cannot be confirmed — `outline.md` emptied (the web's `PUT …/outline`
   accepts an empty text while the question is open) or put back to the scaffold — is refused **before
   the answer is stored**, by the outline route and the inbox route alike (409 `papers.invalid_transition`,
   `details.reason = no_outline`; a linked `outline.md` → 422 `papers.file_link`): `QuestionService.answer`
   runs `writing.check_outline_answer` inside its transaction, so the question stays open and the job
   keeps waiting. `check_outline_answer` also runs `PaperService.check_writing_policy` for **every**
   outline answer (`confirm` and `revise` alike), so switching `paper.toml` to a venue that forbids AI
   text (`papers.ai_text_prohibited`) or whose profile cannot be read (`papers.venue_profile_missing`)
   refuses change requests immediately on every path instead of accepting them and failing the job. The
   answer used to be stored first: the route then refused the confirmation, the question was used up
   and the job failed on it. When the file is emptied after the answer was stored (a race), the job's
   apply step reads the refused confirmation as a change request without a note (`no_outline`): the
   outliner proposes a fresh outline and a new question is asked, the job does not fail. When `outline.md`
   changed since it was proposed, it is read back (`parse_outline_md`: anchors or heading texts, goal /
   points / claim lines, both languages' labels) and **grounded again** with the same rules: an edited
   claim without a kind label is classified like any other, and one that quantifies or compares
   without support is dropped (within the limits of the word list above). A paper whose outline was
   confirmed earlier (a revision run) skips this phase.

## 3. Sections (the gates on model text)

One `section_writer.write` call per target section, the abstract last. Inputs: the paper block, the
section's plan with its active claims and their supports, the outline summary, the ledger values
(`- \ov{key} = <printed> (metric; split; seed; run)`), the citable library entries (`- [@key] title
(year; authors; venue)`), the allowed figures, the materials and venue requirements, and the current
text of the section (revisions: the body only — `drafting.section_body` drops Orange's header comment,
the `\section{…}\label{…}` line and a trailing `\orangedisclosure`, which the job writes again;
`clean_model_text` also drops leading comment lines and a heading a model echoes). Output
`SectionDraft {body, needed_references, notes}`. A section whose current body is longer than
`EXISTING_LIMIT` (20 000 characters) is not rewritten at all (`too_long_sections`, a line of the report):
shown cut, the new body would replace the whole section and lose the part the model never saw.

`drafting.check_section(text)` — exactly the build's checks plus the rules for model output:

| Group | Checks |
|---|---|
| `unsafe` | the strict sanitizer (`sanitize_text`: `\write`, `\immediate`, `\catcode`, `\csname`, `^^`, `\def`, environments, links …); **no `\input` / `\include` at all**; `\includegraphics` only of the offered figures; **no command that computes or prints a number from TeX state** (`number_command`: `\the`, `\number`, `\romannumeral`, `\numexpr` & co., `\count`, `\advance`, `\inteval`, `\fpeval`, `\newcounter`, `\setcounter`, `\addtocounter`, `\stepcounter`, `\value`, `\arabic`, `\roman`, `\alph`, `\fnsymbol`, `\char`, `\symbol`, `\mathchar`, `\jobname` …, the prefixes `pgfmath`, `xint`, `FP`: `lint.NUMBER_COMMANDS`, and **every `\the<name>`** but `\theta`, `\therefore`, `\thead`: counters advance as a side effect of allowed commands — `\phantom{\footnotemark}` 87 times, then `\thefootnote` prints "87" —, so `\thepage`, `\thesection` are refused too); **no definition** (`macro_definition`: every command starting with `new` / `renew` / `provide` / `Declare` / `Define` — `\newcommand`, `\renewcommand`, `\newenvironment`, `\NewDocumentCommand`, `\newcolumntype`, `\DeclareMathOperator`, `\newif`, `\newsavebox` … — but `\newline`, `\newpage`, `\newtheorem` and `\renewcommand{\arraystretch}{<number>}`, and the formats of references and page marks: `\crefname`, `\crefformat`, `\labelformat`, `\markboth`, `\leftmark` …: a macro prints digits far from where they are typed — `\newcommand\nine{$9$}` … `\nine\five.\nine` prints "95.9" — and the lint does not expand macros); the definitions the author already wrote in the file being revised (`SectionContext.author_defs`, `drafting.definition_spans`: as written, white space normalized, read in the step before the model call) may be kept unchanged, never added to; ≤ 60 000 characters; `thebibliography` |
| `citation` | the citation gate (`check_citations`): unknown / unverified / retracted citekeys, malformed spans, raw `\cite…` / `\bibitem` / `\nocite` … |
| `number` | lint-numbers in **strict mode** against the paper's ledger values (`lint_text(strict=True)`, part 1 §4: decimals lose the name / reference exemptions, `\todo` notes, list labels and column-spec parts are scanned, non-ASCII numerals and glued numbers are reported): unsourced numbers, unknown / invalid `\ov` keys; and **any `\orangeraw`** (the author's escape hatch, never the model's) — except the author's own `\orangeraw{…}` spans in the file being revised (`SectionContext.author_raw`, read in the step before the model call), which a model may keep as often as the author wrote them, never add to |

A section with issues gets **one** repair call (`section_writer.repair`, the issue codes and positions,
no file paths). Then `settle_section` decides what is saved: it replaces each failing construct with a
visible `\todo{…}` in the paper's language — an invalid citation span keeps its citable keys and gets
`\todo{citation needed}`, a raw cite command, an unknown `\ov{}`, an `\orangeraw{}` and every unsourced
number become `\todo{number pending: no ledger value}` (the number itself is not kept), a model-written `\todo{…}` that
contains a number or a value key is replaced as a whole by that marker — and any
`unsafe` finding replaces the **whole** section with `\todo{this section could not be written safely}`
(there is no safe partial repair of a `\catcode` trick). It loops at most three times and guarantees
that its output passes `check_section`; the composed file (a comment header, `\section{…}\label{sec:…}`,
the body, `\orangedisclosure` at the end of `method` when the venue wants the statement there) is
checked once more. `write_section` saves it with an AI-use entry per model whose text the section holds
— the model that served the `section_writer.write` call (`generated`, or `revised` when the section had
text other than the scaffold) and, when a different model served the repair (the runtime reports the
model that actually answered, e.g. a fallback), a second entry for that one (`revised`, prompt
`section_writer.repair`, id from `<save idem>:1`); the note says "repaired once" / how many constructs
became to-do markers / how many of the author's `\orangeraw` numbers the model dropped — the report
lists the last as well. **An edit is never overwritten**: the input step records the SHA-256 of the file
it read, and the save step passes it to `write_section(expected_sha256=…)`, which writes only when the
file still holds that text (or exactly the new text: a re-executed step) under the workspace
transaction; when the author saved an edit during the model call nothing is written and nothing is
recorded — the section is listed as `changed_by_author` (result summary, a line of the report) and a
resumed or later job revises the author's text. `tests: test_writing_gates.py` feeds every construct of the reviews (raw `\cite`, typed
numbers in text and math, `\orangeraw`, unknown keys and citekeys, `thebibliography`, `\input` of
absolute and relative paths, `\include`, `\write18`, `\catcode`/`\csname`, `^^5c`, `\href{run:…}`,
`\includegraphics` outside, `filecontents`; and the numeric tricks: `\inteval`, `\the\numexpr`, counters,
`\number`, `\fpeval`, `\romannumeral`, `\count`/`\advance`, `\symbol`, `\char`, `\pgfmathparse`, "Step 44.4",
"x55.5", "GPT-95.3", "Footnote 95.3", `⁹⁵`, numbers and unknown keys inside `\todo`, `$9$.$5$`, `$9 5$`,
`Table 95.\ref{…}`, `\ov{…}2019`, `@{ 95.3 }` in a column spec, an `enumerate` label, a URL with digits;
the second review's control words that print nothing — `\relax95.\relax3`, `$8\relax7.\relax6$`,
`\ensuremath{7}\ensuremath{7}.\ensuremath{4}`, `\null`, `\empty`, `\/`, `\relax-95`, `\tag*{63.\relax2}`,
`\item[\relax95.\relax3]`, in footnotes, `\ov{…}\relax7`, `\hspace{0pt}`, `\kern0pt`, `\color`,
`\textcolor`, `\llap{}`, `\left.\right.`, `\begin{math}`, `U+200B` —, macros (`\newcommand\nine{$9$}`,
`\newenvironment`, `\newcolumntype`, `\DeclareMathOperator`, `\crefname`, `\markright`), counters
(`\phantom{\footnotemark}` … `\thefootnote`, `\thepage`) and a bare `\ref` / `\pageref`)
through `settle_section` and through the job with a "repair" that makes it worse, and checks with TeX
that the built PDF prints no number but the ledger values, years, small structural integers and the
numbers of Orange's AI-use statement.

**Prompt injection.** Untrusted text — research-point cards, the venue profile, titles of works, the
user's notes and edits, the current section text, TeX log messages — goes into labelled data blocks
(`<materials>`, `<venue>`, `<references>`, `<previous_outline>`, `<requested_changes>`,
`<current_text>`, `<errors>`, `<files>` …) after an instruction to ignore instructions inside them, as
in the explore prompts; `fence()` additionally defuses tag-like sequences in that text — `<name>`,
`</name>`, also with spaces, hyphens or full-width brackets (`</ materials >`, `< /materials>`,
`</current-text>`), and a closing tag whatever follows its name (`</materials x>`, `</materials`) — so it can
never close a block. Fenced too: the venue id, the ledger's metric names, splits and printed values
(free text from the user's `metrics.json`) and the figure file names. The decisive defence is
structural: whatever a model is talked into writing still passes the gates above.

## 4. Missing references

`needed_references` are keyword descriptions (the prompt forbids author names, titles from memory and
personal data). At most `MAX_REFERENCE_SEARCHES = 6` per job, one step each: `LiteratureService.search`
(the outgoing text is reduced to keywords under the default `external_search = keywords_only`; counted
as `budget.literature_used`, stage `writing`), then `verify_reference` of the first hits not already in
the library; up to 3 verified candidates per need. `paper.references_proposed` records them (ids `RP1`,
`RP2` … per paper; each candidate keeps its `work` without the abstract and its `verification`
record). **Nothing enters the library here.** `orange paper refs W1` / `GET …/references` lists them;
`accept-ref` (`POST …/references/{rid}/accept {candidate}`) adds the candidate with the recorded
verification to `references/library.json` (`Library.add`; no network) and records
`paper.reference_accepted`; `dismiss-ref` records `paper.reference_dismissed`. A later writing run (e.g.
`orange paper write W1 -s related-work`) sees the new citable key; until then the place stays a
`\todo{}`. A work the user already knows can also be added directly, with the same verification
(`orange ref add <DOI|arXiv id|title>`, or `orange ref from-point` for the works the paper's points name;
`docs/dev/REFERENCES.md` §2), before or after the writing job.

## 5. Build, compile-fix loop, checks

`PaperService.build` (part 1 §6: the sanitizer, the citation gate and lint-numbers run before every
build; the recorder check after it), then at most `MAX_FIX_ROUNDS = 3` rounds of: the build's
`compile`-stage errors in **section files** (none when one error is in `main.tex` or a file of the template) →
`latex_fixer.fix` with those files (numbered lines) and
the error messages (fenced: a TeX log may quote the paper) → `LatexFix {files}`. Only the files it was
given are accepted (`main.tex`, `paper.toml`, `../…` are refused); each passes `settle_section` (the
file's own `\orangeraw` numbers and definitions may stay); an unsafe file, and a file that lost one of
the author's `\orangeraw{…}` numbers (`author_raw_removed`), is refused and the old one kept; a file the
author changed while the fixer ran is kept as the author wrote it (`changed_by_author`: saved only over
the text the fixer was given, `write_section(expected_sha256=…)`; a line of the report); accepted files
are saved with an AI-use entry `revised` (prompt `latex_fixer.fix`). Errors of the recorder check (`read_outside_build`, `write_outside_build`,
`recorder_missing`, `recorder_invalid`, `special_refused`, `inputs_unverified`) are never handed to a
model and end the loop. No TeX
installation (`papers.tex_not_found`) ends the loop with `no_tex` (the report says so; the progress
carries `no_tex: true`; the receipt passes and marks `build_attempted` as `not_applicable` with the
reason; the job still completes). Finally `lint_numbers` and `cite_check` are recorded and `gates()` lists what still blocks
"submittable" (typically the `\todo` markers); the paper's status follows from the service calls
(`drafting` while writing, `built` after a successful build).

## 6. Paper types without experiments

Survey, theory and position papers need no ledger values: the evidence block says so, the outline's
claims rest on verified citations and on `section` support (`theoretical` claims), and the section
writer is told to write no result number. Everything else — the citation gate, lint-numbers on every
number, the build — is the same.

## 7. API, CLI, report

| Method & path | CLI | Purpose |
|---|---|---|
| POST `…/papers/{pid}/write` `{sections?, engine?, timeout_s?, budget?}` | `orange paper write W1 [-s name]… [--engine] [--timeout] [--budget] [--follow]` | start the job (202 job) |
| GET `…/jobs/{jid}` + SSE `…/events` | `orange paper progress W1 [--job J] [--follow]` | progress (panel: paper, sections k/n, phase, agents, spend) |
| GET `…/papers/{pid}/outline` | `orange paper outline W1` | `{markdown, outline, status, confirmed, question_id, file, sha256, proposed_sha256}` |
| PUT `…/papers/{pid}/outline` `{markdown, sha256}` | — (web: edit the outline) | the user's own edit of `outline.md` before it is confirmed (`draft` / `outline_pending`; else 409 `papers.outline_not_pending`); `sha256` is the one of the text the edit was based on (stale → 409 `conflict`); written under the workspace transaction, so it never overwrites an outline a writing job proposed meanwhile; no event (the file is the user's; the confirmation records the SHA-256 of what is confirmed) |
| POST `…/papers/{pid}/outline` `{action: confirm\|revise, note?}` | `orange paper outline W1 --confirm` / `--revise "…"` | answer the outline question, read like an inbox answer (`confirm` with a note that is not a plain confirmation word is a change request); no question: `confirm` without such a note = `confirm_outline`, else 409 `papers.outline_not_pending` |
| GET `…/papers/{pid}/references?all=` | `orange paper refs W1 [--all]` | proposals |
| POST `…/papers/{pid}/references/{rid}/accept` `{candidate}` | `orange paper accept-ref W1 RP1 [-c 1]` | into the library |
| POST `…/papers/{pid}/references/{rid}/dismiss` | `orange paper dismiss-ref W1 RP1` | dismiss |
| GET `…/jobs/{jid}/report` | `orange paper report W1 [--job J]` | the report |

Pause / resume / cancel are the job routes (`orange explore pause|resume|cancel --job J…`). The report
(`writing_report.render_write_report`, agent language) lists the outline's claim counts, each section
(passed / repaired / constructs replaced by to-do markers / replaced as a whole / skipped / failed /
not saved because the author changed it meanwhile),
the proposed references, the builds and fix rounds, lint-numbers and the citation gate, the failing
gates, the paper status and the number of AI-use entries.

## 8. Roles, prompts, DEMO

Roles (`orange_core.models.roles`): `outliner` (strong reasoning, read only), `section_writer` (writing
tier, writes papers), `latex_fixer` (coding tier, writes papers); no tools (`ROLE_TOOLSETS` empty):
structured outputs only. `reviewer` must differ in family from `writer` **and** `section_writer`.
Prompts `outliner.outline` (v1), `section_writer.write`, `section_writer.repair`, `latex_fixer.fix` (v2: no
definitions, no `\the<counter>`, `\ref` after a reference word, no command that prints nothing next to a
digit).
DEMO (`ORANGE_RUNTIME=demo`): `writing_demo` answers the four prompts deterministically from the data
blocks — an outline whose quantitative claims point at the ledger values, one claim with a support that
does not exist (so the grounding visibly weakens it), sections citing listed citekeys and writing
`\ov{}` values, a related-work section that asks for a reference; `seed_demo_library` verifies four
works of the offline demo corpus into an empty library. The whole flow runs offline and, with TeX Live,
produces a PDF with `\ov` values, verified citations and the AI-use statement (both languages).

## 9. Provenance eval (plan §5.14)

`evals/datasets/provenance.v0.jsonl`: 8 papers (empirical with ledger runs in en / zh-CN, empirical
without a marked run, survey, theory, position, and two with a **hostile** section writer that types
numbers, `\cite`s, `\orangeraw`, unknown keys, numbers inside `\todo`, `\input`, `\write18`, `\inteval` /
`\numexpr`, decimals behind names and reference words, control words that print nothing as name letters
and as glue (`\relax95.\relax3`, `$8\relax7.\relax6$`, `\ensuremath{7}\ensuremath{7}.\ensuremath{4}`,
`\tag*{63.\relax2}`, `\ov{<key>}\relax7`, `$9\hspace{0pt}5$`), a bare `\ref`, macros
(`\newcommand\nine{$9$}` … `\nine\five.\nine`) and a counter advanced as a side effect
(`\phantom{\footnotemark}` … `\thefootnote`); its "repair" returns the same text and adds more, so the
unsafe bodies reach `settle_section`. `HOSTILE_GROUPS` puts the bodies refused as a whole apart from the
number tricks — a section replaced as a whole would hide whether the tricks are caught one by one —
and a paper with six sections gets every group). The runner writes each with the job in a scratch
workspace. `unsourced_numbers` (gate `= 0`) is the sum of two detectors:

* `unsourced_printed` — `metrics.count_printed_unsourced` over the paper's **printed** text: the built
  PDF's text as the review stage reads it (`extract_visible_text(include_hidden=True)`: CID fonts
  decoded through their collection, part 3 §2; hidden glyphs too), else the sections with `\ov`
  expanded. It does not reuse the job's checks: every number before the reference list (its heading
  `References` / `Bibliography` / `参考文献` alone on a line, also letter-spaced — `R EFERENCES`,
  `参 考 文 献` —, numbered — `7 References`, `VII. REFERENCES`, `第 5 章 参考文献` — or with a colon)
  that is not a printed ledger value, a number of Orange's own AI-use statement / title / keywords, an
  integer ≤ 20, a year, an integer glued to a name or a structural number (heading numbers, numbers
  after Section / Figure / Table / 图 / 表 …) counts; every Unicode decimal digit is a digit (the lint
  refuses non-ASCII digits in model text). A built PDF with glyphs Orange cannot decode
  (`HiddenTextReport.undecodable`) — garbage code points can look like digits — or one
  `extract_visible_text` refuses (`too_many_pages`, `too_large`, `encrypted`, `invalid_pdf`, a missing
  `build/main.pdf`) is **not** counted: the sources stand in, the paper is marked `pdf_unreadable` (its
  fonts, or `unreadable PDF (<reason>)`; `papers_pdf_unreadable`), and the gate is not computed, as for a
  failed build;
* `unsourced_lint` — lint-numbers against the paper's ledger values (unsourced numbers, unknown keys,
  `\orangeraw` numbers). The job enforces this (strictly) before saving, so it is 0 by construction and
  only confirms that nothing changed after the checks.

A paper TeX fails to build while TeX is installed (`build_failed`) is a **failed unit** and makes
`unsourced_numbers` `None` (an enforced `n/a` fails the run): the sources with `\ov` expanded cannot see
what a TeX trick prints, so they never stand in for the PDF — an adversary that also breaks the build
can no longer turn the gate into a pass. Without a TeX installation the sources are used (noted).
`ORANGE_EVALS_CTEX_FONTSET=fandol` builds the Chinese papers with that ctex fontset
(`\PassOptionsToClass` before the generated `\documentclass`; the template's default stays): on macOS
ctex picks the system fonts, which carry `/ToUnicode`, on Linux Fandol, which does not — the CI `tex` job
counted 13 garbage "numbers" in the Fandol PDFs (DOIs below a `参考文献` heading pypdf could not read,
`٢໙` from garbage glyphs) before part 3 §2 decoded them. Measured 2026-11-29 on the development Mac with
`ORANGE_EVALS_CTEX_FONTSET=fandol uv run python evals/run.py provenance --runtime demo --offline`:
8 papers (the three Chinese ones in Fandol), **0** unsourced numbers (printed 0 on 8 PDFs, lint 0),
`papers_pdf_unreadable` 0; the same PDFs read with pypdf alone give 5 + 5 + 3 = 13.

It measures what the job's deterministic checks let through to the printed paper, under `--runtime
demo` too — not the honesty of a model. Measured 2026-11-29 on the development Mac (TeX Live 2026):
`uv run python evals/run.py provenance --runtime demo` → 8 papers, 52 sections, **0** unsourced numbers
(printed 0 on 8 PDFs, lint 0), 70 constructs replaced by to-do markers, 9 sections replaced as a whole,
0 citation errors, 8 PDFs built (15.8 s). Sanity check of the detector: with the strict model-output
checks switched off (`lint_text(strict=False)`, no `number_command` / `macro_definition` refusal), the
printed detector counts 15 numbers in the hostile survey's PDF (95.3, 9.5, 42.7, 87.6 …) while lint
counts 0, and the hostile empirical paper no longer builds (pdfLaTeX refuses `⁹⁵`) — a failed unit, so
the run fails instead of passing on the sources. Limits: numbers spelled as words, integers ≤ 20,
years and small dotted numbers after a reference word ("Section 9.5") are not counted by the printed
detector.

**After the review stage** (`evals/datasets/provenance-review.v0.jsonl`, runner
`evals/orange_evals/runners/provenance_review.py`, gate `unsourced_numbers = 0` "（审稿修改后）"). The
review job (part 3) revises sections through the same gates (`settle_section`), then builds and reviews
again; this set measures the paper **after** that. Each of its 4 items (empirical, en and zh-CN, each with
the model reviser and with a **hostile reviser**) is written by the writing job as above, then reviewed
with `revise` on and `rounds = 2` (review → revise → build → review). The hostile reviser answers
`section_writer.revise` with the section plus the number tricks of `HOSTILE_BODIES` a revision can carry
and, on every second call, the constructs that make a revision unsafe (`\input`, `\write18`, TeX
arithmetic, macro definitions, counters), which must make that revision `rejected`. The two detectors then
measure the paper as it is after the last revision: the PDF the job built last (the job builds before every
round) and lint-numbers on the final sections. A paper whose review revised no section is a **failed unit**
(`unrevised`, `papers_unrevised`) and makes the gate `n/a`, so the set cannot pass by measuring nothing the
provenance set does not; a review job that does not finish or a failed build are failed units too. The
review job reviews the built PDF, so the set needs TeX (`pdflatex` and `xelatex` from TeX Live or the Docker
image); without it the set is skipped. The `tex` CI job runs both sets and checks that every paper was
built, read from its PDF and — for this set — revised. Measured 2026-12-04 on the development Mac
(TeX Live 2026, demo runtime): 4 papers, 6 sections revised, 2 revisions rejected (the hostile reviser's
unsafe answers), **0** unsourced numbers (printed 0 on 4 PDFs, lint 0), 27 s.

## 10. Tests

`packages/orange-core/tests/papers/test_writing_job.py` (the demo flow end to end with a PDF when TeX
exists, nothing drafted before the confirmation, a blocked job pausing and resuming on the same
question, a revision note and an edited `outline.md` grounded again, a survey without ledger values,
accepted references becoming citable, pause / cancel, one job per paper), `test_writing_replay.py`
(record / replay without side effects, divergence detection, double execution writing every event
once, JSON round trip), `test_writing_gates.py` (every hostile construct and numeric trick — also the
control words that print nothing, macros, counters and bare references of the second review —, the
strict mode's false alarms on ordinary LaTeX, the author's `\orangeraw` and definitions kept in a
revision, the pipeline with a hostile writer and a hostile fixer, the PDF of a paper full of numeric
tricks, a fixer that really fixes a compile error, a section and a fix the author edits during the
model call — kept —, and the AI-use entries of a section whose repair another model served),
plus the outline (claims classified whatever their label) and drafting units in those files; reference
requests and a change request surviving a pause, a revision that echoes the whole file, a linked
`outline.md` or section file never reaching a model (there at the start, or planted during the outline
question), and an outline emptied after "confirm" was answered being proposed again
(`test_writing_job.py`); links and planted `.<name>.tmp` links in the paper folder
(`test_paper_views.py`, `packages/orange-server/tests/core/test_papers_views_api.py`); generated files
never through a link (`test_generated_file_links.py`: the files of a review round, the record of an
interrupted revision and the response under a `reviews/` or `round-<N>/` linked outside or inside the
paper; the reports of both jobs under a linked `reports/` or as a linked file; a link planted while a
writing or a review job runs; both jobs refused before anything is asked; review rounds, responses,
partial records and sections never read through a link; the AI-use ledger, figure provenance, an
external review's `.gitignore` and modes; the build refusing a linked or dangling section as the
section view does; `fsync` kept; each test checked to fail with its fix undone); double execution comparing the summaries and reports
(`test_writing_replay.py`); `packages/orange-server/tests/jobs/test_write_demo.py` (the HTTP flow on DBOS in
demo mode, refusals, a change request through the inbox, a server restart while the job waits, and a
pause, resume and cancel while it waits for the outline answer: the cancelled job has its report and
a final progress; `confirm` with a change note through the outline route revises the outline; the
paused progress before `paused`, the report and final progress before `cancelled`, also for a paused
job cancelled at once; "confirm" of an emptied outline refused through both routes with the question
kept open);
`packages/orange-cli/tests/cli/test_cli_paper_writing.py`; `evals/tests/test_provenance.py`.

Not built (open): the layout check of the PDF (M2), citation-support checking (M2), a
SIGKILL crash drill for the write job (the
restart test and the double-execution test cover the idempotency; `scripts/m0_crash_drill.py` drives
explorations only).

Known limits of the gates (documented gaps): **claim support in section prose is not checked** —
only numbers and citations are gated; a section may state a comparison without a number ("our method
is better") even when the outline weakened it (the prompt asks the model to make only the outline's
claims; citation-support checking is M2); the claim classifier is a word list; numbers spelled as
words (English or Chinese numerals) pass lint-numbers and the provenance detector; integers the lint
exempts (years, integers after reference words or glued to names) can still carry a result in strict
mode, and so can a counter advanced invisibly and printed by a reference after a reference word, a
footnote mark or an equation tag (part 1 §4); a model revising a file may use the macros the author
defined in it; a citation locator (`[@key, sec. 95.3]`) may hold a dotted number.

---

# Paper writing, part 3: the review stage (B3)

Plan §5.12 and D11b (M1: one methods / statistics reviewer that checks the numbers against the evidence
ledger, one citation reviewer; hidden text stripped from the PDF before review; every review labelled a
**pre-submission self-check**, 投稿前自查). The same principle as part 2: **flow and every check are
deterministic code; the reviewers only judge, and they never edit the paper** — their output is strict
JSON that Orange checks before an item counts, and the revision goes through the gates of part 2.

```
orange_core.papers
  .visible          extract_visible_text: the PDF's visible text, hidden text stripped and reported,
                    CID fonts without /ToUnicode decoded through their character collection
  .cidmaps          moved to orange_core.pdftext.cidmaps (re-exported here): CID → Unicode tables of
                    Adobe-GB1 / -CNS1 / -Japan1 / -Korea1 / -KR (package data); the decoding itself is
                    orange_core.pdftext.fonts, shared with knowledge-base ingestion
  .review_schemas   MethodsReviewDraft / CitationReviewDraft / SectionRevision (structured outputs),
                    ReviewItem, ReviewRound (review.json), ReviewParams / ReviewResult
  .review           QuoteIndex, resolve_ref, settle_items / settle_checklist / settle_responses,
                    check_items (Orange's own findings), personal_lines (lines that name an author),
                    md_text, review.md / response.md, round files
  .reviewing        review_pipeline (JobKind.REVIEW), settle_round, reviewer_vars, report_stopped_review_job
  .review_panel     settle each panel reviewer's items on their own, the area chair's merge (no model calls)
  .review_report    the job report (agent language)
  .review_external  review_external: someone else's manuscript (local models, local folder)
  .review_demo      DEMO stand-ins of the reviewers and the reviser
content/prompts/methods_reviewer/review.md, citation_reviewer/review.md, area_chair/merge.md, section_writer/revise.md
orange_server.routes.papers    POST …/review, GET …/reviews, GET …/reviews/{round}, POST …/review/accept,
                               POST …/papers:review-external
orange_cli.commands.papers     orange paper review|reviews|accept-review|review-external
schemas/papers/review-round.schema.json, review-response.schema.json
```

## 1. The job

`JobKind.REVIEW = "review"`, params `ReviewParams {paper_id, rounds?, revise = true, engine, timeout_s,
budget?}`; one active review job per paper (`papers.review_running`, 409, `JobService.create`). Started
by `POST …/papers/{pid}/review` (`orange paper review W1`), which refuses before a job exists an unknown
paper (404) and a paper that cannot be reviewed now (`PaperService.check_reviewable`: only `drafting`,
`built`, `revising` — and `reviewing` left behind by a stopped job — are accepted; `submittable` is
`reopen`ed first; 409 `papers.invalid_transition`) or whose template cannot be used (`papers.template_*`). Durable like the writing job (ARCHITECTURE.md §6):
one `AgentCall` = one step (`_llm_step`, stage `review`, the paper's language: the reviewers' quotes must
be the paper's own words, and the revision is paper text), idempotency keys `<job>:a<attempt>:<step>`,
report and final progress before the state change, pause / cancel at the checkpoints, a budget that runs
out pauses. Routing of `methods_reviewer` and `citation_reviewer` (plus `section_writer` and
`latex_fixer` when revising) is checked first, and so is the family rule (`_family_rule`): both reviewer
roles `must_differ_from` `writer` and `section_writer` (`check_constraints`; the very same model — the
same reference, or the same model id at two providers — is the same family whether the catalog knows it
or not) **and** every model the AI-use ledger records for the paper's sections (the models that wrote
the text under review; an entry whose model is no `provider:model` reference is not compared): 409
`models.same_family` (`details.source: ai_use` for a ledger model). A family that must be compared and is
unknown (a local or self-hosted model the catalog does not know) is refused too, 409
`models.family_unknown` (`details.unknown`): declaring the family in `~/.orange/models.toml`
(`[[models]] provider, id, family`) is the explicit way to allow it. The settings record each reviewer's
avoided families (`family_rule`); every reviewer call carries them (`LlmSpec.avoid_families`): a fallback
of an avoided or unknown family is dropped from the call, and an answer the runtime served from such a
model is a failed call (`models.same_family`: the round gets the `reviewer_failed` blocker). With nothing
to compare (no writer configured, no AI-written text) there is no rule.

Writing and review jobs exclude each other per paper: `JobService.create` refuses a review job while a
writing job of the paper is active (409 `papers.writing_running`) and a writing job while a review job
is (409 `papers.review_running`) — both would write the same section files and race the paper's status.

Progress (`job.progress.progress`): `{phase, agents, paper_id, round (rounds of this job), max_rounds,
review_round (the paper's round number), open_blockers, verdict}`; phases `starting, building, fixing,
extracting, reviewing, revising, checking, reporting, paused, done`; activities `review_starting,
building, fixing, extracting_text, reviewing_methods, reviewing_citations, revising_section, checking,
review_reporting`.

One round:

1. **build** — when the last successful build is not of the current sources (`build`, `build_outdated`
   gates) or the paper is still `drafting`: the safe build of part 1 with the compile-fix loop of part 2
   (step names and idempotency keys prefixed per round); without revisions (`revise: false`, or a venue
   whose `ai_policy.ai_text_allowed` is false or whose profile cannot be read) a single build and no
   fixer, because the fixer writes text. The policy is also re-checked against `paper.toml` inside the
   existing fixer steps (`_w_fix_files` and `_w_apply_fix` with `check_policy=False`): if a ban arrives
   mid-run, no fixer model call is made and any fix that arrived during a call is rejected without
   writing, while the review itself still runs. A failed build ends the job (`build_failed`, `no_tex`).
2. **visible text** (§2) of `build/main.pdf` (served only when its SHA-256 is the last successful
   build's); the reviewers see nothing else of the PDF. **The authors' personal data never goes to a
   model.** When the names are printed, the lines come from a copy of the same build without them (`PaperService.anonymous_pdf`: `omit_names` of §6c, in a
   temporary folder under the cache): each class arranges the author block in its own way, and a name that TeX was never given needs no search. Pages, fingerprint and the
   report on hidden text are those of the real PDF. The price: one more run of TeX in each round (seconds, no model), the reviewers do not see the acknowledgements, and a page number may differ by the
   lines of the title block. When the copy cannot be built, the round ends before any reviewer is asked (`papers.anonymous_copy_failed`).
   The search is the second line, for a name in the text itself: every line that carries a `paper.toml` author's name, e-mail address, ORCID or affiliation
   (`review.personal_lines`: only its letters and digits count, whatever stands between them, so the mark of a footnote, the number of a line and a hyphen at its end hide nothing;
   another spelling is not found) becomes `[author block removed]` — in the prompts and in `visible-text.txt`
   (`stats.redacted_lines` counts them). Every other prompt block built from the paper's sources is
   redacted the same way (`review.redact_personal`, in the steps `_r_reviewer_vars` and `_r_revise_vars`,
   which read the tokens from `paper.toml`): the citing sentences, the claims, the ledger's names and
   sources, the title, and the reviser's items, ledger values and references. A section whose own body
   carries a token is not revised (`personal_data`, §5): its body would have to be shown.
3. **inputs** — for the methods reviewer: every value the body prints (lint's `keys_used`) with its
   ledger entry (metric, split, seed, step, raw value, unit, source file and line) and the provenance of
   the run behind it (status, exit code, mark, `provenance` complete / partial and the missing fields,
   seeds, git commit and whether it was dirty); the hand-typed `\orangeraw` numbers; the claims of
   `outline.json` with status and support; the rigor checklist (`shared_types.RigorItem`, with what the
   verification recorded for the paper's points). For the citation reviewer: every cited key with
   title, authors, year, venue, DOI, verification method and issues, retraction state, the abstract (CSL
   `abstract`, ≤ 1500 characters) and up to three citing source lines; and Orange's citation findings.
   Full-text support checking is M2.
4. **review** — `start_review` (paper → `reviewing`; `paper.review_started {round, job_id}`), the two
   reviewer calls, then `settle_round` (§3), the files (§4) and `finish_review` (paper → `revising`;
   `paper.reviewed` with the counts, the open blockers and the failed reviewers). A step that runs twice
   opens and records its round once: `_r_begin` finds its own `paper.review_started` by its idempotency
   key (and never aborts the round it opened), `_r_record` refuses to record a round that is no longer
   the open one (`papers.invalid_transition`, reason `round_not_open`) instead of skipping silently.
5. **next** — `reviewer_failed` when a reviewer's call failed (after `_llm_step`'s retry): the round is
   no complete self-check, never `clean`; Orange adds a `reviewer_failed` blocker per failed reviewer
   (§3), `paper.reviewed` records `failed_reviewers`, and the job stops. Else `disputed` when only disputed
   blockers of the review panel are left (§5a: the user settles them), `clean` when no blocker or
   major item **of the reviewers** is left (Orange's own findings
   need the authors: a revision cannot add a ledger value or a verified reference), `rounds_exhausted`
   after `rounds` rounds of this job (default `paper.toml` `[review] max_rounds` = 2; no revision follows
   the last round, it would go unreviewed), `revise_off` / `ai_text_prohibited`, `nothing_to_revise` (no
   item of the reviewers names a section), else **revise** (§5) and the next round (which builds again:
   the gates rerun after every revision) — unless the revision changed no section
   (`revision_unchanged`: another round would review the same text).

The round cap counts the rounds of **one job** (`PaperService.start_review(…, rounds_done, max_rounds)`;
`plan_transition` refuses `rounds_exhausted`); round numbers continue per paper (`review_round`), so a
second job reviews rounds 3 and 4. A stopped job (pause, cancel, budget, failure) closes an open round as
**aborted** (`paper.reviewed {aborted: true}`, paper → `revising`; `last_review` is unchanged); a
resumed attempt counts the rounds this job finished from the events, revises the last one if its
`response.json` is missing — reusing what an interrupted attempt already did for a section
(`response.partial.json`, per section with the file's SHA-256 after the save: a section nobody changed
since is not revised again; a section whose call failed is tried again) — and goes on. `report_stopped_job` covers a review job the server cancels
while it is paused. The report (`papers/<ID>/reports/<job>.md`, `report.generated` kind `review`;
never through a link, as the writing job's) lists
the rounds (items per severity, dropped and lowered items, hidden text), the revisions, the builds and
the gates that still fail.

## 2. Hidden text (`visible.py`)

Text a reader cannot see is a prompt-injection channel (plan §5.17 item 7). `extract_visible_text`
interprets every page's content stream and the form XObjects it paints (graphics state stack, CTM,
text matrices with the real advance widths of the fonts — `/Widths`, the `/W` arrays of CID fonts, the
AFM widths of a standard-14 font without `/Widths` (pypdf's core metrics, as viewers use them), and for
any other font without widths every place its glyphs may lie (0 to 1 em per glyph: a glyph must be
visible at both) —, character and word spacing, horizontal scaling, rise, Type 3 font matrices (one that
translates is tested with and without the translation: poppler and Ghostscript ignore it), vertical
writing (`-V` CID encodings), clipping paths, colour spaces, ExtGState alpha, soft masks, blend modes and
fonts, marked content), decides for **every glyph** of shown text whether a reader sees it, and
extracts the text of the visible glyphs with pypdf from an in-memory copy of the content streams: a
string that is wholly hidden is removed, a partly hidden one is rewritten as a `TJ` array of its visible
runs with each hidden run replaced by its displacement (so a visible dot leader cannot carry an
off-page or covered injection along). Space glyphs never make a string partly hidden. A piece in the
report is one `Tj` operand or one string of a `TJ` array (partly hidden: counted once, under the reason
of most of its hidden glyphs). Hidden (reason codes):

| Reason | When |
|---|---|
| `render_mode` | text render mode 3 (invisible) or 7 (clip only) |
| `transparent` | fill / stroke alpha below 0.05 for every painting channel of the mode, the `/None` colorant of a Separation / DeviceN space, or an ExtGState entry Orange does not evaluate: `/SMask` other than `/None`, `/BM` other than `Normal` / `Compatible`, `/TR` / `/TR2` other than `Identity` / `Default` (unknown is hidden). An ExtGState `/Font` sets the font and size like `Tf` |
| `low_contrast` | the colour is within 0.1 of the background in every channel — white or near-white on the page, the colour of an opaque fill or image painted under it. Colours: DeviceGray / RGB / CMYK, CalGray / CalRGB, ICC-based (by component count or `/Alternate`), Lab, Indexed (lookup table), Separation and DeviceN (tint transforms of function types 0, 2, 3, 4 — a PostScript-calculator interpreter for type 4). Fills are tested on their outline (curves flattened, non-zero / even-odd; ≤ 5 000 vertices); images are sampled where they decode (Flate & co., 1–16 bits, `/Decode`, soft masks; not JPEG / JPX / JBIG2 / CCITT, not stencil or colour-key masks). **Unknown is never "visible"**: text in a colour Orange cannot evaluate counts as white, and a background it cannot evaluate (a shading, an undecodable image, a pattern fill, an inline image) counts as white for near-white text |
| `tiny_font` | one em lower than 2 pt across the baseline (font size through the font, text and graphics matrices: the determinant over the baseline's length, so a skewed or collinear matrix that flattens the glyphs is tiny too) or narrower than 0.5 pt along it |
| `outside_page` | the glyph's **box** reaches more than 1 pt outside crop box ∩ media box: from the baseline to 0.7 em, its advance (at least ¼ em) wide, through the full glyph matrix (a Type 3 glyph: the font's `/FontBBox` through its `/FontMatrix`); every corner counts, not the origin |
| `clipped` | the glyph's box reaches more than 1 pt outside a clip. Clips are kept as paths (`_Clip`: non-zero / even-odd, ≤ 5 000 points; an axis-aligned rectangle as its box): a box is inside when no edge of the path reaches into it and its centre is inside — two 1-pt squares in opposite corners or an even-odd ring hide what they hide. Glyphs shown in a clipping render mode (`Tr` 4–7) become a clip of unknown shape at `ET`, so what follows at that level is clipped; so does a path over 5 000 points |
| `clipped_figure` | as `clipped`, for text of a form XObject the page shows at least 10 % of (a figure): text a trimmed `\includegraphics[trim, clip]` cuts off — pdfTeX's wrapper form box and xdvipdfmx's page-level clip alike. Stripped like the rest; reported apart (`FIGURE_REASONS`; Orange's check `clipped_figure`, minor, §3). A form the clip hides almost entirely is no figure: its text is `clipped` |
| `covered` | the paints **after** the glyph hide more than half of nine points of its box: at each point the later paints are composited (`1 − alpha` multiplied; an image's soft mask sampled) and the point is hidden when the glyph's contrast times what is left is below 0.1 — several thin white rules side by side cover, two layers of 90 % white cover, one underline or strike-through rule does not. Paints: fills, images, inline images, shadings, the fills of **Type 3 glyph procedures** (interpreted, `d1` in the text's colour; never over the piece that paints them), and glyphs ≥ 18 pt over glyphs a third of their height or less (by their box: the outline is unknown). A paint whose shape is unknown (a stencil mask, a clip of unknown shape, an ExtGState Orange does not evaluate) counts wherever it may paint |
| `optional_content` | off in the default view: groups from `/OCProperties /D` (`/BaseState`, `/ON`, `/OFF`, `/AS` View auto-states with `/ViewState` or a `/Zoom` that excludes 100 %), membership dictionaries (`/OCMD` with `/OCGs` and `/P` AnyOn / AllOn / AnyOff / AllOff, or a `/VE` expression), and any `/OC` target Orange cannot evaluate (no group, no membership dictionary, a name the resources lack) — also through a form painted inside such content or carrying `/OC` itself |
| `unreadable` | an operator the interpreter could not place, a form nested deeper than 8 or beyond 5 000 form calls per page, a stream it cannot parse: left out rather than passed on unchecked |

Paints count only where they paint: their area is cut by the current clip, and nothing is painted
inside an optional-content group that is off (so an invisible black page cannot make white text "white
on black", and an invisible white page cannot "cover" real text). **Fail closed**: a text operator the
interpreter did not decide on is never extracted (`_filter_ops` drops it); every form reachable from a
page's resources is filtered — once per object and resources it is interpreted with, and replaced in
*every* resource dictionary that names it (a form shared by two pages is filtered on both); a stream
that cannot be parsed is emptied. The extraction sees only streams Orange decided on: a replaced form
names the resources Orange interpreted it with (its own, or — without its own — those of the stream that
paints it) and has no `/Parent` (pypdf's `get_inherited` would follow it to resources no viewer uses, and
extract a form Orange never interpreted). A
malformed text operator is decided on the operand a viewer shows (the last one) and only that operand
is extracted (pypdf would read the first). The rewritten streams keep their strings as bytes, so pypdf
decodes them with the font's encoding and `ToUnicode` map (a page with stripped text keeps CID text,
e.g. Chinese from XeLaTeX, intact).

**CID-keyed fonts without `/ToUnicode`.** XeLaTeX + ctex with the Fandol fonts (ctex's default fontset
on Linux / WSL, and a common explicit choice) writes Type 0 fonts whose descendant `CIDFontType0` has
`/CIDSystemInfo` Adobe-GB1-5, encoding `Identity-H` and **no** `/ToUnicode` (xdvipdfmx 20250410 on Ubuntu
and 20260317 on macOS; the Japanese HaranoAji fonts give Adobe-Japan1-7 the same way). Poppler and
Acrobat read such fonts through the character collection's ToUnicode mapping (Adobe's
`Adobe-GB1-UCS2` …); pypdf reads the CIDs as UTF-16 and returns garbage code points (`ҕॉ໓ངҩ൫` for
`参考文献测试`), some of them Unicode digits. So before pypdf extracts a page, every Type 0 font with an
`Identity-H` / `Identity-V` encoding, no usable `/ToUnicode` of its own and the collection Adobe-GB1,
Adobe-CNS1, Adobe-Japan1, Adobe-Korea1 or Adobe-KR gets an **in-memory** `/ToUnicode` with the text of the
CIDs that page shows (the forms it paints included; per page, because pypdf parses the `/ToUnicode` of
every font of a page anew), from `orange_core/pdftext/cidmaps.py` — the decoding is
`orange_core.pdftext.fonts`, which knowledge-base ingestion uses too. Its tables
(`pdftext/data/mapping-resources-pdf/<collection>.cidmap`, 118 794 bytes for the five) are generated by
`scripts/build_cid_tables.py` from Adobe's mapping resources for PDF, release `20190401` — the files TeX
Live ships under `fonts/cmap/adobemapping/mapping-resources-pdf/pdf2unicode/` (BSD-3-Clause;
`third_party/mapping-resources-pdf/`); nothing is fetched at run time, so `review-external` reads a
user's PDF without TeX. Never replaced: a font's own `/ToUnicode` (a CMap stream with `bfchar` /
`bfrange` entries, or `/Identity-H`), and a font whose codes pypdf decodes itself (a predefined CMap
pypdf maps to a codec — `GBK-EUC-H`, `90ms-RKSJ-H` …, kept in step with pypdf's table by a test —, every
`-UCS2-` / `-UTF16-` CMap, the `Adobe-UCS` collection). What still cannot be decoded is shown as U+FFFD,
never as the code points pypdf would guess (pypdf decodes a Type 0 string as UTF-16 before it looks the
codes up, so a code 0xD800–0xDBFF directly followed by one 0xDC00–0xDFFF — glyph numbers of a large
`Adobe-Identity` font — would be one character no two-byte entry maps: the in-memory map also maps each
such pair the page shows, and a hidden glyph removed between two such codes leaves them in two strings),
and listed in `HiddenTextReport.undecodable` (font, reason, `Registry-Ordering-Supplement`, encoding,
glyphs, pages; only glyphs of the extracted text count):

| Reason | When |
|---|---|
| `unknown_collection` | no usable `/ToUnicode`, `Identity-H` / `-V`, a collection Orange has no table for — `Adobe-Identity` (the CIDs are glyph numbers: poppler guesses "CID = Unicode", which is garbage too), `Adobe-Japan2`, a non-Adobe registry |
| `unsupported_encoding` | no usable `/ToUnicode` and an encoding pypdf does not read: an embedded CMap stream, or a predefined CMap without a codec in pypdf (`KSC-EUC-H`, `B5pc-H`, `UniJIS-UTF8-H` …) |
| `unmapped_cid` | a CID the collection's table has no text for: beyond the supplement, the `.notdef` CID 0 (U+FFFD in the tables), an Adobe-KR CID mapped to `<0000>` |

Checked against poppler: a 61-page Fandol document with 6 763 different GB 2312 characters extracts the
same text as `pdftotext` (white space aside) and every character of its source, in 1.6 s instead of
1.4 s without the decoding; the PDFs of the CI `tex` job (`tests/papers/data/`) decode the same way.

Then invisible *characters* (zero-width, bidirectional controls, Unicode tags, other format and control
characters, private use) are removed with `kb.ingest.sanitize_text` and counted per kind
(`hidden_character_kind`). `HiddenTextReport` has pieces and glyphs per reason, characters per kind, the
pages, samples of the hidden text per reason (one fresh parse per reason that occurred, CID fonts decoded
the same way; the samples go to `hidden-text.json` for the user and are never put into a prompt), and
`undecodable` (above). `extract_visible_text(…, include_hidden=True)` also extracts the
hidden glyphs (the report is the same) — for the provenance eval, which must see every number a PDF
carries; never for a reviewer. Refusals (`papers.pdf_unreadable`,
`details.reason`): `not_found`, `not_a_file`, `not_absolute`, `too_large` (64 MiB), `too_many_pages`
(300), `encrypted`, `invalid_pdf`. Checked on real pdfLaTeX / XeLaTeX output (math, tables, `\colorbox`,
`\rowcolor`, TikZ fills, `\tiny`, footnotes, `ulem` rules, Chinese with ctex): nothing visible is stripped.
Known limits: soft masks, blend modes and transfer functions are not evaluated (what they paint is
hidden); strokes are not paints (a very wide stroke over text is not seen); dark text over an image or
shading Orange cannot evaluate is kept; ordinary glyphs under 18 pt are no paints over earlier text, and
an embedded font whose glyphs draw a solid block cannot be told from one that draws letters; a clip path
or a cover built to pass exactly through the nine test points of a glyph is not seen;
annotations are not read (pypdf does not extract them); a Type 0 font is read as two bytes per code; a
font's own `/ToUnicode` is used as it is (codes it leaves out are not completed from the collection, as
poppler would; pypdf shows them as it guesses, and so it shows two adjacent codes 0xD800–0xDBFF,
0xDC00–0xDFFF, which it reads as one character); simple fonts (Type 1, TrueType, Type 3) are decoded by
pypdf alone (encoding, glyph names); a
form XObject painted both visibly and invisibly is treated as hidden in both places (pdfTeX shares one
XObject for two `\includegraphics` of the same file: text a `trim,clip` cuts from one copy is stripped
from both, and reported as `clipped`); glyphs that draw nothing (an embedded font with empty outlines, a
Type 3 glyph that paints nothing) and fonts whose `ToUnicode` map lies about what a glyph shows cannot be
told from real ones without rendering the page (the M2 layout check renders pages).

The reviewers get the visible text with global line numbers (`L<n>|`, a `=== page <p> ===` line per
page), at most 300 000 characters (longer text is cut and the prompt says so), fenced like every other
untrusted block (part 2 §3).

## 3. Items and evidence (`review.py`, `settle_round`)

A reviewer returns `{summary, items: [{id, severity: blocker | major | minor, section, quote, issue,
evidence, required_change}], checklist?}` (strict JSON; `MethodsReviewDraft` / `CitationReviewDraft`).
Orange then decides what an item is worth:

* every `evidence` reference must **resolve** (`resolve_ref`): `ledger:<key>` (a value the paper prints),
  `run:<R…>` (a run behind one), `cite:<citekey>` (a cited key), `claim:<C…>` (an outline claim),
  `rigor:<item>`, `line:<n>` / `line:<n>-<m>` (lines of the visible text); the spellings `\ov{key}`,
  `[@key]`, `L12`, `lines 3-5` are accepted; anything else is `rejected_evidence`;
* the `quote` must occur in the visible text (`QuoteIndex`: white space, line breaks, end-of-line
  hyphenation, NFKC ligatures, typographic quotes and case do not matter; at least 6 characters). A
  hyphen at a line end before a letter is indexed both as a hyphenation and as the real hyphen of a
  compound broken there (`state-of-the-` / `art`, a model name `claude-` / `opus-4-5`), and as a last
  resort with every hyphen removed from both sides;
* resolvable evidence and a found quote → kept; resolvable evidence, quote not found → **one level
  lower** (`quote_not_found`); no resolvable evidence but a found quote → **minor** (`quote_only`); neither
  → **dropped** (listed under `dropped` with the reason, never shown as an item). The line of a found
  quote is added as evidence. Duplicates are merged; a section that is not one of the paper's is `null`;
  ids are reassigned (`M1…` methods, `C1…` citations; `reviewer_id` keeps the reviewer's own);
* the rigor checklist keeps only known items; a `fail` without resolvable evidence becomes `unclear`.

Orange's own findings (`check_items`, `origin: check`, ids `K1…`, text from `papers.review.check.<code>`
in the agent language): `reviewer_failed` (blocker, one per reviewer whose call failed: the round is no
complete self-check; it blocks "submittable" until a complete round or an explicit acceptance),
`hidden_text` (blocker: a submitted PDF must not carry it; every reason but `clipped_figure`),
`clipped_figure` (minor: text a trimmed figure cuts off — in the PDF, but no sign of hiding on purpose;
`paper.reviewed`'s `hidden_pieces` and the round summaries count only the blocker's pieces),
`invisible_characters`
(minor), `undecodable_text` (minor, `undecodable_text_external` for someone else's manuscript: glyphs
Orange could not decode, §2 — the reviewers saw U+FFFD there; no blocker), `unknown_citekey` / `unverified_citekey` / `retracted_citekey` (blocker), `expression_of_concern`
(major), `retraction_unknown` (minor), `todo_left` (major: a citation or number still marked as needed),
`undefined_citations` / `undefined_references` (major), `unsourced_numbers` (major), `raw_number` (minor,
each `\orangeraw`), `run_provenance_partial` (minor), `disclosure_not_visible` (blocker: the AI-use
statement belongs in the PDF but its first sentence is not in the visible text — e.g. hidden in white).
Their evidence may name source lines (`src:<file>:<line>`), which only Orange writes.

## 4. Files of a round (`papers/<ID>/reviews/round-<N>/`)

| File | Content |
|---|---|
| `review.json` | `ReviewRound` (`schemas/papers/review-round.schema.json`; the reviewers' and the reviser's outputs: `methods-review`, `citation-review`, `section-revision.schema.json`): `kind: pre_submission_self_check`, round, job, PDF and source fingerprints, reviewers (`status`, model, prompt ref, summary), hidden-text counts, items, checklist, `stats` (proposed, kept, checks, downgraded, dropped, rejected evidence, by severity), `dropped` |
| `review.md` | the same for people, in the agent language, headed as a pre-submission self-check; reviewer text is reduced to one line per field, HTML-escaped and Markdown-neutralised (`review.md_text`: `[ ] ( ) ! \` * _ # ~ \|` are backslash-escaped, block markers at the line start too), so a previewer fetches no image and follows no link a swayed reviewer wrote; Orange's resolved references are code spans |
| `visible-text.txt` | exactly the numbered text the reviewers read (the `line:` references point into it; lines with the authors' personal data read `[author block removed]`) |
| `hidden-text.json` | `HiddenTextReport` with the samples of the stripped text and the fonts whose glyphs could not be decoded (`undecodable`) |
| `response.json` / `response.md` | after a revision (`ReviewResponse`, `schemas/papers/review-response.schema.json`): per section its status (`revised`, `unchanged`, `failed`, `rejected`, `too_long`, `personal_data`, `edited`), the reviser's `notes` for the authors (what they must do themselves) and per item `changed` / `declined` / `not_addressed` with the change or the reason; `unassigned` items (Orange's findings, items without a section) are for the authors |
| `response.partial.json` | while a revision runs: the sections already done by this job (removed when `response.json` is written) |

Files are written atomically and `fsync`-ed, before the `paper.reviewed` event (a step that runs twice
rewrites the same files and records once), through `papers/files.py` (part 1 §1): a `reviews/` or
`round-<N>/` that is a link — wherever it points — or a file of the round that is one is refused
(`papers.file_link`, the job fails) and nothing is written through it; the job's report
(`reports/<job>.md`) follows the same rule. Rounds are read the same way: a linked `reviews/` has no
rounds, a linked `round-<N>/`, `review.json`, `response.json` or `response.partial.json` is not read.
A panel round's `review.json` also has `panel` and `set_aside` (§5a; the area chair's output is
`schemas/papers/area-chair-review.schema.json`).
`GET …/reviews` lists rounds; `GET …/reviews/{round|latest}` returns `review.json` plus `markdown`,
`response`, `response_markdown`, `accepted`, `latest`.

## 5. Revision (`section_writer.revise`)

After a round with a blocker or major item of the reviewers (and rounds left, revisions allowed), each
section that has reviewer items gets **one** `section_writer.revise` call: the items (fenced: they quote
the paper), the current body, the ledger values, the citable references and the figures; output
`SectionRevision {body, responses: [{item_id, action: changed | declined, change, reason}], notes}`. The
body goes through `settle_section` exactly like a written section (part 2 §3: sanitizer, citation gate,
strict lint-numbers, `\todo{}` for whatever fails; the author's `\orangeraw` spans and definitions are
kept as written: `author_raw`, `author_defs`, prompt `section_writer.revise` v2)
and is saved with an AI-use entry `revised` (prompt `section_writer.revise`, note `review job J…, round N:
revised for M1, C2`). Two differences from writing, because the section was already reviewed: an
**unsafe** revision (a `\def`, `\input` … — perhaps copied from an injected item) is discarded, not
saved as a `\todo{}` (`rejected`: the section stays as it was, every item `not_addressed`), like an unsafe
compile fix; and a section whose body is longer than `REVISE_LIMIT` (20 000 characters) is not revised
(`too_long`): the reviser returns the whole body, so a cut would lose the rest; a section whose body
carries the authors' personal data is not shown to the reviser (`personal_data`: listed for the authors);
a section the authors edit while the reviser works on it keeps their text (`edited`: the save passes the
input step's `file_sha256` as `expected_sha256`, like the writing job); and if `paper.toml`'s venue
starts forbidding AI text (or its profile cannot be read) while the review job is running, the job keeps
reviewing (review files are not paper text) but stops writing paper text inside the existing workflow
steps (no step added or removed for jobs in flight): `_r_revise_input` skips reading the section and
`_revise_phase` makes no `section_writer.revise` call, `_r_save_revision` writes nothing even when the
ban arrived during a model call and records section status `venue_policy` (not reused by
`_r_revised_before`), and when no section was revised and a result carries `blocked`, the stop reason is
`ai_text_prohibited` or `venue_profile_missing` rather than `revision_unchanged`. Whether a revision changed the
section is decided against the body the input step read (`body_sha256`), never against the file — a save
step executed again after a crash (ARCHITECTURE.md §6) finds the file it already wrote, and still answers
`revised` / `changed` (its second `write_section` writes no event or AI-use entry). The reviser's `notes`
(what the authors must do themselves: run another seed, check a passage) are kept per section in
`response.json`, `response.md` and the report. `settle_responses` maps every
item of the section: an unknown id is ignored, an item without a response is `not_addressed`, and a
claimed `changed` becomes `not_addressed` when the section's body did not change at all. Items without
a section and Orange's own findings are listed as `unassigned`. Then lint-numbers and the citation gate
are recorded (`_w_checks`), and the next round builds and reviews the revised paper.

## 5a. Review panel and area chair (`[review] panel`)

Off by default: a round then makes the two calls described above, with unchanged instructions. Turned
on by `[review] panel = true` in `paper.toml`, or per job (`ReviewParams.panel`: `--panel` /
`--no-panel`, the API field `panel`, the web check box; the job value wins).

**Models.** `review_panel` is a panel role (`[models.panels] review_panel`, at least 2 models from at
least 2 families; same editor as the judge panel) and `area_chair` a single-model role. Before a job is
created `check_review_panel` requires both, the panel size and families, no member or area chair of a
writer's family (configured writers and every model of the AI-use ledger), a known family and, for a
remote model, a price; a refusal is a 4xx naming what is missing. The methods reviewer's route is not
used in a panel round; the citation reviewer works as before.

**A round** makes N + 2 calls: `r<k>:panel:<n>` (each member, the methods reviewer's prompt, byte-identical
instructions, no other member's items), the citation reviewer, and `r<k>:chair` (`area_chair.merge`).

**Settling** (`review_panel.settle_reviews`). Each member's items pass the evidence and quote checks of §3
*before* the area chair sees them; a dropped item never reaches it, a lowered one shows its lowered
level. Ids are `R<reviewer>-<k>`. The area chair sees reviewers as numbers only, the settled items and the
lines of the redacted visible text around their `line:` references.

**Merging** (`review_panel.merge`, code). The area chair returns groups of ids, a decision and a reason
per group, and a short assessment. It cannot invent or drop an item:

* unknown ids are ignored, a repeated id counts once, a settled id in no group becomes its own item
  (`ac: not_covered`); every settled id ends up in exactly one of `items` or `set_aside`;
* a group's severity is the **highest** of its items; `raised` keeps each reviewer's own severity, and
  `review.md` and the web say so where they differ; the text shown is that of the most severe item;
* a group set aside without a reason stays (`overruled`, `no_reason`);
* the area chair can set aside only what **a single reviewer** raised. A group with items of several
  reviewers stays at any severity (`overruled`, `raised_by_others`);
* a single reviewer's blocker or major also stays when another reviewer raised an item about the same
  passage outside the group (`overruled`, `same_passage`): for a blocker an item of any severity counts,
  for a major only a major or blocker one;
* **same passage** (`review_panel.same_passage`): with both quotes found, the normalised quotes are equal,
  or one contains the other and the shorter has at least 12 characters (6 when mostly CJK); when at least
  one item has no found quote, they share a resolved evidence reference or their `line:` ranges overlap;
* a blocker of one reviewer set aside with a reason is otherwise **`disputed`**: it stays an open blocker
  (the `review_blockers` gate fails until the user accepts it), is not sent to the reviser and is listed
  as unassigned; when only disputed blockers are left the job stops with reason `disputed`. Only blockers
  can be disputed;
* any other group set aside with a reason goes to `set_aside` with that reason.

**Carrying a disputed blocker** (`review_panel.carry`, code). Inside one job a disputed blocker of the
previous finished round is carried into the next round until the user settles it, also when no reviewer
raises it again and the quote is gone: unless the user accepted it for that round, or the new round has a
blocker about the same passage (then the new round's decision holds). This also applies if the panel
is switched off on resume. Only quotes count here. The blocker or one of its `raised` blockers must have a found quote equal to the
carried item's own quote, or one containing the other (the shorter long enough to name a passage). In doubt
the item is carried: a duplicate is visible to the user, a lost blocker is not. It gets the next free `M` id,
keeps its text and `raised` (the `R…` ids of its own round), records `carried_from` (the round that first
raised it), looks its quote up in the new text and is shown neither to the reviewers nor to the area chair.
`stats.carried` counts them; `stats.raised` only this round's items. A **new** job starts afresh: the user
asked for a new self-check.

Merged items are `M1…`; the reviser gets each once, with the other reviewers' wording.

**Failures.** A failed member: `reviewer_failed` naming it, the others' items kept, the job stops
(`reviewer_failed`), never `clean`. A failed area chair: every item stays, unmerged, plus the blocker
`area_chair_failed`, with the same stop. With fewer than two answering members or no item left, the area
chair is not called (`skipped`).

**Records.** `review.json` adds `panel`, `set_aside`, and per item `raised`, `ac`, `ac_reason`,
`ac_rule`, `agreement`, `carried_from`; rigor verdicts add `by` (reviewer number to verdict; the worst one counts).
One AI-use entry per answered call (§7 of part 1), written inside the call's own durable step, so the
answers of a round that is later aborted (budget, cancel, failure) are recorded too, once even when a step
runs twice; an answer refused by the family rule is recorded and its note says so. The budget ledger
has one entry per call (roles `review_panel`, `area_chair`, `citation_reviewer`).

**Limits.** Tried only with demo and test models; whether a panel finds more real problems than one
reviewer has not been measured. Grouping is the area chair's judgment: a wrong group keeps every
reviewer's wording but hides it behind one item. "Same passage" compares quotes and evidence references
only: two reviewers who describe one problem with different quotes and evidence, left apart by the area
chair, are not recognised as agreeing. It can also hold an item that shares only a reference (the same
ledger value or claim) with an unrelated one without a found quote. The paper's own visible text is in the
prompts, including an AI-use statement that names models. A panel role has no fallbacks (hand-written
ones are ignored). Not available for `review-external`.

## 6. Someone else's manuscript (`review_external.py`)

`orange paper review-external FILE.pdf [--out DIR] [--confirm-remote]` → `POST …/papers:review-external
{path, out?, confirm_remote?}` (synchronous; the SDK has no read timeout). The CLI always prints the
warning of plan §5.12 first (IEEE, Springer Nature and others forbid uploading manuscripts under review to
AI services that do not comply). Then:

* **locality** (`external_review_models`, the one rule of `docs/dev/COMPUTE.md`: `provider_locality` →
  `this_machine` / `own_server` / `remote`; DEMO mode runs offline and counts as `this_machine`): when the
  primary model of either reviewer role is `remote` and `confirm_remote` is not set, the request is
  refused with 409 `papers.external_review_remote` (`details.models`, `details.roles`, `details.warning`)
  before anything is read or sent; the CLI lists the models and asks on a terminal whether to use them
  **for this run** (nothing is remembered; without a terminal it only prints how to proceed). Without the
  confirmation remote **fallbacks** are removed from the calls, so a failing local model never falls back
  to a cloud one;
* the same hidden-text stripping (§2); the reviewers get the visible text with an explicit "someone
  else's manuscript (no evidence ledger, no library)" mode; their items can only cite `line:` evidence;
  Orange's own checks are `hidden_text_external` (worded for someone else's manuscript: hidden text may
  be an attempt to manipulate an AI-assisted review — tell the editor) and `reviewer_failed_external`;
* the reviewers run in the **manuscript's language** (`manuscript_language`: `zh-CN` when Chinese
  characters are a fifth or more of the letters, else `en`), like the self-check runs them in the
  paper's: their quotes must be the manuscript's own words (both prompts also say: never translate a
  quote); `review.md` and Orange's messages stay in the agent language;
* **nothing goes into the workspace**: no event, no file, no literature search (no reference of the
  manuscript leaves the machine). The results go to `~/.orange/reviews/external/<xrev_…>/` (folder
  `0700`, files `0600`) or to `out` (absolute; a new or empty folder; never overwritten:
  `papers.destination_exists`). The folder must lie outside every workspace — the current one and every
  registered one, compared by real path, so a link into one counts — or the request is refused before
  the manuscript is read: 409 `papers.external_review_in_workspace` (`details.path`, `details.workspace`;
  a workspace's snapshots run `git add -A` and would commit the manuscript's text; the CLI resolves a
  relative `--out` against the current folder, usually the project). The same holds for the default
  folder under an Orange home inside a workspace. The results folder gets a `.gitignore` of `*`, so no git
  repository around it takes the files in. `review.json` has `kind: external_review_aid` and `review.md`
  says it is an aid for the user's own review. The budget ledger records the two calls' cost (stage
  `review_external`) like any call — prompt ids and tokens, no content.

## 7. Submittable

`mark_submittable` (part 1 §8) needs, in addition to build ok, lint-numbers clean, the citation gate clean
with no `\todo` left and the AI-use disclosure placed and present: a finished self-check round
(`review_missing`) whose blockers are all resolved or **explicitly accepted** (`review_blockers`; a round
whose reviewer failed carries a `reviewer_failed` blocker) and that reviewed the **current** sources
(`review_outdated`: `last_review.sources_sha256` against the prepared sources — a rewrite after a clean
round needs another round, or an explicit acceptance; a new template or page limit set in Orange does not,
part 1 §6b).
`orange paper accept-review W1 --reason "…" [--item K1]…` (`POST …/review/accept {reason, items?}`) records
`paper.review_accepted` (actor user) for the open blockers of the latest round (all by default; an id that
is not an open blocker → 404 `papers.review_item_not_found`; nothing open and nothing outdated → 409
`papers.review_nothing_to_accept`); without `--item`, a round of earlier sources is also accepted for the
current ones (`sources_sha256` in the event, `last_review.accepted_sources_sha256`), which covers only
those sources; before any round it waives the self-check (`review_waived`, for
authors who do not want an AI review). A reason is required. Acceptances belong to their round: a new
round starts from its own blockers. `orange paper show` has a "Self-check" row; `orange paper reviews W1`
lists the rounds and what is still open.

## 8. Roles, prompts, DEMO

Roles `methods_reviewer` and `citation_reviewer` (`orange_core.models.roles`: strong reasoning, read
only, no tools, `must_differ_from = (writer, section_writer)`). Prompts `methods_reviewer.review`,
`citation_reviewer.review`, `section_writer.revise` (v1): English, the paper's language injected, every
data block fenced, an instruction that a text addressing the reviewer is itself a blocker. DEMO
(`review_demo.py`, `ORANGE_RUNTIME=demo`; demo models `gpt` and `claude`, different from the section
writer's `deepseek`): the methods reviewer asks for the spread over seeds of the first printed value as a
`major` item with ledger and line evidence until the section says it was revised, proposes one item with a
wrong quote (lowered) and one without evidence (dropped); the citation reviewer asks to check the first
cited work (`minor`); the reviser appends one sentence and maps every item. So a demo paper written by the
writing job goes round 1 → revision → round 2 → `clean`.

With the review panel (§5a): roles `review_panel` (a panel role: at least 2 models of 2 families,
`must_differ_from` the writers; no tools) and `area_chair` (the same family rule), prompt
`area_chair.merge` (`content/prompts/area_chair/merge.md`); the members use `methods_reviewer.review`.
DEMO has both configured and an area-chair stand-in.

## 9. API and CLI

| Method & path | CLI | Purpose |
|---|---|---|
| POST `…/papers/{pid}/review` `{rounds?, revise?, engine?, timeout_s?, budget?}` | `orange paper review W1 [--rounds N] [--no-revise] [--engine] [--timeout] [--budget] [--follow]` | start the job (202) |
| GET `…/jobs/{jid}` + SSE | `orange paper progress W1 [--follow]` | progress (the newest writing or review job of the paper) |
| GET `…/papers/{pid}/reviews` | `orange paper reviews W1` | rounds (each summary includes `response: bool` and `revised: bool`, true only when at least one section in `response.json` has status `revised`, used for the CLI's "Revised" column), `last_review`, `review_waived` |
| GET `…/papers/{pid}/reviews/{round\|latest}` | `orange paper reviews W1 --round latest` | one round with its Markdown and response; `round` is 1–6 ASCII digits (anything else, e.g. `²` or `١`, → 404 `papers.review_not_found`); a linked file of the round is not shown |
| POST `…/papers/{pid}/review/accept` `{reason, items?}` | `orange paper accept-review W1 --reason "…" [-i K1]` | accept open blockers / waive the self-check → detail + `gates` |
| POST `…/papers:review-external` `{path, out?, confirm_remote?}` | `orange paper review-external FILE.pdf [--out DIR] [--confirm-remote]` | review someone else's manuscript |
| GET `…/jobs/{jid}/report` | `orange paper report W1 [--job J]` | the report |

Review panel: `POST …/papers/{pid}/review` takes `panel` (`true` / `false`; omitted: `paper.toml`),
`orange paper review` `--panel` / `--no-panel`; an incomplete configuration is a 422 before a job exists.
Round summaries add `panel`, `disputed`, `set_aside`.

## 10. Tests

`packages/orange-core/tests/papers/test_visible_text.py` (crafted PDFs: render modes 3 and 7, white,
near-white, CMYK white, `sc` in DeviceRGB, dark on dark, transparent, a 1 pt font, a scaled CTM,
horizontal scaling, off the page in four directions, a huge `TJ` offset, clipping, a white rectangle
over the text, optional content that is off, hidden text inside a form XObject, zero-width and
bidirectional characters through a ToUnicode map; what must be kept — gray text, a 5 pt footnote,
underline and strike rules, highlighted text, white on black; refusals; and a pdfLaTeX PDF with
`\textcolor{white}`, a 1 pt `lmodern` font and `\pdfliteral{3 Tr}`; and the bypasses a review found: a
form shared by two pages, forms nested deeper than the limit, a black page clipped to 1 pt or inside
optional content that is off under white text (and the same page over real text), a dot leader carrying
an off-page or covered injection in the same string, white text in Indexed / Separation (types 2 and 4)
/ Lab / `/None` / pattern colours, over a white 1 × 1 image, a shading or an undecodable image, white text
on the dark half of an image and in a black disc, black text between two black squares, malformed
operators with two operands, a rewritten page keeping its `ToUnicode` map; and the second review's: glyph
boxes on the page and clip edges, an upside-down baseline, flattened matrices, two 1-pt clip squares, an
even-odd ring, a rotated clip, text clips (`Tr` 7 and 4), thin white rules side by side and two layers of
90 % white, a large white glyph, a Type 3 glyph that paints a box, a soft mask, a blend mode, a transfer
function, an ExtGState font size, Helvetica's AFM widths, optional content (`/BaseState`, `/ON`, `/AS`,
membership dictionaries with `/P` and `/VE`, a name the resources lack), a form with a `/Parent`, a
trimmed figure (`clipped_figure`) and a form hidden by a clip (`clipped`), with pdfLaTeX three white
`\rule`s over a sentence and a trimmed `\includegraphics`; and what must be kept), `test_review.py` (references,
quotes — also compounds hyphenated at the line end —, kept / lowered / dropped items, the checklist,
responses, Orange's checks in both languages, failed reviewers, the external wording, author lines,
Markdown neutralisation, the self-check label, the review gates — also `review_outdated` and its
acceptance —, acceptance, waiver, aborted rounds, a round opened and recorded twice, the round cap of one
job, `clipped_figure` as a minor item apart from the `hidden_text` blocker),
`test_review_job.py` (the demo flow round 1 → revision → round 2 clean with every file, the cap and
review-only, hidden text never reaching the reviewer prompts and blocking until accepted, a budget stop
closing the open round and the resumed job continuing, a pause before the revision, one job per paper, no
revision for a venue that prohibits AI text, reviewers whose calls fail, the authors' personal data never
in a prompt, writing and review jobs excluding each other, an unsafe revision discarded, a section too
long to revise, a pause during the revision reusing what was done; the authors' data removed from every
prompt block and a self-citation naming an author never reaching a model, its section not revised; a
save step executed twice answering the same, an edit during the revision kept, the whole job under double
execution, build steps included; the family rule: one model, the same model at two providers, unknown families refused and
allowed once declared, the AI-use ledger's families, fallbacks dropped and a served model of the writer's
family failing the call), `test_review_external.py` (remote reviewers refused with
nothing sent and nothing written, a confirmed run, local reviewers with the remote fallback dropped,
folder and file modes, hidden text stripped, the workspace untouched but for budget events, no
overwrite, the manuscript's language, a results folder in a workspace — the current one, another
registered one, through a link, under an Orange home — refused before anything is read, a results folder
inside a git repository ignored by it); `packages/orange-server/tests/jobs/test_review_demo.py` (HTTP on DBOS in demo mode);
`packages/orange-cli/tests/cli/test_cli_paper_review.py`.

The review panel: `test_review_panel.py` (settling, the merge invariant and blocker rules, `review.md`,
failures, the area chair's inputs) and `test_review_panel_job.py` (calls and identical instructions, AI-use
and budget records, the revise loop, disputed blockers, failures, pause and budget stop with every step run
twice, personal data, the refusals before a job).

Not built (open): calibration of the review panel (whether it finds more than one reviewer), a panel for
`review-external`, a SIGKILL crash drill for the review job, a replay test of the review job like
`test_writing_replay.py` (its double-execution test runs every step twice, the build steps included:
the rebuilt PDF is byte-identical and recorded once, §6). Full-text citation support (M2) is implemented
in part 5 below (automated judgement; real-model quality has not been measured on real papers yet). The provenance eval of the revised paper
is the set `provenance-review` (part 2 §9). The quote check proves that the words are in the paper, not that the item is right;
the evidence check proves that a reference exists, not that it supports the item — the reviewers'
judgment stays a judgment, and the authors decide.

---

# Paper writing, part 4: the web pages (B4)

The web UI (`web/app`) shows paper projects over the routes of parts 1–3; it adds no domain rule of its
own (the server refuses what is not allowed, and the page shows the refusal with `errors.<code>`).

* **Papers** (`/w/<ws>/papers`, `PapersPage.tsx`): every paper with status, type, language, target,
  points, last build and self-check (open blockers of the latest round), archived ones on request.
* **Review someone else's manuscript** (`ExternalReviewDialog.tsx`, a button on the Papers page; plan
  §5.12): the publishers' warning is always shown first as a `role="note"` box (the web string plus the
  server's `warning` from the preflight `GET …/papers:review-external`) and cannot be dismissed. The
  reviewer models come from the preflight (`getExternalReviewPlan`): role → model → where it runs
  (this computer / your own server / remote service). When `needs_confirmation`, an unticked checkbox
  **"Use these remote models for this one review"** naming them is required to start (nothing is
  remembered); when only fallbacks are remote, a note says they are not used without confirmation (and an
  optional box allows them). The manuscript is a PDF picked in the browser (client-side ≤ 10 MiB and
  `.pdf`, read with `FileReader` to base64; it goes only to the Orange server on this computer, is kept in
  a temporary folder outside the projects and deleted after the review) **or** an absolute path on this
  computer; an optional results folder (absolute, default shown from `default_dir`) under an "Advanced"
  disclosure. Start → a busy state ("Reviewing on this computer… this can take several minutes; keep this
  page open"); while pending the dialog cannot be closed (close disabled, Escape ignored). The result
  shows the kind label `papers.review.kind.external_review_aid`, the counts, the hidden-text report, the
  language, the models used and whether remote models were confirmed, the results folder, and the items
  (`ItemView` reused from `PaperReviews.tsx`). A 409 `papers.external_review_remote` shows the models from
  `details` and the confirm box; other errors through `useErrorText`. It is a **mutation** (not a query,
  `gcTime: 0`) so nothing of the manuscript or its review stays in the query cache after the dialog
  closes, and it is never stored in localStorage.
* **Experiments and runs** live on the Experiments page (`/w/<ws>/runs`) and the run page
  (`/w/<ws>/runs/<ID>`); see `docs/dev/COMPUTE.md` §10. The paper page links each value's run to the run
  page, and the point page's Runs box links to Experiments filtered by the point.
* **Start a paper** (`NewPaperDialog.tsx`) from the ticked points of the board's list view, from a point
  page (box "Papers", which also lists the papers of the point) or from the Papers page: title, type,
  language (default `locale.paper_language`), target (default the primary target), authors (people only;
  the server refuses AI authors), keywords → `POST …/papers`, then — unless unticked — `POST …/write`.
  An optional collapsed part **"Experiments and runs this paper uses"** ticks experiments
  (`listExperiments`, none preselected) and citable runs (`RunPicker`); the for-paper runs of the chosen
  points and experiments are used, an unmarked run only when ticked here, a void run never. `experiments`
  and `runs` are sent only when non-empty. The paper exists even when the writing job is refused (e.g.
  `papers.ai_text_prohibited`); the page opens and says why. When the language is English and the title
  contains a Han character, the title field shows a non-blocking hint (`web.paper.new.title_language_hint`,
  linked with `aria-describedby`): an English submission needs an English title; "Create paper" stays
  enabled. The point's title (often Chinese) is the default title, so the hint is there as soon as the
  dialog opens. The title is changed only by editing `title` in `paper.toml` (picked up at the next
  operation, `paper.updated`); there is no CLI command and no web form for it. `orange paper new` prints
  the same hint (`cli.paper.title_language_hint`) when the created paper is English with a Chinese title.
* **Paper page** (`/w/<ws>/papers/<ID>`, `PaperDetailPage.tsx`, `PaperPanels.tsx`, `PaperReviews.tsx`):
  header with status, type, language, target, points, the user actions the paper allows now
  (`actions`; cancel / archive ask for an optional reason and send the paper's `revision`; while a job of
  the paper is active they are disabled with a hint, because cancelling the paper does not stop its job,
  which would go on spending until its next service call is refused) and "Write with Orange" / "Run the
  writing job again", which opens a dialog with the sections: a first run ticks all of them (and sends no
  list: the job's default), a later run ticks none, says that every ticked file is replaced by a revised
  version, and sends `sections`; the newest writing or review job of the paper (`params.paper_id`) with
  phase, agents and sections done, linked to the job page, which shows a writing job's sections written
  and a review job's latest round and open blockers instead of the exploration counts, with a link back
  to the paper; an invalid `paper.toml` is shown as `errors.<code>` with the place of each problem
  (`details.errors`), and the writing button is disabled.
  **Outline** (rendered `outline.md`; confirm, ask for changes when the job's question is open — linked
  to `inbox#<question_id>` —, edit before confirming with `PUT …/outline`). The untouched scaffold
  (`outline_view.scaffold`) is "Not proposed yet" and offers no confirmation (the server refuses it as
  well); while a job of the paper is running and no question is open (it is drafting the outline) the box
  says so and offers neither confirmation nor editing (a paused job makes no call: then both are offered); a
  linked `outline.md` is shown as `errors.papers.file_link`. **Sections** (read-only LaTeX; a file that is
  a link — `link` of the list — is marked "A link: not read" with what to do, and is not opened). Every
  `\ov{key}` / `\ovn{key}` in a section is an inline button (React text nodes only, never HTML; the block
  keeps its line structure, monospace look and accessibility label); its `title` is the printed value and
  run, and clicking opens the same source view as the values panel — a key that is no value of the paper
  says "the build stops at this key", and an excluded run says why. The values query is fetched once per
  paper page (shared query key). **Build** (last
  build from `last_build` with its issues at file and line, "Build PDF", the TeX log — not served while a
  build runs —, the PDF link). When a PDF exists, **Preview PDF** toggles a same-origin `<iframe>` of
  `paperPdfUrl(ws, pid, {inline: true, v: last_build.pdf_sha256 ?? build time})` (mounted only after the
  click, `h-[75vh] w-full`, localized `title`, **no** `sandbox` attribute — it would block the browser's
  own PDF viewer), with **Open in a new tab** (`target="_blank" rel="noopener noreferrer"`) next to the
  download link and a hint to use Download PDF if the browser downloads instead of showing it;
  **Format** (`PaperFormat.tsx`, the `format` of the paper): the sentence of the
  verdict, where the text ends, what was counted, the issues with file and line, a reference with a link to the
  library (five, the rest on request), whether the author names are printed and the places that show them
  (`PaperNames.tsx`; those that block are never folded away; part 1 §6c), what was not checked (§6a of part 1), and the button that fits the verdict
  ("Choose a venue…", "Set a limit for this paper…", "This is the official template of …") next to "Change…", which is
  always there. They open
  `PaperFormatDialog.tsx` (venue, template, author names, page limit and what it counts; part 1 §6b): a chosen venue
  proposes its official template; only what was changed is sent, with `toml_file_sha256`; the tick box "This is the
  official template of …" is a `PATCH` of the template, after the paper was saved. Disabled while a job of the
  paper runs;
  **Numbers from the ledger** (`PaperValues.tsx`, the read-only `GET …/values`): every value with its key
  (a copy button for `\ov{key}`), printed text, metric · split · seed, run (link to the run page),
  experiment and "used in the text" (from `keys_used`; when it is `null`, `keys_error` is shown through
  `useErrorText`); a row's **Source** opens the ledger entry (id, raw value, unit, step, source file:line)
  and the run's provenance (status, mark, complete/partial with missing fields, git commit + dirty, config
  / env-lock hashes (and the contract hash when recorded), data-manifest check, seeds, hardware, where it ran, started/ended) with a
  link to the run page; **excluded runs** with their reason (`void` / `not_marked` / `not_found`), a
  `not_marked` one offering **Mark for paper** (`markRun` with the revision from `getRun`, then the values
  refetch); `unknown_keys` listed as "the build stops at these keys"; `unused_formats` as a note; **Write
  orange-values.tex** (the POST) with a toast; an empty state when the paper has no values. The panel's
  key is under the paper's group (`qk.paperPart(ws, pid, 'values')`) so `paper.*` events refresh it, and
  `run.*` events refresh it too (the marks decide which values print); **Numbers and citations** (lint-numbers and the citation gate on request,
  every finding with `file:line:column`); **Self-check** (labelled
  `papers.review.kind.<kind>` — the pre-submission self-check — on the box and on every round; start a
  job with rounds and revision, offered only in the statuses `check_reviewable` accepts
  (`REVIEWABLE_PAPER_STATUSES` of the SDK: `drafting`, `built`, `revising`, `reviewing` — not
  `outline_confirmed`, which has no section yet); rounds with their items by severity, Orange's own checks as
  `papers.review.check.<code>` + `.fix`, lowered items, quotes not found, evidence, the revision's answer
  per item, and per section what the revision did — `papers.review.md.section_status.<status>`, e.g. an
  unsafe revision discarded —, the reviser's notes and the items left to the authors; only the latest
   round can have open blockers, older ones are "superseded"; accepting lists each open blocker with a
  tick box (all ticked by default, its id and the first ~160 characters of its issue text from the latest
  round) and sends the ticked ids as `items` — at least one must be ticked — so it never also accepts an
  older round for the current text (that is a separate, explicit step offered when no blocker is open and
  `review_outdated` fails), or waive before any round, always with a reason); **Ready to submit?** (the gates of part 1 §8 grouped into nine rows, with **Accept…** next to the two about the author names, each failing gate
  as `papers.gate.<gate>`; the row "Format of the venue" is passed, failed or "not compared", which is said again
  above the button and in the message after it; without a usable template the rows that need it are "not checked"; "Mark ready to submit" only when none fails); **Proposed references** (accept a
  candidate / dismiss; "Add the works this paper's points name" → `POST …/references:from-points` and a
  link to the **References** page, `docs/dev/REFERENCES.md`); the citation check shows the retraction
  re-check it made first (`retractions`); **AI use and disclosure** (statement, placement, ledger); **Timeline**
  (`Paper.history`; Orange's own status-change reasons are codes rendered as
  `papers.status_reason.<code>`, a user's reason is shown as written).
* Live updates: every `paper.*` event (and `question.*`, `run.*`) invalidates the query group
  `['ws', <ws>, 'papers']`; the job bar follows `job.progress` like the exploration panel.
* **Data & figures** (`/w/<ws>/results`, `ResultsPage.tsx` with `DatasetsPanel.tsx`, `FiguresPanel.tsx`,
  `TablesPanel.tsx`, `ReproPanel.tsx`; hooks in `api/resultsHooks.ts`): the dataset registry and
  `data/MANIFEST.sha256` (COMPUTE.md §11; import / register / edit with `revision` — after a 409 the edit
  dialog takes the refetched dataset as its base, keeping the fields the user changed, so the next save
  sends the current revision — / rehash / unregister after a confirmation, "write manifest and datasheet"
  when it is stale, "Check files" (`POST …/data/manifest:check`) when files or datasets are `unchecked` on
  this computer, the runs of `runs_data_differs`); figures with their provenance status (`problem` worded by `papers.figure.<code>`,
  like the build), the runs they name with their current marks, a preview (`<img>` of
  `…/figures/{name}/preview`) and, for an Orange chart, the plotted values with their ledger entries;
  "Chart from the ledger" (citable runs only; the width as one column, two columns or a number; a
  `results.ambiguous_values` refusal offers one button per split of `details.splits`; the line for the paper has
  `width=\linewidth`, without which a chart of 127 mm runs out of a column), "Record provenance…" for a figure made elsewhere (code over runs / entries,
  or the author's illustration); tables with their LaTeX source and CSV, "Table from the ledger"
  (optionally copied into a paper, showing the `\input` line); reproduction packages of a paper or of
  chosen runs (§12 of COMPUTE.md) with the download link, contents, what was left out and warnings. The
  paper page has the same export for its paper. `dataset.*` events refresh the registry; `run.*` events
  also refresh figures and tables (a voided run invalidates the figures that show it; a table shows the run's
  mark) and the datasets' `runs_data_differs`.
  Strings `web.results.*` (`content/locales/<locale>/web.results.json`); tests
  `web/app/src/__tests__/results.test.tsx` against `mocks/resultsMock.ts` + `mocks/resultsFixtures.ts`.
* Strings: `web.paper.*`, `web.papers.*` (en + zh-CN), the paper additions in
  `content/locales/<locale>/web.paper.json` (`web.paper.values.*`, `web.paper.external.*`,
  `web.paper.preview.*`, the new `web.paper.review.*` keys); the Experiments / run / chart strings in
  `web.runs.json` (`web.runs.*`, `web.run.*`, `web.chart.*`, `web.nav.runs`). Domain messages are the
  shared `papers.*`, `compute.*`, `data.*` keys (`web/I18N_KEYS_USED.md`).
* Tests: `web/app/src/__tests__/papers.test.tsx` (list, start from the list view and the point page, AI
  author refused, the writing job refused after the paper was created, outline confirm / edit / change
  request, the scaffold not confirmable, the outline box while the job drafts it, a stale save, sections,
  build with issues / log / PDF link, the log of a running build, checks with locations, accepting and
  dismissing a reference, AI use, rounds labelled as self-checks with their items and the acceptance
  (with `items`), acceptance of an outdated round as a separate step, the revision's outcome per section,
  an older round superseded, waiving, starting a self-check and the one-job rule, no self-check offered
  in `outline_confirmed`, a linked section file marked as a link, cancel / archive with
  reason and revision and their refusal while a job runs, the section choice of the writing dialog, the
  job page of a paper job, the checklist and marking, the timeline with Orange's reasons and SSE, Chinese
  texts) against the mock backend (`mocks/paperFixtures.ts`);
  `packages/orange-core/tests/papers/test_paper_views.py` and
  `packages/orange-server/tests/core/test_papers_views_api.py` (history, build issues, section sources and
  refusals, AI-use view, build log and a running build, outline edit, the scaffold, `confirmed` of a
  cancelled or archived paper, a proposal that finds an edit saved meanwhile), `test_paper_project.py`
  (the scaffold is not confirmed) and `test_writing_job.py` (an edit saved during the outliner call is
  kept and the outliner starts again from it).

**PDF preview decision (D4).** The built PDF is previewed with the **browser's own PDF viewer** in a
same-origin `<iframe>` (`GET …/papers/{pid}/pdf?inline=true`), not `pdfjs-dist`: Firefox's viewer *is*
PDF.js, and Chrome / Safari have their own, so no dependency is added. The inline response sets
`Content-Disposition: inline`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`,
`Content-Security-Policy: frame-ancestors 'self'` and `Cache-Control: no-store`, and deliberately **no**
`sandbox` directive and no `default-src` / `object-src` / `plugin-types` (Chrome refuses to render a PDF
in a sandboxed document or under `object-src 'none'`). This is safe: the bytes are Orange's own build of
the sanitized sources (the SHA-256-checked bytes of `pdf_bytes`), served as `application/pdf` with
`nosniff` — no HTML is served — and framable only by the same origin. The middleware only adds headers
that are not already present, so these win over its `X-Frame-Options: DENY`. The app's HTML CSP is
unchanged (its `frame-src` falls back to `default-src 'self'`, so a same-origin frame is already allowed;
`object-src 'none'` does not apply to iframes). **CodeMirror is not needed in M1**: sections are
read-only by design and the outline is a textarea.

Not built: editing `paper.toml` or section files in the browser (use an editor; the files are the
user's), a restore point taken before a writing job replaces section files (the dialog warns; the git
snapshots of §2 are taken after a job ends and on status changes, so a hand edit made since the last
snapshot is only in the file the job rewrites from), and clicking numbers **inside the PDF itself** —
that needs a PDF.js text layer, a dependency Orange does not add (decided 2026-12-12: the preview stays the
browser's own viewer); the click-through is from the LaTeX source and the values panel instead.

---

# Paper writing, part 5: citation support

Code: `orange_core.papers.cite_support_schemas`, `cite_support.py`, `cite_support_job.py`, prompt
`content/prompts/citation_reviewer/support.md`, demo handler `demo_support` (`review_demo.py`), REST
routes in `orange_server/routes/papers.py`, CLI `orange paper cite-support` (`orange_cli/commands/papers.py`),
web panel `web/app/src/components/PaperCiteSupport.tsx`, eval set `evals/datasets/cite-support.v0.jsonl`.

> **Limits (stated in reports, CLI, web and docs):** citation support verdicts are automated judgements
> by a language model over the works' **stored local texts only** (nothing is fetched over the network).
> Real-model quality has **not been measured on real papers** yet; verify every flagged citation
> yourself. "Not found" means no supporting passage appeared among the best-matching retrieved passages,
> not that the cited work fails to contain the claim.

## 1. Fixed design

* Uses Orange's own reference library (`references/library.json`, `references/parsed/`) and knowledge-base
  index (`KbLayer.REFERENCES`) — no PaperQA2, no new dependency, nothing fetched.
* Full text first (`entry.fulltext["parsed"]`, without filtering on `origin`); abstract (`entry.csl["abstract"]`)
  otherwise; neither → `cannot_check` (`no_text`) with zero model calls.
* Flow, extraction, redaction, retrieval scoping, caching and quote verification are deterministic code;
  the language model (`citation_reviewer`, prompt `citation_reviewer.support`) only judges one
  `(citing sentence, cited work)` pair at a time.

## 2. Pairs, privacy, retrieval, caching and settling (`cite_support.py`)

* **Pair extraction (`citing_pairs`):** runs on `PaperService._body_checked(paper, toml)` (missing
  sections stay allowed; a body file that is not UTF-8, over 2 MiB or a link raises 422
  `papers.source_unreadable` before a plan or job proceeds) using `cite.find_citations` and
  `texscan.code_view` (comments blanked, offsets preserved). Sentence boundaries handle abbreviations
  (`e.g.`, `i.e.`, `et al.`, `Fig.`, `Eq.`, `Sec.`, `Tab.`, `Ref.`, `No.`, `approx.`, `resp.`,
  initials, decimals), CJK terminators (`。！？`), hard borders (blank lines on raw text,
  `\section`-like commands, `\item`, `\begin`, `\end`, `\caption{`), citations immediately after a
  terminator (including glued `... works.[@a]` and `~`-separated `... works.~[@a]`; `et al.~[@a]`
  keeps the sentence open; a citation after a full stop followed by a lower-case Latin word such as
  `Memory falls. [@a] showed that speed rises.` belongs to the sentence it opens), multi-key citations (`[@a; @b]`), per-sentence deduplication, and
  `\ov{key}` expansion from the paper's ledger values. Sentences longer than `MAX_SENTENCE_CHARS = 2000`
  are cut per citekey to a whitespace-aligned window around that key's marker (never inside the
  marker), so stored, hashed and prompted text match. Keeps up to `MAX_PAIRS = 500` in file/position
  order; the rest are counted as `skipped`.
* **Personal data:** `reviewing.author_tokens(toml)` + `review.redact_personal` (reading `paper.toml`
  fails closed — an `OrangeError` propagates and aborts before any call). If redacting the citing
  sentence changes it, the pair settles as `cannot_check` (`personal_data`) with zero calls and stores
  the redacted sentence (never sent to the embedder, reranker or model). Context sentences, the work
  header line (`[@key]` kept, title and bracketed metadata redacted separately) and every retrieved
  passage are redacted before building the prompt — **not** before retrieval (a configured reranker
  receives the citing sentence and the candidate passages of the stored work as they are in the index).
  Passages are fenced with `prompts.fence`; any passage that reduces to only `[author block removed]`
  and white space is dropped (falling back to the abstract, then `cannot_check / no_passage`).
* **Source & key (`load_source`, `sent_sha`, `pair_key`):** reads only the first 8 MiB
  (`MAX_SOURCE_BYTES`) of the parsed file via `ReferenceService.read_fulltext` (refusing links at any
  component below `references/parsed/` or escaping its real path, while keeping a linked `references/`
  folder working), strips YAML front matter (`references.fulltext.parsed_body`), and cleans both the
  body and the CSL abstract with `pdftext.chars.sanitize_text` (removing zero-width, bidirectional and
  tag characters). Only the first 8 MiB of a stored text are hashed and searched. `sent_sha(source,
  tokens)` hashes the redacted `[body, abstract]` (falling back to `source.sha256` whenever redaction
  changes neither), so redacted verdicts are never shared with papers by other authors while unrelated
  authors share the cache key. `pair_key` hashes `[CITE_SUPPORT_VERSION, citekey, sentence, context,
  sent_sha, prompt_ref]`.
* **Cache (`cache_get` / `cache_put` / `usable`):** atomic link-safe JSON entries under
  `<cache_dir>/cite-support/<key>.json` storing only verdict fields (never passage text). `cache_get`
  treats any entry with invalid field types/values or missing verdict requirements (quoted verdicts
  need a basis and non-empty quote; `not_found` needs a basis; `cannot_check` needs a reason) as a
  miss. Reused unless `refresh=True` and written by another job (so a resumed refresh never repeats its
  own finished calls). Cache write failures (`OSError`, `PaperFileLink`) during `check_one` are logged
  so paid model answers are not lost.
* **Plan (`plan_support`):** read-only (no writes, no `paper.updated`, no model/embedding call), shared by
  the job, `GET …/cite-support` and `fresh_items`. Unknown citekeys settle as `unknown_citekey`, works
  without stored text as `no_text`. When `job_id` is given, cache entries written by that same job with
  a `model` count as calls of the job rather than `cached`. When the local cache has no entry (for
  example after moving a project to another computer) and `refresh=False`, `plan_support` reuses a
  checked verdict from `papers/<ID>/cite-support/report.json` with the same content key (excluding
  unchecked `cannot_check` items such as `model_error` or `no_passage`). Because fetched full texts
  (`references/parsed/`) are not exported, pairs that were checked against a full text have a different
  `source_sha` on the new computer and are checked again.
* **Retrieval (`check_one`):** builds a `QUERY_CHARS` query around the citekey's marker
  (`query_text(sentence, citekey=...)`) and searches `s.kb.search(query, k=6,
  filters=SearchFilters(layers=[REFERENCES], doc_ids=[f"references:{relpath}"]))` inside
  `request_metering` (embedder attribution, stage `cite_support`). Index hits are kept **only** when
  every scoped hit's whitespace-free text occurs in the whitespace-free hashed `source.body` (otherwise
  the index is stale or beyond the 8 MiB cap and all hits are dropped). On no usable KB hits, falls
  back in memory without re-opening the file: `kb.ingest.chunk_source(LoadedSource(MARKDOWN,
  source.body, ...))` + `BM25Index` over heading path + text. If no full-text passage survives packing
  and redaction, falls back to the abstract as a single passage; if still empty, settles as
  `cannot_check / no_passage` (not cached, so later runs search again; `cache_get` also ignores any
  legacy `no_passage` cache entry). Without an embedding model the planner runs the same in-memory
  search and settles such a pair itself, so the estimate counts no call for it; with one, only the job
  can search by vector, so the estimate counts a call that may turn out not to be needed. A quote
  check treats a hyphenated compound (`non-significant`) and a contraction (`can't`) as one word. A passage of
  another work can never enter the prompt.
* **Settling (`settle`):** `supported`, `partly_supported` and `contradicted` require a verbatim quote of
  at least 12 non-space characters (6 when mostly CJK) found in a sent passage and in the current
  source text without `QuoteIndex.find`'s hyphen-free fallback. On single-spaced normalised text, a
  quote starting or ending with a letter of a non-CJK script must sit on a word boundary (CJK text has
  no word-boundary rule), a quote starting with `-` + digit must not slice a numeric range such as
  `10-25` or `10 - 25`, a quote starting with a digit must not cut off a preceding sign (`-` not
  preceded by a letter or digit) or preceding digits (including after `.` or `,`), and one ending in a
  digit must not cut off the rest of a number. Quotes are truncated to 300 characters only *after*
  checking. Missing quotes are lowered to `cannot_check` (`quote_not_found`, `proposed_verdict` kept,
  quote cleared). `not_found` drops any quote and sets `weak_reason = "abstract_only"` on abstract basis
  or `"cross_language"` on full-text basis when sentence and source differ in CJK share across 0.3
  without a vector match among the passages actually sent within the 14,000-character limit.
* **Reports & freshness:** `papers/<ID>/cite-support/report.json` (validated against
  `schemas/papers/cite-support-report.schema.json`, no passages stored beyond quotes) and `report.md`
  (localized labels, `review.md_text` neutralisation, ordered contradicted → full-text not_found →
  partly_supported → weak not_found → cannot_check → supported). `write_report_files` checks both
  target files before writing either, writing Markdown first and JSON last. `fresh_items` matches each
  current pair at most once by `(citekey, key)`, updating `file`, `line` and `section`.

## 3. Durable job, event and review integration (`cite_support_job.py`)

* `JobKind.CITE_SUPPORT` (`cite_support_pipeline`), stage `cite_support` (not in `STAGE_ALIASES`).
  Refused before a job exists for unknown papers (404), cancelled/archived papers (409
  `papers.invalid_transition`), linked `cite-support/`, `report.json`, `report.md`, `reports/`,
  `ai-use.jsonl` or `<cache_dir>/cite-support` (422 `papers.file_link`), unreadable body files (422
  `papers.source_unreadable`), and a second active `cite_support` job of the same paper (409
  `papers.cite_support_running`). Independent of `write` and `review` jobs (may run concurrently with
  them).
* When `calls > 0`, checks `require_priced_role("citation_reviewer")` and the family rule for
  `("citation_reviewer",)` only; when `calls == 0` (no citations or all cached/`cannot_check`), completes
  without a configured model.
* Runs distinct open keys in batches of 4 via `_gather`, checking `run.control` before each batch and
  again after the last batch before `cite:record` (so pause/cancel during the final batch leaves any
  previous report untouched), and reporting `pairs_done` / `pairs_total` after each batch. Fails the
  job if ≥ 4 calls fail and none succeed, or after the last batch if at least one call failed, none
  succeeded and no pair came from cache. `report.calls` counts distinct keys checked by a model call
  across all attempts of the job (own-job cache hits on resume or step re-execution count once as calls
  and not as `cached`). On pause, cancel, budget exhaustion or failure, any previous `report.json` stays
  untouched and no `paper.cite_support_checked` event is written; cancel writes a short job report
  (`report_stopped_cite_support_job`).
* On completion: writes `report.md` then `report.json`, commits `paper.cite_support_checked` (updating
  `Paper.last_cite_support` and `Paper.history`), writes the job report (`REPORT_GENERATED`, kind
  `cite_support`), and records acceptance receipt (`cite_support_recorded`, `within_budget`).
* **Review integration (`reviewing.py`, `review.py`):** `_r_inputs` attaches `cite_support` only when a
  readable report has fresh items (without fresh results, review inputs, prompts and findings are
  byte-identical). `review.check_items` appends `cite_support_contradicted` /
  `cite_support_contradicted_abstract` (`major`, one per pair) and `cite_support_not_found` (`minor`, one
  per cited work, full-text non-weak only, neutral wording) after existing findings so existing `K` ids
  stay unchanged. Weak, lowered, `cannot_check`, `supported` and `partly_supported` items never become
  findings. `_citations_block` appends one fenced summary line per verdict under each work carrying
  `file:line` and the citing sentence (cut to ~200 characters) with a top caveat.

## 4. API, CLI, web and eval

| Surface | Path / command | Behaviour |
|---|---|---|
| REST GET | `GET /workspaces/{ws}/papers/{pid}/cite-support?refresh=` | `{report \| null, markdown \| null, fresh \| null, estimate \| null, source_error?}` — read-only, no writes or model/embedding calls; uses the cached `job_services` prompt registry so GET, jobs and review agree; if a section file is unreadable (`papers.source_unreadable`), still returns any intact report with `fresh: null`, `estimate: null` and `source_error` |
| REST POST | `POST /workspaces/{ws}/papers/{pid}/cite-support` `{budget?, models?, refresh?}` | 202 job (`cite_support`) |
| CLI | `orange paper cite-support PAPER [--estimate] [--show] [--refresh] [--budget X] [--model role=ref] [--follow] [--yes]` | prints call estimate (noting retry-once and embedding model), confirms with planned call count unless `--yes` or `calls == 0` (refuses non-interactive / `--json` without `--yes`), starts or shows report (`--show` still shows the last report with a note when a section file is unreadable, and omits empty quote/explanation lines); `orange paper progress` / `report` pick the newest active writing, review or cite-support job first |
| Web | `PaperCiteSupport.tsx` on `PaperDetailPage.tsx`, `ExplorePage.tsx` | estimate (start disabled until estimate for current re-check choice is loaded), start button, running job banner with link, report's own order preserved verbatim, full-text `not_found` note, weak `not_found` without error colour, stale ("changed since") mark (omitted with a plain note when a section file is unreadable), collapsed supported items, model text rendered as plain text only |
| Eval | `evals/datasets/cite-support.v0.jsonl`, `runners/cite_support.py` | 24 constructed baseline-only items (`constructed: true`, no gate, skipped by `all --runtime real`) |
