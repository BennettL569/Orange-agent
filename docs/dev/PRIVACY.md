# Privacy, egress and permissions

Plan references: §5.18 (privacy: zero telemetry, data-flow panel, CI egress assertion, crash reports
off by default, local-only and ZDR-only modes), §5.17 (security baseline, `ARCHITECTURE.md` §9),
§5.6 (non-blocking assumptions with a basis), D1′ (permission modes, approval reviewer; ported ideas in
`docs/porting/README.md`).

Defaults that must not be weakened: `[literature] external_search = "keywords_only"`, zero telemetry
(`[telemetry]` has no usage statistics at all; crash reports are off and local), the server on
127.0.0.1, and every permission decision failing closed.

## 1. Data-flow registry (`orange_core/privacy/dataflow.py`)

`data_flow(app, project)` lists every feature that can contact something outside this computer, built
from the same settings the features read (routing, providers, `[literature]`, venue sources, component
download sources, compute servers), so the report cannot drift from the code:

| Group | Entries |
|---|---|
| `models` / `knowledge` | one per role: the primary model, fallbacks or the judge panel, each with hosts, `locality` (`this_machine` / `own_server` / `remote`), the preset's `data_policy`, `zero_data_retention` / `zdr`, and `refused_by` when a project privacy mode refuses it. Chat and job roles send `project_text` (prompts built from the project, including the text of PDFs and notes added to points — at most 8,000 characters per PDF in card drafts — of imported notes up to 60,000 characters, and retrieved passages of stored cited works sent to the `citation_reviewer` model during citation support checks after author personal data is redacted and blocks are fenced; nothing is fetched over the network). The `explorer` also sends `judgement_notes` unless `[explore] use_my_reasons` is off: the reasons the user typed when rating or archiving research points and the works named there, at most 15 lines, to every explorer of every round of a run whose start showed them (`docs/dev/EXPLORE-PIPELINE.md` §2; `GET …/judgement` is the exact text). No other role gets these lines and no literature service does, but the keywords of an idea proposed after reading them are searched. The chat has a path of its own to an archive reason: its point tool returns the last 5 history entries of a point with their reasons (cut at 120 characters) as part of `project_text`. "Do not pass on" and the switch do not change that; a rating, its reason and the named work are not in it. The `embedder` also sends `point_text`: a research point's title, problem, hypothesis, method and claimed increment (up to 4,000 characters) with a venue's recent abstracts, for the scope comparison of every venue assessment (verification, `assess` jobs), and citing sentences (none containing author personal data) when searching the `references` knowledge layer during citation support checks; its `when` is `knowledge_and_venues`. A configured `reranker` receives the citing sentence and the candidate passages of the stored cited work as they are in the index (not redacted for the paper's authors) |
| `literature` | one per search source (`[literature] sources`: OpenAlex, Crossref, arXiv, dblp, OpenReview, Europe PMC, Semantic Scholar after an opt-in), semantic search, the literature watch, citation neighbours (OpenAlex, OpenCitations as fallback), reference checks (every enabled source plus the DOI registries doi.org and DataCite — also used when the user explicitly runs `orange ref verify` / web "Verify" on imported entries), retraction checks, open-access copies (Unpaywall, only with a contact e-mail; asked by the agents' `get_work` tool while jobs run or the chat agent works, and by `orange ref fetch`) and full-text downloads of reference-library entries (on request: arXiv, OpenReview and the open-access hosts a literature service names for a work, which cannot be listed in advance) — with what is sent (`keywords`, `search_text`, `identifiers`, …) under the current `external_search` mode and whether the contact e-mail goes in the User-Agent (only to the polite pools that use it: Crossref, OpenAlex, Unpaywall). Importing exported reference lists (`orange ref import`, `POST …/references:import-preview`, `POST …/references:import`) is strictly local and contacts nothing: bibliographic metadata, abstracts and keywords are stored in `references/library.json` as untrusted text (invisible characters stripped), while personal notes, local attachment links and non-http(s) / credentialed URLs are dropped and never stored or opened |
| `venues` | venue facts, drafting a profile of your own from OpenAlex (only when you ask: the typed name or ISSN, then the public source id), and the scope comparison of a venue assessment (OpenAlex, venue ids / ISSNs only; `off` with reason `no_embedder` when no embedding model can be used, since then nothing is requested — the point's text goes to the embedder, its own entry); the CCF / DOAJ list downloads (on request only) |
| `components`, `connections`, `compute` | installs, connection tests and SSH checks: only when the user starts them |
| `updates` | the release-list check (`orange self check`, the web "Check now"; about once a day only with `[updates] auto_check = true`; a local feed file contacts nothing: status `local`) and the download of an update (`orange self update`): the release files (the default feed: github.com and its file storage, `GITHUB_ASSET_HOSTS`; a custom feed: its host; a local feed: not listed) plus what the release's `install.sh` downloads — the package index (pypi.org and files.pythonhosted.org, or the mirror remembered in `install.toml`), uv and, when needed, a Python build (GitHub or the remembered mirrors) |
| `telemetry` | usage statistics: never; crash reports: kept locally (§4) |

The **experiment plan** of a research point (`orange_core.plans`) adds no destination and no model call. Its text (hypothesis
as planned, steps, notes, success, stop, budget) is put into no prompt, and no chat tool reads it. What a model can learn
is which rigor answers of recorded evidence came from a plan: the chat's point tool returns that as part of `project_text`.
The plan lies in `.orange/events`, in `experiments/<E>/contract*.yaml`, in the project's git history and in an
`orange export`. Deleting the point removes its files, not its events or earlier versions in the git history. Two exports
are made for others. A reproduction package holds every version unless the user leaves the plan out (`--no-plan`, the
check box). A writing package holds what recorded evidence says about the plan (`points/<P>/card.json`,
`docs/dev/EVIDENCE.md`): version, checksum and date, the names of planned metrics, baselines and datasets, and the user's
words on a run that was set aside; not the plan's own text.

A claimed fatal defect goes with the card and the supplied works to another model family on the
configured judge panel for a second opinion, adding no new recipient.

With the review panel on (`[review] panel`, `--panel`; off by default) a self-check round sends the
paper's visible text (of a copy built without the authors, §3; hidden text stripped) and the values, runs and
claims the methods reviewer would get to **every** model of the `review_panel` panel, and the reviewers'
items with the lines around them to the `area_chair` model. Each is its own provider in the data-flow
report.

Each entry has `status` `active` / `off` / `refused` / `local` and a stable `reason` key; labels come from the
`privacy` locale catalog. Surfaces: `GET /api/privacy/dataflow?workspace=`, `orange privacy dataflow`,
web Settings → Privacy. An enabled crash-report entry has status `local`, reason `kept_locally`
and no endpoint. The provider table localizes whether the vendor states a retention period and links
to the policy source for details.

`egress_allowlist(app, project)` derives the hosts Orange may contact from the same registry: the
enabled providers' hosts (not loopback), the enabled literature sources and identifier helpers unless
`external_search = "off"` (`doi.org`, DataCite, OpenCitations; Unpaywall with a contact e-mail), the
release feed's host with `[updates] auto_check = true`, and with `include_on_request` the hosts only an
explicit action contacts (entries a setting switched off are left out).

## 2. Egress assertion (CI)

`orange_core/testing_egress.py` — `EgressGuard` patches Python's socket layer (`connect`,
`connect_ex`, `sendto`, `create_connection`, `getaddrinfo` and friends). Loopback and unix sockets
pass; every other destination is recorded with the calling modules and refused with `EgressBlocked`
(an `OSError`), so nothing leaves the machine while it is installed. The root `conftest.py` registers
an `egress_guard` fixture for single tests.

`packages/orange-server/tests/privacy/test_egress.py` is the CI gate (`docs/dev/CI.md` §1): it runs
`egress_flow.py` in a fresh interpreter with a temporary `ORANGE_HOME`, the demo runtime and no proxy
variables; the guard is installed before any import, the real server app starts with jobs (DBOS), and
the flow covers an exploration, a verification, knowledge-base indexing and search, the doctor, the
data-flow report and the chat. It fails when anything tried a host outside the allow-list, and checks
that the flow really ran. Limits: Python sockets only. Native code (LanceDB's Rust core) is covered by
`packages/orange-core/tests/kb/test_telemetry.py`; optional components run in an OS sandbox without
network (`docs/dev/COMPONENTS.md`).

## 3. Project privacy modes and zero data retention

`[privacy]` in `orange.toml`:

* `local_models_only = true` — only providers on this computer or on a server the user marked as their
  own (`PUT /providers/{id}/self_hosted`) are routed;
* `zdr_only = true` — only local providers and providers the user marked `zero_data_retention`
  (`PUT /providers/{id}/zero_data_retention`, `orange provider zdr <id> [--off]`). This is the user's
  statement about their account; Orange cannot verify it and says so wherever it is shown.

Routing applies both modes to primaries, fallbacks and panels (`orange_core.models.routing.privacy_violation`):
a refused fallback is skipped with a warning, a role with no allowed model fails with
`models.privacy_mode` / `models.zdr_only` — never silently another model. The
data-flow report lists refused models instead of hiding them. The web settings preview, before
saving, which roles a mode would leave without a model (computed from the data-flow report) and ask
for confirmation.

**Word export** (`orange paper export-word`, `docs/dev/WRITING.md` §11) runs the user's own pandoc and a
figure converter on this computer, with `--sandbox` for pandoc, and sends nothing anywhere: it is not a
data flow. The DOCX carries the paper's title, authors and abstract, but no local paths of styles or
templates.

**Official paper templates** (`docs/dev/WRITING.md` §5a) are added from files the user saved: Orange downloads none, and the
address of a template in a venue profile is only a link. No template is sent to a model, but words of one can reach it in two
indirect ways: the message of an error that a class raises while TeX reads a section goes to the compile fixer (at most 300
characters, marked as data), and the self-check reads the text of the PDF, with what the template prints.

**Who wrote a paper.** Neither the writing job nor the self-check sends the list of authors. When the PDF prints the authors, a self-check builds a copy on this computer without names, affiliations, addresses, ORCID and
acknowledgements (also without those the user wrote into a template by hand) and sends the text of that copy (`docs/dev/WRITING.md`, the review stage); the copy is deleted at once, and without it no model is asked. Lines of the paper's own text that
name an author as `paper.toml` does are replaced by `[author block removed]`, in everything the self-check sends. What an author writes about themselves in other words ("our earlier work", "A. Lovelace", the affiliation in other words) is sent as it stands.
The writing job sends a section that already has text, and the compile fixer a section with an error, as the user wrote it, with a name in it if there is one: a placeholder would
destroy the text, because the model returns the section. The user guides (15.3) say so.

## 4. Crash reports (`orange_core/privacy/crash.py`)

Off by default (`[telemetry] crash_reports`). When on, an unhandled server error, an internal job
failure or an unexpected CLI error writes one JSON file to `~/.orange/crash-reports/` (0700 / 0600, at
most `MAX_REPORTS`, oldest removed). A report holds types and code locations only: versions, the
exception's class and Orange error code, the class names of chained causes, where (route *template*,
job kind or command name) and frames `{module, function, line}`. Never messages, arguments, locals,
request bodies, environment, user or host names or paths. Orange has no endpoint to send them to: the
user may attach one to a bug report themselves (`orange privacy crash-reports list|show|clear`,
`GET/DELETE /api/crash-reports`, web Settings → Privacy).

**Desktop notifications (`[notifications] os`, off by default).** When on, the server shows a local
desktop notification when a question is created and at the 12-hour reminders
(`orange_server/jobs/question_notify.py`, `.reminders.py`, `.notify.py`). It stays on this computer
(macOS `osascript`, Linux `notify-send`; nothing on other systems) and shows only the question id and
the first line of the question, truncated — never answers, paths, prompts or other workspace content.
The text is passed as `argv`, never interpolated into a script. Nothing is sent anywhere.

**Scores already shown** (`~/.orange/scores-seen/<project id>.json`, `orange_core/explore/scores_seen.py`). For the
blind rating Orange keeps which research points its web page has shown with their score on this computer: point ids and
the date of the first time, nothing else. The file is not part of the project, its history or an `orange export`; an
`orange self backup` holds it. Nothing sends it anywhere. Deleting it is safe: Orange then asks.

## 5. Permissions of the chat agent

`[permissions]` (app config) and its project override (`orange_capabilities/permissions.py`, a
reference rebuild of AgentScope's permission modes, Codex CLI's approval policies and OpenCode's
allow / ask / deny rules):

* every tool has an action class — `read`, `edit` (changes the project's own records) or `run` (starts
  work that spends money) — and a resource (a point id, `new`, `explore`, `*`);
* modes: `default` (edit allowed unless the tool requires approval, run asks), `accept_edits` (edit
  allowed, run asks), `read_only` (every side-effect tool denied; AgentScope's EXPLORE, renamed because
  "explore" is Orange's job kind), `bypass` (nothing asked; budget limits and deny rules still hold);
* rules `{tool, resource, action}` — tool is a name, `group:<group>` or `*`, resource an `fnmatch`
  pattern. Explicit rules take precedence over mode defaults, with deny before ask before allow.
  Tool offering, the decision table and the call itself use each fixed resource, including `new`
  for `add_point` and `explore` for `start_exploration`. Argument-dependent resources are resolved per call;
* **fail closed**: role limits come first and are never widened (a background role never gets a tool
  that changes anything); an unknown tool is denied; a rule naming an unknown tool or group makes the
  whole policy invalid and every side-effect tool is denied until it is fixed (`problems` in
  `GET /api/permissions`); the server refuses such a rule on PATCH (`permissions.unknown_tool`).

The app sets the permission ceiling for shared or cloned workspaces. By default the stricter mode
wins, in order `read_only`, `default`, `accept_edits`, `bypass`. Project deny and ask rules apply.
Project allow rules are ignored. A project may choose a human reviewer. It may choose automatic
review only if the app already uses it. With the app-only `permissions.project_may_relax = true`,
projects may override mode and reviewer and contribute allow rules. App rules still apply.
`GET /api/permissions` reports the flag and each ignored project setting. The CLI and web display
those settings alongside the effective decisions.

Enforcement: `toolset_for_role(..., policy=)` leaves out denied tools and wraps every call with a per-call
decision (`ToolSpec.approval`); `ask` raises pydantic-ai's `ApprovalRequired` unless the call was
approved (`orange_runtime/tools.py`), so the chat shows an approval card. Background jobs never ask:
they keep their fixed tool sets and the inbox (`ask_user` → question, `DBOS.recv`).

**Approval reviewer.** With `approvals_reviewer = "auto_review"` each approval request goes first to a
model of the `approval_reviewer` role (prompt `approval_reviewer.review`) through the metered runtime;
the server redacts, fences and bounds the tool arguments, resource, description and user request
before rendering the prompt. Quotes in attributes are neutralized. Every verdict is appended as
`approval.reviewed`, an audit event consumed by the web SSE client. It fails closed: role not routed, refused by a privacy
mode, budget exhausted, timeout or invalid output → the request comes to the user. A call never runs
without an approval.

Surfaces: `orange permissions show|mode|reviewer|rule add|rule remove`, `GET /api/permissions`, web
Settings → Agent permissions.

## 6. Assumptions with a basis (plan §5.6)

Only `explorer.complete_card`, when filling a research point added by the user — while its card is
drafted (the `draft` job; refused assumptions are asked with stage `draft.complete_card`) or when a
point confirmed without hypothesis or method is verified — can propose sourced assumptions. They cover wording, ordering and cheap-to-revert default parameters. Other agents ask
questions. Under `balanced`, the code rule lets qualifying questions remain non-blocking. Further
assumption producers may be added later. Each proposed basis is checked in code, failing closed (`orange_core/explore/pipelines.py`, `_basis_checked`):
`paper` must be one of the papers the call was given (what the user listed, the keys of the works
their references resolved to, the point's closest works: `paper_bases`), `config` an existing `orange.toml` key,
`user_note` a source of the project briefing, `prior_answer` an answered question of the inbox. A
blocked category, `ask_policy = "strict"` or a failed basis turns it into a question (blocking or not by
the code rule). Recorded assumptions are listed on the point (`GET …/points/{pid}` → `assumptions`,
`orange point show`, the web point page) and in the inbox counts.
