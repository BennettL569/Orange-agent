# Writing package (`orange paper pack`)

Plan references: M1a node 2 ("the writing stage first only exports a writing package"), §5.1
(workspace layout; no third-party PDFs or full texts in exports), §5.3 / §5.3.1 (the card), §5.10
(evidence ledger), §5.11 (writing), §5.19 (schema versions).

## 0. Scope

Paper projects with values, checks and a safe build exist (`docs/dev/WRITING.md`), and so does the
writing job that drafts a paper (part 2 of that file). The writing stage also exports a **writing
package**: a self-contained, versioned bundle of one or more research points with everything a
writer needs and nothing a writer may not use. A person uses it; the writing job builds the same
package in memory (`build_writing_pack`: the cards and the venue requirements become its materials) and consumes the same
bundle, so its layout and `manifest.json` are a stable contract (§3).

```
orange_core.papers           build_writing_pack / write_pack / export_writing_pack, PackManifest (pure, framework-free)
  .pack                      building (reads state, library, ledger, profiles), destinations, atomic writes
  .render                    README.md, outline.md, card.md, venue/requirements.md (pure functions, i18n)
  .manifest                  PackManifest (pydantic), PACK_FORMAT / PACK_VERSION
  .errors                    papers.* error codes
orange_server.routes.papers  POST …/papers:pack, GET …/papers/packs/{name}
orange_cli.commands.papers   orange paper pack
web                          point detail → Writing package; board → List view → tick points → export
schemas/papers/              writing-pack-manifest.schema.json (generated, scripts/export_schemas.py)
```

## 1. Layout

```
writing-pack-P0007-P0012-20261129-081500/
  manifest.json                   format, version, Orange version, created_at, points + revisions, venue
                                  (+ outdated fields), references / runs included and excluded (with
                                  reasons), references whose retraction status is unknown or that carry
                                  an expression of concern, skill, warnings, SHA-256 and size of every
                                  other file
  README.md                       what is inside, how to use it, honesty notes (agent language)
  outline.md                      section skeleton of the paper-drafting skill for the paper type
  points/<id>/card.md             the research-point card (agent language)
  points/<id>/card.json           the same card as data (+ verified flag, open questions, assumptions,
                                  linked runs, citable references and their retraction / concern flags,
                                  uncitable works; user-given papers only as work keys)
  references/references.json      CSL-JSON: the citable entries of references/library.json (verified,
                                  not known to be retracted)
  references/references.bib       BibTeX of the same entries
  references/excluded.json        [{citekey?, key?, title, reason, points}]: retracted / unverified
                                  library entries and works the points name that are not in the library
  evidence/runs.json              {included: [run summary], excluded: [{id, point_id, reason: "void"}]}
  evidence/<run>/run.json         the run's run.json, byte for byte (regular files inside the workspace
                                  that parse as a RunRecord only; never through a link)
  evidence/<run>/ledger.jsonl     the run's entries of results/ledger.jsonl (sorted keys, one per line)
  venue/requirements.md           target summary: scope, format / length, review criteria, evidence bar,
                                  AI-use policy, profile warnings (only when a target is known)
  venue/profile.json              the profile fields a writer needs (no weights, exemplars or provenance)
```

The default destination is `papers/packs/<name>` (or `<name>.zip`) in the workspace. `papers/packs/`
is in the default `.gitignore` of new workspaces, and an export into it adds the line to older ones:
packages are derived data and can be exported again at any time. `--zip` writes one archive with a
single top folder named after the file.

## 2. Content rules

* **Points.** 1 to 20 ids (`7`, `p7`, `P0007` are the same point; duplicates are dropped, order is
  kept). An unknown id refuses the whole package (`point.not_found`, 404). A point whose status is not
  verified, selected, in progress or completed is packed with the warning `point_not_verified`; the
  README marks it with ⚠ and tells the writer to present its claims as open hypotheses. The same goes for a
  point verified by reasoning whose card was changed since (`check_outdated`), selected or not, with the warning
  `point_changed_unchecked`. `stale` and
  `needs_input` flags add `point_stale` / `point_needs_input`; the reasons stand in `card.md`.
* **Reasoning checks.** When present, `card.json` includes `reasoning_check` with the rule, outcome,
  defects (including second opinions and `done` flags) and counterexamples. A revision can keep its
  previous check in `revisions[].check`. The verification section of `card.md` shows the result,
  the limits of reasoning, the grouped defects, arguments and counterexamples. Its critique repeats
  confirmed and unsettled fatal claims and each open fix. The README shows the open count in the
  status of a point verified by reasoning and omits the reviewer vote count for checked points.
  Earlier cards without a check keep their original review lines and vote counts. The paper's
  AI-use disclosure includes checker models recorded in the current check and in revisions.
* **References.** `references.json` / `.bib` hold every library entry that is `citable` (verified and
  not known to be retracted, `LibraryEntry.citable`, the citation gate of the literature layer), each
  CSL item with its `custom.orange` record (verification method, matched key, issues, time). Retracted
  and unverified entries go to `excluded.json`, never into the bibliography. The gate lets two kinds of
  doubtful entries through, so the package flags them instead of claiming more than was checked:
  entries whose retraction status nobody could tell (`retracted` unknown: no DOI, e.g. preprints and
  dblp-only records; a DOI no service knows; or a `retraction_unchecked` issue) are listed in
  `manifest.references.retraction_unknown` (warning `reference_retraction_unknown`), entries with an
  `expression_of_concern` issue in `manifest.references.concerns` (warning `reference_concern`); the
  cards and `card.json` mark the ones a point names, and the README describes the bibliography as
  "not known to be retracted". Works the points name (closest work,
  refutation, `doi:` / `arxiv:` keys in score evidence, papers the user gave) that are not in the
  library are listed there too (`not_in_library`), so the writer sees what still has to be searched
  and verified (the shared list is `orange_core.references.points.point_work_keys`; `orange ref
  from-point` brings the verified ones into the library, `docs/dev/REFERENCES.md` §2.2). Abstracts are
  metadata and stay in the CSL items; PDFs and parsed full texts (`orange ref fetch`) are never read or
  packed, and the full-text record (`custom.orange.fulltext`: local paths, hashes) is stripped from the
  packed CSL items.
* **Evidence.** The runs linked to the points (`ExperimentService.list_runs(point_id=…)`): their
  `run.json` and ledger entries. Void runs are left out and listed in `evidence/runs.json` and the
  manifest; their ids appear in no path. Experiment evidence that is no longer valid (a used run is void, or the
  hypothesis or method changed) is reduced to `{valid: false, void_runs, card_changed, recorded_at}` in `card.json`. Artifacts, logs and `run.source.json` are not copied. A run
  with partial provenance adds `run_provenance_partial`. `run.json` is copied only when the run folder
  resolves inside the workspace and `run.json` is a regular file opened without following a link
  (`O_NOFOLLOW`), at most 4 MiB, that parses as a `RunRecord` (plan §5.17 item 6: in a shared project a
  collaborator could commit `run.json` as a link to `~/.ssh/…`). Otherwise the file is left out, the
  run's ledger entries stay, `evidence/runs.json` has `run_json: false` and `run_json_problem`
  (`outside_workspace`, `missing`, `link`, `not_a_file`, `too_large`, `invalid`, `unreadable`) and the
  warning `run_json_unreadable` is added.
* **Venue.** `--venue <id>` (any profile id, else `venues.not_found`), otherwise the primary target
  the points share, otherwise the project's primary target, otherwise none (`no_venue`). Profile
  fields past their expiry date on the export day (`expires_at`, or `retrieved_at` plus the default
  lifetime) are listed in `manifest.venue.outdated` and add `venue_data_outdated`.
* **User inputs.** `card.json` keeps the papers the user gave with a point only as canonical work keys
  (`doi:…`, `arxiv:…`, `openalex:…`, `dblp:…`). Anything else — typically a local PDF path, which names
  the user's account and folders — is left out and counted in `user_inputs.papers_omitted`.
* **Paper type.** `empirical` when a point is experiment-verified, plans an experiment or has a linked
  run; `theoretical` otherwise. It selects the experiments section or the analysis-and-argument
  section of `outline.md`.
* **Outline.** The 11-step structure of `content/skills/paper-drafting` (title, abstract,
  introduction with a claim-to-evidence table, related work with the citable keys, method,
  experiments or analysis, conclusion with limitations, AI-use disclosure, checklist). The points'
  own text is placed where it belongs. What the reasoning check left open stands first, under "To fix
  before writing": id, whether it is fatal, unsettled or disputed, and the repair. These are objections,
  never limitations of the paper. Completed items remain on the card. Other missing material is a visible TODO. The manifest records the
  skill's version and tree hash (`content/skills/SHA256SUMS.json`).
* **Language.** README, outline, cards and venue requirements use the project's `agent_language`
  (catalog `papers`, plus the `points` labels). Text written by the user or an agent is copied as is.

Never included (plan §5.1): third-party PDFs, extracted full texts, run artifacts, logs, the event
log, keys or settings.

## 3. Stability and determinism

* `manifest.json` has `format: "orange-writing-pack"` and `version: 1`
  (`orange_core.papers.PACK_VERSION`). Adding an optional manifest field keeps the version; renaming
  or removing a field or a file, or changing what one means, raises it. The JSON Schema in
  `schemas/papers/` is generated from `PackManifest`; `scripts/export_schemas.py --check` (run by the
  test suite) fails when it is stale.
* `created_at` is the only time stamp. Every other file is a function of the workspace state (points
  and their revisions, questions, library, runs, ledger, profile, skill, language) **and of the export
  date**, which decides which venue profile fields are past their expiry date. Building twice from the
  same state on days on the same side of every expiry date gives byte-identical files and equal
  manifests except `created_at`; once a field expires, `README.md`, `venue/requirements.md` and the
  manifest (`venue.outdated`, `warnings`, `files`) differ and nothing else does. A consumer that sees
  different hashes for the same point revisions checks `venue.outdated` first. The folder name and the
  zip's top folder carry the export time (`writing-pack-<ids>-<UTC time>`); the files inside do not. JSON is
  written with sorted keys; zip members carry a fixed time (1980-01-01) and mode 0644, so two zips of
  the same content are identical.
* `files` in the manifest lists every other file with its SHA-256 and size, sorted by path.
* Consumers must check `format` and `version` and refuse versions they do not know.

## 4. Writing and safety

* Building is pure (no writes). Writing never overwrites: a folder is assembled under a hidden
  temporary name next to the destination and renamed; a zip is written to a temporary file,
  `fsync`ed and renamed. An existing destination (also a dangling link) → 409
  `papers.destination_exists`. A failed write leaves nothing behind (`papers.write_failed`, 507,
  `details.reason` `no_space` or `write_failed`).
* `out` must be absolute (`~` expanded); an existing folder receives `<name>[.zip]` inside it.
  Refused (`papers.destination_invalid`, `details.reason`): `not_absolute`, `parent_missing`,
  `internal` (inside the workspace's `.orange`, `.orange-cache` or `.git`, compared by real path).
  The destination is chosen by the authenticated local user and the server writes as that user, like
  `orange export`; nothing is sent over the network.
* Download (`GET …/papers/packs/{name}`) serves only a `writing-pack-….zip` that is a regular file
  directly in `papers/packs/` (name pattern, no links, real-path containment); anything else → 404
  `papers.pack_not_found`.
* `papers/` or `papers/packs/` may be a link to a folder elsewhere (another disk). The default export
  then writes through the link; the response keeps `in_workspace: true`, `relative_path` is the
  workspace path `papers/packs/<name>` (not the resolved one), and the download works, because that
  folder is the workspace's own packs folder.

## 5. API

| Method & path | Purpose |
|---|---|
| POST `/workspaces/{ws}/papers:pack` | `{points: [id], venue?, out?, zip?}` → 201 `{name, path, relative_path?, zip, files, bytes, in_workspace, download?, manifest, warnings}`; `download` is the API path of a zip in `papers/packs/` |
| GET `/workspaces/{ws}/papers/packs/{name}` | the zip as a download |

Warnings are codes (`papers.warning.<code>` with `point_id`, `detail`); clients localize them. The
web exports a zip into `papers/packs/` and links the download; several points are exported from the
board's List view (tick boxes, at most 20).

## 6. Tests

`packages/orange-core/tests/papers/test_writing_pack.py` (contents and manifest, reference and run
exclusion, no PDFs, determinism of files and zips, the export date and venue expiry, unknown points
and limits, venue choice, paper type, Chinese agent language, destinations, error messages, linked or
invalid `run.json` and linked run folders, retraction-unknown and concern flags, no local paths from
user inputs, every warning localized),
`packages/orange-server/tests/core/test_papers_budget_report_api.py`,
`packages/orange-cli/tests/cli/test_cli_papers_budget_report.py`,
`web/app/src/__tests__/writingPack.test.tsx`.
