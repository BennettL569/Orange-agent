# Changelog

All notable changes to Orange are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow semantic versioning
(0.x: anything may still change). Plan references (§, M1a …) point to `docs/Orange-规划-v0.3.md`.

## [Unreleased]

### Added

- **What the last build of a paper looks like.** After a build, on the paper's page (box **Format**) and in
  `orange paper build` / `orange paper show`, Orange now says how many pages the main text has and where it
  ends, and names what sticks out of the page, figures that are too small to read or too coarse to print,
  and fonts that are not embedded, each with its place in the section file: `Table 2 “Runtime of all variants”
  sticks out 14.1 mm past its column or the page`. It works without a target venue.
  Build a paper once more to see it. Wide things that you centre or move with `\centerline`, `\makebox` or negative
  space are not found: TeX does not report them.
- **Page limit, venue and template of a paper.** **Change…** in the box Format, or `orange paper format W1`, sets
  the venue, the template and a page limit of your own without editing `paper.toml`; your comments there stay. Orange compares
  your pages with the limit once the paper uses the venue's official template. With the two general templates it says "Not compared" and why. The profiles of ICLR and NeurIPS now say
  what their limit counts, and your own profiles can too.
- **Official templates.** Save the `.zip` that a journal or conference offers and add it: **Papers → Paper templates…** or `orange
  template add FILE.zip`. Orange makes a template of the publisher's sample paper, builds a small trial paper and says what
  works, what is missing and what to look at, also which made-up words of the sample or the class (ACM's "Conference'17") would be printed in every paper; compare the sample PDF with the publisher's. When there are several sample papers, you choose by their class options and reference styles. New papers for the venue then take
  it by themselves. Orange downloads no template, and the publisher's files stay on your computer, in no export. Add only files that you saved from
  the venue's own site. Tried with the
  classes of TeX Live (IEEE, Elsevier, ACM, LNCS, MNRAS) and the style files of ICLR, ICML, ACL, AAAI and CVPR, not
  with NeurIPS; biblatex, LuaLaTeX, REVTeX and achemso do not work. Many authors stay readable with the styles of ACL and ICLR: their names
  stand in rows with numbered affiliations below; when a title block is still too small for them, Orange says so.
- **A Chinese name or word in an English paper** now also works with classes that load packages late, such as IEEEtran.
- **Charts at the right width.** A chart that Orange draws from the ledger can now be as wide as its place in the paper: one column
  (88 mm), two columns (180 mm) or any width from 60 to 200 mm (**Data & figures → Chart from the ledger**, `orange figure chart --width 88`).
  Its letters then have a readable size there. When a build says that the text in such a chart is too small, **Draw it 88 mm wide** draws it again
  with the same values, without newer runs (also `orange figure redraw acc.pdf --width 88`); build again afterwards. For this the paper must give the chart
  a width, as in `[width=\linewidth]`: with `scale=` or `height=` Orange says what to write first. When other papers show the same chart, it names them: the chart changes there, too. New charts have
  their font in the file, which many submission systems ask for; charts from before get it when they are drawn again. The line that Orange offers for
  the paper now has `width=\linewidth`, so that a chart does not run out of its column. Without a width, charts look as before, except that long titles and names
  are broken into lines instead of being cut off.
- **Short title** of a paper for the page head, where its template has a place for one.
- **Author names for venues that review blind.** Papers for ICLR and NeurIPS leave the author names, affiliations, e-mail addresses and
  acknowledgements out of the PDF from the next build on, because the profiles of these venues now say that the reviewers do not see
  them; "Anonymous Authors" stands there. Each build then lists where the paper still shows who you are (text, AI-use statement, figures and the hidden data they bring along, properties of the PDF),
  with file, line and the words around it; that keeps it from being ready to submit until you change it or accept it with a reason. A Chinese name that is also an ordinary
  word (高峰) is asked about once. The reference list is not searched: citing your own work is fine. To print the
  names all the same: **Change…** in the box Format, or `orange paper format W1 --names print`. To leave them out for another venue or without one: `--names omit`,
  or say it in your own venue profile. The Word file always prints the names.
  A paper for ICLR or NeurIPS that was ready to submit keeps that status until its next build; it asks for that build, because its last PDF has the names.
- **Authors with an address.** `orange paper new "…" -a "Ada Lovelace <ada@example.org> (Example University)"` puts the e-mail address and the affiliation
  where a journal's template prints them; the dialog of a new paper takes the address the same way.
- **Corresponding author.** With `corresponding = true` the styles of ACM, LNCS and AAAI now mark the author, too, and IEEE's journals print who it is, with the address. IEEE's conference style has no place for it.
- **Experiment plan.** For a research point you can write down, before the runs, what will be measured against what,
  how often, and what counts as success. Locking the plan records its date and a checksum; a later change is a new
  version with a reason, and every version stays readable. The locked plan is `contract.yaml` in the folder of the
  experiment and part of the version history. It can be saved as a sheet (Markdown) for somebody who has no Orange.
  Orange runs nothing and writes no scripts for it.
- **Results beside the plan.** Orange shows how many planned results are in and which are missing, what differs from
  the plan (another dataset, a run older than the plan, a change after the first run), and the numbers next to your
  own words about success. It asks when only you can know: which value in the files is the planned metric, also when
  several could be (`accuracy` and `val_accuracy`), separately for each dataset. When some runs call the metric
  `accuracy` and others `acc`, say so once: the numbers and the evidence then use both. What Orange does not know gives no
  number and no "passed": results on two data splits are not put together unless you name both, runs that do not say their
  dataset are asked about, also when they come later, a dataset that left the plan is not counted for the one that remains,
  and a metric without a number keeps its column and the reason.
- **Two rigor items answered from dates.** With a locked plan, Orange answers "Metric pre-registered" and "No post-hoc
  metric swap" for experiment evidence itself: yes when every run used started after a version that names the metric,
  no when the plan did not name it or came later. When it cannot tell, it says why and your answer counts, as before.
  Your own "no" always counts. A "no" that rests on a time in `run.json` can be corrected with a note.
  The evidence also names the runs you left out or set aside, with date and reason, baselines and datasets that came
  into the plan or left it only after the runs had started, and the other planned metrics. The start time comes from `run.json`, which your
  own script writes: Orange can show that the times fit, it cannot prove the order.
- **The experiment plan on the command line:** `orange exp plan`, `edit`, `lock`, `check`, `assign`, `metric`,
  `verdict`, `export`. `orange exp check` ends with the commands that record the evidence, one for each planned metric,
  ready to run. A command that replaces an earlier answer of yours says so. When the plan
  answers "no", `orange point evidence` names the command or the options that correct it if you know better.
- **The experiment plan in the browser.** A research point has a page for its plan. Orange fills in what the card says;
  text is saved as a draft while you write, and stays on the page when the plan is locked, changed or archived elsewhere
  meanwhile. Before you lock a plan you see the whole sheet. The page then shows the
  results beside the plan, the questions only you can answer, and your verdict; the sheet can be printed or saved as
  PDF. The dialog for experiment evidence offers the planned comparisons and shows at once what the plan answers; the
  evidence you recorded then stands on the page in one line. When you set a run aside that it uses, or say something else
  about it, that line and the page of the research point say so and ask you to record the evidence again (the guide names
  one rare case without this notice). The
  import dialog starts with the research point and can take the next folder without closing.
- `orange run import` takes several folders at once. A folder that cannot be imported does not stop the others; it is
  listed at the end, and the command then ends with an error code. After an import for a research point with a locked
  plan, Orange says what each run is in the plan and which results are missing.
- **The plan in the reproduction package.** A package holds every version of the experiment plan, as you locked it. Its
  README lists the versions with their dates and says for each run which one was in force when it started, by the time in
  `run.json`, and whether you left the run out of the plan. The plan contains your hypothesis, notes and budget: leave it
  out with `--no-plan` or the check box if others should not read it.
- The user guide has a new section 8.4, "The experiment plan". The function `write_run_json` in section 14.2 takes `plan` and
  `dataset`, so that Orange knows which row of the plan a run belongs to. If you copied it into a script before, copy it again.
- **Orange learns what you think of its research points.** Three things belong together; none changes a score, and the
  judges never see what you wrote. Tried in demo mode only: whether it leads to better ideas is not known yet.
  - *Archive with a reason.* **Archive** asks why (one sentence, optional) and has a second button, **Archive, never
    suggest again**, for one point and for several at once (`orange point archive P0009 --reason "…" --never-again`).
    Such an idea is not proposed again, also in slightly other words. In completely different words or in another
    language it is not recognised, and now and then a new idea that shares most of its words is dropped; the
    exploration report names each one. Later you can change the reason or add the block without restoring the point;
    only a restore lifts the block, and it clears the reason too.
  - *Your reasons reach the explorers.* The next exploration gets them as a hint: at most 15 lines from the last 12
    months, and of each point only what you wrote last. The window that starts it shows the exact text; you can edit or
    hold back a reason, or choose **Not this time** (`orange point judgement`, `orange explore start
    --no-my-reasons`). The switch is in Settings → Verification and questions (`explore.use_my_reasons`, on by
    default). In an imported project Orange first asks whose reasons they are. The chat model can read the archive
    reason of a point you talk about, as before, also when you hold it back.
  - *Rate new points blind.* **Rate blind** above the report of an exploration, **My ratings** on the Research points page
    or `orange point rate` show up to 5 new points, one at a time, without score, conclusion or id. You say whether a
    point is worth a week of your work, then Orange shows its own view. A table compares your first blind answers
    with Orange's conclusions; below 30 of them it says nothing reliable. An answer is not counted as blind when you
    have seen the score: Orange remembers what its web page has shown on this computer, and asks you about points that are
    older than this version. Orange does not verify by itself what
    you called not worth it (pin it to override).
  - If you keep your own version of an explorer prompt in `.orange/prompts`, add `researcher_notes` to its `variables`
    and a line `{{ researcher_notes }}` to its text; without them Orange uses its own prompt, and `orange doctor` says
    so.
- **Export a paper to Word.** `orange paper export-word W1` and "Export to Word" on the paper page write
  `export/W0001.docx` through your own pandoc (3.1 or newer; Orange does not ship it, and `orange doctor` shows
  whether it is found). The export runs the same checks as the PDF build, sets references in GB/T 7714-2015 (numeric
  or author-date) for Chinese papers, Chicago author-date for English ones or your own `.csl`, accepts your own
  template (`--reference-doc`), and lists with file and line what Word shows differently or not at all. One way only:
  LaTeX stays the source, and edits made in Word do not come back. Known limits: numbers are plain text, not Word
  fields, and can differ from a venue class; no page references, table of contents or venue templates; algorithms and
  `tikzpicture` drawings are shown as source; small `\tikz` drawings in the line and macros with
  a star or an optional argument first in `\NewDocumentCommand` are left out, each with a report entry; colours are lost, with a
  report entry; units of siunitx are always written
  with powers, and an undeclared one shows its name; captions say "Figure" and "Table" even when the paper renames them; theorem environments that only
  the venue class defines get Orange's title and number; a nested table with several columns becomes text. Checked with
  pandoc 3.9, LibreOffice and, on sample papers, Microsoft Word 16 for Mac, not with WPS.
- **Word export: numbers, conditions, tables and figures come out as in the PDF.**
  - *References* show the number LaTeX prints, wherever the label stands (a second label of a heading, a later sentence, a
    list, a row without a number). In the 32 whole papers used for measuring, all 1,672 references that have a number
    in the PDF have the same one in Word. Your own counters, chapters, `secnumdepth`, and what your template's main file sets
    (`\numberwithin`, `\renewcommand{\thefigure}{…}`) are followed.
  - *Conditions.* Switches (`\newif`, `\newboolean`, `\newtoggle`), also those of the main file, `\unless`, `\ifx`,
    `\ifdefined`, `\if0\blind` and `\ifthenelse{\equal{…}{…}}` are carried out, also behind `\expandafter`. **Before you send an anonymous version:** where Orange cannot
    decide (a number, a switch of the venue's class, a switch that another file of the template or a command such as `\pgfkeys` or `\let` may set, the text of a macro of the template or of one that a package command such as `\appto` may have changed, a name that only a `\providecommand` or `\providebool` of your text defines), Word shows both texts, also the one the PDF hides. The report names each
    such place (`condition_undecided`); look at all of them. Look also at the skipped commands (`command_skipped`) that may set a switch.
    A `\providecommand` of a name that a file of your template mentions has an entry, too: the PDF may show the template's text.
  - *Tables.* A `\\` after `\centering` in a cell is a line break and no longer a new row; text beside a `\multirow` or behind a
    `\multicolumn` stays in its cell; formats without braces (`l*{3}c`) are read.
  - *Figures and tables with several titles.* Each title stays with its own picture or table, with sub-figures too, and
    `\captionof` is followed. A picture without a title no longer gets the one of its neighbour. A sub-figure without a title
    shows no letter, as in the PDF.
  - *Lists* within lists show the labels their references have. An environment that is never closed no longer stops the export.
  - Long tables and papers with hundreds of figures export in seconds.
  - *Limits.* References to pages and to lines of an algorithm show `??`. So does a label in an environment, or behind a command, that only
    the venue's class or a package defines (`IEEEeqnarray`, theorems of `\declaretheorem`); what is counted there does not
    count in Word, so check the numbers behind it. Each has a report entry. A note has the number Word gives it.
    A figure's title always stands below its pictures.
- **Word export: the file looks like the PDF.**
  - Every picture takes the same share of the text width as in the PDF, also in sub-figures, `minipage`s, tables and
    two-column papers, and where your template names the width (`\newcommand{\halfcol}{0.48\columnwidth}`). A width
    Orange cannot read has a report entry. Parts of a figure stand side by side without lines around them, and `trim` with `clip` becomes a
    crop (the Word file still holds the whole picture).
  - Tables are centred, with the horizontal rules of the PDF (not those of `\specialrule`); rows and short tables are not divided between pages, and notes stay
    with their table. Columns beside a `p{0.5\linewidth}` are as wide as their words, in Chinese too; they were one
    letter wide in Word.
  - The braces of `\underbrace` and `\overbrace` span their formula, the box of a proof stands in its last line, and an
    item with a label of its own (RQ1) has no bullet.
  - A4 with page numbers, and Word no longer opens the file in Compatibility Mode. A template of your own keeps its
    page and styles.
  - A definition with an argument in the text (`\newtcolorbox`, `\titleformat`) is left out with a report entry; it
    stopped the export.
- **`orange workspace new-id [FOLDER]` gives a copied project an ID of its own**, so that you can use it next to the original.
- **The reasoning check lists what to fix.** The card, `orange point show`, `evidence.md` and the writing package show
  each defect with its proof, the second opinion and the suggested repair, plus the reviewers' arguments and
  counterexamples. Items can be ticked off on the web page or with `orange point fix P0007 D3 [--undo]`; a tick
  changes only the number of open items, never the status or the score. "Revise by the objections" is now also offered
  for a verified point with open items, and skips what you ticked off.
- **Retest tool for maintainers** (`evals/retest_review.py`): runs the new reasoning check on copies of real points or
  on 12 constructed ones, with an estimate, a hard cost cap and resume. Reviewers get no `load_skill` tool there, so
  that every call has a known worst case; the plan names the skills that are left out.
- **Take a project off the list.** `orange workspace list` and `orange workspace remove <ref>`, `DELETE
  /workspaces/{ws}` and "Remove from list" on the web Workspaces page remove the entry from Orange's list only: no
  file in the project folder is deleted or changed, and a relocated cache folder is kept (its path is printed).
  Removal is refused while a chat answer is being written or a job runs or waits for an answer. When the folder is
  missing, unfinished jobs are cancelled only after you confirmed that. Other open tabs of the removed project say so.
- **Check that cited works support what your paper says about them** (M2-05). `orange paper cite-support <paper>` and
  the "Citation support" panel on the paper page check each citing sentence against the stored full text of the cited
  work, or its abstract when there is no full text: supported, partly supported, contradicted, not found or cannot
  check, with the quoted passage. Orange checks that the quote really occurs in that text, with its signs and whole
  numbers, and lowers the verdict when it does not. The number of model calls is shown before anything starts; the job
  has a budget, can be paused and cancelled, and a rerun pays only for sentences or sources that changed. The report is
  written to the paper folder (`cite-support/report.json` and `.md`), and `orange paper review` uses results that still
  match the text: contradictions become major findings, full-text "not found" minor ones.
  Known limits: the quality of real models has not been measured (the evaluation set consists of constructed passages);
  "not found" means only that the best-matching passages did not support the sentence, and on an abstract alone it is
  weak evidence; only the first 8 MiB of a stored text are searched; works without stored text or an abstract cannot be
  checked; a configured reranker receives the citing sentence and the stored passages without redaction.
- **A review panel for the self-check, with an area chair.** Off by default. Turned on for a paper (`[review]
  panel = true` in `paper.toml`) or for one job (`orange paper review W1 --panel`, or the switch on the web page),
  several methods reviewers of different model families answer independently and an area-chair model groups their
  items. Set it up with `orange model panel review_panel <a> <b>` (at least 2 models from 2 families) and
  `orange model set area_chair <c>`; Orange says what is missing before a job starts. Each item passes the evidence
  checks before the area chair sees it, and the report shows who raised it. The area chair can neither add nor
  drop items: it can set aside, with a reason, only what a single reviewer raised, and what it sets aside stays in
  the report. A blocker that only one reviewer raised and the area chair would set aside is shown as "disputed":
  it is not revised, it stays open until you settle it (the later rounds of the same job carry it along), and a
  job with nothing else left stops with `disputed`. Every reviewer and area-chair call, with or without the panel,
  is now recorded in the AI-use ledger (not in the generated statement, as these calls write no text of the paper).
  Known limits: tried only with demo and test models, and whether a panel finds more real problems than one
  reviewer has not been measured; "the same passage" is judged from quotes and evidence references alone (a carried
  disputed blocker is replaced only by a new blocker quoting the same passage, so one that is raised again in
  other words is listed twice); a new
  job does not carry over an earlier job's disputed blockers; not available for `orange paper review-external`.
- **Import reference lists from CNKI, Wanfang, EndNote, NoteExpress and Zotero.** "Import a file…" on the References
  page, `orange ref import <file>` and `POST …/references:import-preview` / `:import` read RIS, EndNote tagged (`.enw`),
  EndNote XML, NoteExpress, RefWorks and BibTeX files, recognised by their content, in UTF-8, UTF-16 or GB18030. A
  preview lists the entries, duplicates and problems with their line numbers; only the chosen entries are imported, and
  importing the same file again adds nothing. Imported entries are unverified and cannot be cited until they are
  verified (`orange ref verify`, only when asked) or confirmed by hand. Notes and attachments are not stored, and file
  links are never opened. CNKI's own variants of RefWorks and EndNote are read. Known limits: tested with hand-written
  sample files only, no real CNKI, Wanfang or NoteExpress export yet (the CNKI layouts were compared with the samples of
  the public Zotero translators for Chinese sites); volume, issue and pages come from the file and are not confirmed by
  verification; Big5 is not recognised.
- **Your own venue profiles.** You can describe a journal, a conference or a class of venues (such as your school's
  list A) yourself and use it wherever a built-in profile is used: as a target, for a point, a paper or a writing
  package. **Manage profiles** in the web app (from the target settings or a venue picker) offers a form that needs no
  YAML; the CLI has `orange venue profile new`, `edit`, `check`, `copy`, `delete`, `export` and `import`. Start from
  an empty form, from a copy of any profile, or from an OpenAlex lookup by name or ISSN (only when you ask; no model
  call). Profiles are YAML files in the project (`.orange/venues/`) or in `~/.orange/venues/`; built-in profiles are
  never changed, and replacing one needs a confirmation; replacing a profile of your own in the same place
  overwrites it, and the web app and the CLI say so before you do. Profile pages show the values with the form's
  labels in your language, and a verdict that is outdated because its profile changed says that. Every rule or number can name a web page or be marked as
  your own statement, with the date checked and an expiry; a value without a source is shown as unconfirmed and
  lowers the confidence of a verdict. A broken file is listed with the field that is wrong and can be repaired in
  place. Deleting a profile in use lists the targets, points and papers first; after a change, verdicts made with the
  older version are marked outdated. Imported files are treated as untrusted data.
  Known limits: the bar of your own profile is your estimate and is not calibrated, so confidence is never above
  medium; saving through the form removes YAML comments; projects that are not open are not checked before a
  deletion; the OpenAlex draft was tested with recorded answers only; "mark everything as my own statement" leaves a rank
  alone whose source is free text or a web address without a date, so correct such a source by hand.
- **A price for cached input, per model.** `orange provider price --cache-read` and the optional "Cached input" field
  under "Models & prices" set it, in the same currency as the input price and not above it; without one, cached input is
  still counted at the full input price. `orange provider price <provider> <model>` alone shows the stored price.
  Changing only the input and output prices used to drop a stored cache price without a word; it is now kept, and the
  CLI says so. A kept price is never read in another currency: changing the currency asks for the cached input price
  again.
- **Revise a point by the reviews from its page.** "Revise by the reviews" appears for a point of Orange's that failed
  its reasoning review; the dialog says what happens and that it costs model calls, and starts the same job as
  `orange point verify <id> --revise`, at standard or deep depth. `GET …/points/{pid}` reports `can_revise`; while a
  revision still waits for its verification the page offers Verify instead (`revision_pending`).
- **Third-party relays and custom endpoints, as many as you need.** Settings → Model providers has a group of its own
  for them: "Add relay" asks for a name, the API URL, the key and an optional price multiplier, then tests the
  connection; the protocol, the ID and the region are under Advanced. Entries can be edited and deleted (the dialog
  names the roles that use them). "Models & prices" lists the models a service reports with their effective prices,
  takes exact USD or CNY prices, also for models that are not listed, and tests one model with a short paid call. The
  CLI has the same: `orange provider add --price-multiplier`, `edit`, `remove`, `models`, `price` and `test --model`.
- **Connection tests recognise a wrong address**: an API URL without its version gets a suggestion that one click
  applies, and a web page is no longer taken for an API. A refused model test names the reason.
- **Imported experiment results now raise a point's evidence score (E).** `orange point evidence`, the point page's
  "Record experiment evidence" dialog and `POST …/points/{pid}/evidence` compare method and baseline runs from the
  ledger with a fixed rule (no model): E = 3 needs 3 seeds per side and a consistent advantage, 4 adds an ablation,
  5 adds p < 0.05, and a consistent disadvantage refutes. The rigor checklist is recorded as the user's statement.
  The web dialog shows each run's experiment, seeds and values. Venue verdicts are reassessed afterwards, so targets
  that require experiments can now reach "meets". Voiding a used run, or changing the point's hypothesis or method,
  invalidates the evidence; venue verdicts made before the latest change of the evidence are marked as older than it
  and no longer support a recommendation until the point is assessed again. Every logged seed counts: a run whose
  seeds are ambiguous is left out with the reason. The dialog records exactly what was previewed.
- **The official CCF list can be loaded from a PDF you saved**: `orange venue download ccf --file PATH` (`-f`),
  `POST /venues/imports/ccf` and Settings → Ranking lists → "Use a PDF I downloaded" import the list with the same
  parser and stored result as the download. The PDF is read on this computer, www.ccf.org.cn is never contacted, and
  the file option works offline (then without new ISSNs). A file that is not the list is refused with a worded reason
  (`venues.ccf_file_rejected`).
- **Reproduction packages carry each run's lock**: found by the recorded hash or path, checked against the SHA-256,
  stored once per distinct hash (`env/<sha12>/`); the README names it and warns when it differs (`env_lock_differs`)
  or is not in it (`env_lock_missing`). Files in hidden folders (`.env`, `.aws/` …) and in folders that are never
  shared are never included, whatever link or spelling leads there, and neither are hard links or, outside the run's
  own files, files whose name is not that of a lock. The contract line appears only when a contract exists.
- **Import records the environment lock**: when `run.json` names none and the folder holds exactly one lock
  (`uv.lock`, `pixi.lock`, `poetry.lock`, `conda-lock.yml`, `Manifest.toml` …, or a fully pinned `requirements.txt`),
  Orange records it and says so (`env_lock_detected`); what `run.json` says is never changed, and nothing is detected
  when `run.json` cannot be read.
- **Outdated web builds are reported**: `packaging/install.sh --source <checkout>` and `orange doctor` warn when the
  checkout's web build is older than its web sources or message catalogs (`doctor.web_assets_outdated`).
- **A hint when an English paper's title is Chinese.** `orange paper new` and the web "Start a paper" dialog point
  out that an English submission needs an English title and that `title` can be changed in `paper.toml`; creating the
  paper is not blocked.
- **The venue-tier gold set has its CCF half**: 18 papers from OpenAlex whose tiers were confirmed against the CCF
  7th-edition PDF (`evals/`). The OpenReview half is still open.
- **Hard-coded UI string checks, in CI and `scripts/check_all.sh`** (§5.13 "硬编码的字符串";
  `docs/dev/CI.md` §1): `scripts/check_ui_strings.py` walks the CLI, server and core report code (Python
  AST) and fails on literal user-facing text — `print` / `typer.echo` / Rich panels and tables,
  `state.text` / `state.print`, server `message` / `detail` dicts without a `code` — that must come from
  `content/locales/{en,zh-CN}` through `msg()` / `t()`; product names and code-like tokens are allowed,
  and `# i18n: allow — <reason>` is the documented escape hatch. The catalog check
  (`python -m orange_core.i18n.check --error-codes`) now also reports **untranslated keys**: a zh-CN
  message identical to its English source that still contains a Latin word fails unless the key is in
  `UNTRANSLATED_ALLOWED` (names that read the same in both languages), next to the existing key /
  placeholder / ICU parity checks and the `errors.<code>` coverage of every `OrangeError`. In the web,
  the ESLint rule `orange/no-hardcoded-ui-text` (error, with its own tests in `pnpm --dir web test`)
  flags JSX text, string children and user-visible props (`title`, `placeholder`, `aria-label`, …) in
  `app/src/**/*.tsx`; `<code>` / `<pre>` content and aria-hidden text are exempt. All three run in
  `.github/workflows/ci.yml` (the `python` and `web` jobs) and in `scripts/check_all.sh`.
- **The `en-XA` pseudo-locale and Playwright layout screenshots** (§5.13 "用伪语言构建后截图";
  `docs/dev/CI.md` §2): `en-XA` is generated at run time from the English catalog
  (`web/app/src/i18n/pseudo.ts`) — accented look-alike letters, ~38% longer (padded with `·`), wrapped
  in `⟦ … ⟧`, with ICU arguments, plurals and selects untouched — so an unlocalized string stands out
  and a long translation must still fit. It exists only with `VITE_ORANGE_PSEUDO=1`, is never a
  saveable locale, and never ships: `scripts/build_web.sh`, `scripts/check_all.sh` and the CI `web` job
  grep the build for `en-XA` (and the mock backend) and refuse it. `pnpm --dir web screens` drives
  Playwright over 17 pages × `en-XA` + `zh-CN` × 1280×800 and 1024×768 against the in-browser mock
  backend and **fails** on horizontal overflow, clipped buttons / headings / tabs (unless marked
  `data-truncate-ok` for intentional user-data truncation) and raw catalog keys on screen; possibly
  hard-coded text is report-only. Screenshots and an overflow report (`report.json`, `summary.txt`)
  land in `web/app/screens/`. The new gating CI job `web-screens` runs them with chromium and a CJK
  font and uploads the `web-screens` artifact (kept 14 days); locally they are opt-in via
  `scripts/check_all.sh --screens` (`ORANGE_SCREENS_CHANNEL=chrome` uses the installed Chrome).

- **Edit the judge panel and every role's fallbacks in the web and the CLI** (§5.7 "每个角色都可以配置后备模型",
  §5.9, §6 M1a node 2; `docs/dev/MODEL-RUNTIME.md`, `docs/dev/ARCHITECTURE.md` §7, user guides 4.2–4.3):
  Settings → Model routing is now editable, not a read-only view. The judge is a **panel editor**: add
  models (duplicates ignored), remove them, and watch a live check ("N models from F families — needs at
  least 3 models from at least 2 families"); **Save panel** stores the list as you typed it, **Clear**
  removes it (at project scope the app panel then applies). Every other role has an **Edit fallbacks**
  button: an ordered list you can add to, reorder and remove, with **Save** and **Clear**; a fallback equal
  to the main model is marked "skipped", and a badge says when the effective fallbacks come from the other
  scope. New `orange model panel [NAME] MODEL… [--clear] [--app]` (NAME defaults to `judge`) and
  `orange model fallbacks ROLE [MODEL…] [--clear] [--app]`, with the same project/app scope rules as
  `orange model set`. `PUT /models/routing` now validates a panel's size and family diversity
  (`routing.check_panel`; 422 `models.panel_too_small` / `models.panel_single_family`) and stores the refs
  as given — pinning and the project privacy check still happen at run time, and their warnings stay
  visible. The judge takes only a panel: a single model or a fallback list for it is refused
  (422 `models.panel_role`), a panel for a non-panel role is refused (422 `models.not_panel`, unknown role
  `models.role_unknown`), and clearing stays allowed for any name. `GET /models/routing` reports each
  role's own scope values (`panel`, `fallbacks_at: {app, project}`, `fallback_source`, `from_panel`).
  en + zh-CN.
- **Routing notes are shown to you** (§5.9 模型目录; `docs/dev/MODEL-RUNTIME.md`, user guides 4.2–4.3):
  the per-role `warnings` the server already returned are now rendered. The web lists them under each role
  ("Routing notes for …"): an alias with no exact snapshot (`models.pin.unpinned`), a fallback dropped by a
  privacy mode, a panel that is too small or single-family, and a single `roles.judge` value that is
  ignored (`models.warning.panel_role_model_ignored`) — a role left unset by an invalid panel now shows the
  reason instead of just "not set". `models.pin.resolved` is informational, `models.pin.exact` is not shown.
  After saving, an alias that stays unpinned also raises a warning toast. `orange model routing|set|panel|
  fallbacks` print the same notes (yellow; `models.pin.resolved` dim). Recording is unchanged: only exact
  snapshots are pinned, never `latest` aliases; an alias warns after saving, never before. en + zh-CN.
- **Provider data-retention / training policy in the CLI** (§5.9 Provider 配置; user guide 4.1):
  `orange provider list` gains a **Training use** column (whether the vendor may train on your prompts, or
  "Runs locally" for a local runtime; `—` without a policy, and a provider that no longer points at this
  computer shows none). `orange provider list --policy` adds one line per provider with the retention
  statement and the source it was checked against and its date — the same rules as the web's provider note;
  a local runtime shows the "runs on your own machine" statement instead of a "checked" line. en + zh-CN.
- **Verification and questions in web Settings** (§5.2, §5.6, M1a node 2; user guide 12): a new
  **Verification and questions** section edits the project's `[points]` — `verify_mode` (auto / manual),
  `verify_depth` (quick / standard / deep, with the honest depth hint under it) and `ask_policy`
  (balanced / strict) — through `PATCH /workspaces/{ws}/config {points}`, with a pointer to the privacy
  modes. Previously these could only be changed in `orange.toml` or with `orange config set`. en + zh-CN.
- **A desktop notification when a question is asked, with a real setting and toggle** (§5.6;
  `docs/dev/PRIVACY.md`, `docs/dev/ARCHITECTURE.md`, user guides 9 and 12): `[notifications] os` is now a
  documented `AppConfig` setting (off by default), settable with `orange config set --app notifications.os
  true`, `PATCH /config`, or the new checkbox in web Settings → App defaults; a hand-written
  `[notifications] os = true` keeps working. When on, the server shows one system notification per batch of
  newly created questions (`jobs/question_notify.py`, wired into `jobs_lifespan`): the most urgent open
  question's id and first line (blocking questions headline), how many more are waiting, and whether it
  blocks work, in the workspace's UI locale. It is throttled to one per workspace per minute (a throttled
  batch is dropped, not queued — the inbox and the 12-hour reminders still announce it), skips events older
  than ten minutes so a catch-up refresh never replays old questions, and re-reads the setting for every
  batch. The 12-hour reminder loop is unchanged. The notification stays on this computer (macOS `osascript`,
  Linux `notify-send` with the untrusted question text HTML-escaped) and shows only the id and first line;
  nothing leaves the computer. en + zh-CN.
- **"Add budget and continue" in the web** (§5.9 "超支后…追加预算后继续", M1; user guides 10 and 11): a job
  paused because its budget ran out shows a notice with **Add budget and continue**; the dialog shows the
  job's and the project's spend vs limit, lets you pick which budget to raise (only scopes that have a
  limit; the job preselected when it is used up), and on submit raises it (`POST …/budget/raise`, new SDK
  `raiseBudget` / `useRaiseBudget`) and resumes the job. If the resume is refused because the other budget
  is still used up (`jobs.budget_exhausted`), the dialog stays open with the error inline so you can raise
  that one too. An active job with a budget has an **Add budget** button (no resume). The point page's
  budget-paused notice gains the same button in point mode (amount in the project currency); it reports
  whether the point continued (`resumed_points`) or its budget is still used up. en + zh-CN.

- **Chat history you can reopen, and built-in skills you can override** (§6 M1 "agent 交互", §5.1,
  §5.8 "覆盖内置 Skill", §5.17 item 9; user guides 11 and 13): past chat conversations are kept in the
  workspace cache and listed newest first — the web chat's **Conversations** panel reopens one (its
  messages, open AskUser questions and approval cards come back), and renames or deletes it; the URL
  carries the thread id, so a reload reopens the same conversation, and **New conversation** keeps a
  saved conversation's attachments (only a never-sent draft drops them). Tool calls render as
  expandable cards (arguments and result, keys masked), and a call that starts an exploration shows a
  live job card (phase, round, working agents, spend, open questions, a link to the exploration panel);
  a job the chat started links back to its conversation. New `GET/PATCH/DELETE
  /workspaces/{ws}/conversations[/{cid}]` and `orange chat list / show / rename / delete` read the same
  sessions (questions and approvals are answered in the web chat). Built-in skills can be copied to
  your skills or to the project (`orange skill override`, web Settings → **Skills**), where the copy
  replaces the built-in and records the version it came from; when a later Orange version changes that
  built-in, `orange skill diff` / **Show changes** show the differences, `orange skill check`, `orange
  migrate` and `orange doctor` flag the copies that need review, and you follow the update (`override
  --overwrite` / **Take the new built-in version**, always confirmed) or keep your copy (`orange skill
  keep`); a built-in that no longer ships stays in use as your copy. Skills with scripts list their
  files for informed consent (`orange skill confirm`, **Review scripts**), bound to the files' checksum
  and withdrawable; Orange never runs them automatically. Hardening (§5.17): tool arguments, approval
  messages, tool errors and conversation titles are secret-masked on the wire and on reopen (the model
  still sees the full history); a skill folder that is a symbolic link or resolves outside its library
  is refused, and attachment deletion never follows a link out of the workspace cache; deleting a
  conversation while it answers is refused (409 `chat.conversation_active`), and a new run of a
  conversation being deleted is refused (409 `chat.conversation_deleting`); the CLI escapes terminal
  control and bidi characters in untrusted text (diffs, transcripts).

- **Web page "Experiments" — the experiment data page** (§5.10 "实验数据管理界面", §6 M1b;
  `docs/dev/COMPUTE.md` §10, user guides 11, 14.2): a new page (`/w/<ws>/runs`, navigation right after
  "Data & figures") lists the imported runs with status, mark, main metrics, seeds, duration, cost and
  provenance (complete / partial, the missing fields in the badge's tooltip and now also as screen-reader
  text). Filter by experiment, research point, mark and status — the filters live in the URL, so other
  pages link straight to them; when nothing matches, "No run matches these filters" offers **Clear
  filters**. Tick 2–8 runs to **compare** their metrics in a table and **overlay their curves** (choose a
  metric and, when there are several, a split; one line per run and per seed, told apart by colour *and*
  dash pattern; optional log y; a run without that curve is listed as "no curve logged", a failed curve
  request shows an error with retry, and series on a different x axis are listed rather than mixed onto one
  axis). Mark a run **for paper**, **remove** its mark, or **void** it (a reason is required and voiding is
  final — no paper can ever cite the run, and figures or tables showing it become invalid); a stale
  revision reloads the list with a "changed meanwhile" note. **Import results…** imports a folder on the
  computer where Orange runs (a new or existing experiment, a research point, where it ran, labels, "mark
  for paper"); a successful import opens the new run, and an import with warnings stays open in a result
  step that lists them in the UI language (a skipped link, a renamed file, partial provenance, dropped
  hardware fields, truncated metrics …) with a button to open the run; the same files imported again offer
  to open the existing run or import a second copy. The page also lists the **experiments** and the
  **evidence ledger** (loaded when opened, "Show more" pages through it). Each run links to its **run
  page**: facts (started / ended / duration, exit code, cost, where it ran, seeds, labels, notes, command),
  **provenance** (each field with its value — commit and hashes shortened, the full value in the tooltip
  and a copy button — or "missing"; a localized hardware summary; the data-manifest check), **metrics**,
  **curves**, **ledger entries** and **files**. Run summaries now carry the recorded **cost**, and a void
  run can still be viewed (void only forbids citing). A research point's Runs box links to the run page and
  to Experiments filtered by the point. SDK methods for every new endpoint; texts in English and Chinese
  (`web.runs.*`, `web.run.*`, `web.chart.*`).
- **The evidence ledger as a workspace view, with a mark filter** (§5.10; `docs/dev/COMPUTE.md` §10):
  `GET …/ledger` returns the ledger oldest first with each entry's run mark and citability, filtered by
  experiment, point, run, metric, citable and now **mark** (`for_paper` / `none` / `void`), with `limit` /
  `offset` paging. The filtering lives in core (`ExperimentService.ledger_view`) so the web and CLI share
  it; the Experiments page's ledger section passes the page's mark filter and loads only once opened.
- **Numbers from the ledger in the paper editor, with click-through to their source** (§5.10, §5.11, D1′
  "论文里的数字点一下就能看到来源"; `docs/dev/WRITING.md` part 4, user guide 15.5): a read-only
  `GET …/papers/{pid}/values` (nothing written, no event) backs a **Numbers from the ledger** panel on the
  paper page — every value with its key (a copy button for `\ov{key}`), printed text, metric · split · seed,
  run (a link to the run page), experiment and whether the text uses it; **Source** opens the ledger entry
  and the run's provenance. Runs linked to the paper but excluded are listed with their reason (void, not
  marked for paper, listed but missing), and a not-marked run can be **Mark for paper** right there — the
  mark sends the run's current revision (fetched through the query cache), and a stale revision shows the
  "changed meanwhile" note and refreshes the values. Keys used in the text that are no value of the paper
  are listed as "the build stops at these keys". Every `\ov{key}` / `\ovn{key}` in a section's LaTeX is an
  inline button (with a screen-reader description of the printed value and run) opening the same source
  view; while the values are loading or failed it says they are unavailable rather than claiming a build
  error. **Write orange-values.tex** regenerates the files. `run.*` events refresh the panel.
- **Review someone else's manuscript from the web, with an uploaded PDF** (§5.12, §5.17;
  `docs/dev/WRITING.md` part 3 §6, user guide 15.4): a **Review someone else's manuscript** button on the
  Papers page opens the same local-model review as `orange paper review-external`. The publishers' warning
  is shown first and cannot be dismissed; the reviewer models and where each runs come from a new preflight
  (`GET …/papers:review-external`), and a remote primary model needs an explicit per-run confirmation
  (nothing is remembered). The manuscript is a PDF picked in the browser (≤ 10 MB, sent as base64) or an
  absolute path on this computer; the result shows the counts, hidden-text report, language, models used,
  results folder and items. en + zh-CN.
- **Preview the built PDF in the browser** (D4; `docs/dev/WRITING.md` part 4, user guide 15.5): the build
  box's **Preview PDF** shows the PDF in the browser's own viewer in a same-origin iframe
  (`GET …/papers/{pid}/pdf?inline=true`: inline disposition, `X-Frame-Options: SAMEORIGIN`,
  `frame-ancestors 'self'`, `nosniff`, `no-store` — no `sandbox`, no `object-src`; the app's HTML CSP is
  unchanged), next to **Open in a new tab** and the download link. No PDF.js or CodeMirror dependency.

- **Event payload models, exported JSON Schemas and generated web types** (§3, §5.19,
  ARCHITECTURE §4/§7): every event type's `data` now has a Pydantic model (the Python source of truth)
  registered in `orange_core.events.payloads`. `scripts/export_schemas.py` exports them to
  `schemas/events/` (envelope + one file per type), `schemas/config/` (`orange.toml`, `config.toml`) and
  `schemas/kb/` (`kbpack.toml`, `kb.lock.json`), plus a sorted `schemas/index.json`; each file kind carries
  its `schema_version`. `web/sdk/src/events.generated.ts` is generated from those schemas (`KNOWN_EVENT_TYPES`
  is the generated `EVENT_TYPES`), and `export_schemas.py --check` fails when model, schema or TS drift.
  `ORANGE_STRICT_EVENT_PAYLOADS=1` (set in tests) makes `EventStore.append` validate every payload.
- **`migrations/README.md`** (§5.15, §5.19): the top-level migrations folder documents the
  workspace format version, the per-file version constants and schemas, the forward-only / backup-first /
  dry-run-on-a-copy rules (the event log is never rewritten), and the step table.

- **Real-model evals in CI, blind review and the venue-tier runner** (plan §5.14; `docs/dev/CI.md`, `evals/README.md`):
  the nightly real-model smoke (`.github/scripts/nightly_smoke.py`) drives `orange` end to end with the cheapest
  models that meet the judge-panel rule, records the real cost even when a step fails, and runs under the monthly
  budget guard shared with the weekly evals. The new `evals-pr.yml` runs the evals on pull requests that touch the
  gated paths with real models, compares them with the base branch (separate Orange state per run, tolerance 0.15,
  provisional) and can be made a required check with `ORANGE_EVALS_PR_GATE_REQUIRED=true`; it never uses
  `pull_request_target`, and changes to `evals/human/` do not start it. `evals/blind_review.py` prepares and scores
  a blind review of Orange's top points (precision@5 over the fixed top group; incomplete ratings give "unknown"
  instead of a verdict). `evals/run.py venue-tier` measures venue-tier prediction (baseline-only result); it skips
  with a stated reason until the gold set is built with `evals/build_venue_tier.py` (no gold data is shipped).
  Owner setup: `ORANGE_SECRET_*` secrets, the config variables and, optionally, branch protection.

- **`orange self check`, `orange self update` and `orange self backup`** (§5.16 "更新", §7;
  `packaging/README.md` §8, user guides 16.5): Orange now updates itself on request, never in the
  background. `orange self check` reads the release list (GitHub's releases of the repository, or
  `[updates] feed_url` / `ORANGE_UPDATE_FEED`: an `https://` URL or a local file; plain http and redirects
  to http are refused) and shows the newest version of the **stable** or **beta** channel
  (`[updates] channel`, `--channel`, `--beta`; beta also offers a/b/rc/dev releases). `orange self update`
  shows the plan and asks (`--yes`, `--dry-run`, `--version X.Y.Z`; an older version is refused), refuses
  while the server runs, **backs up** `~/.orange` and every registered workspace
  (`~/.orange/backups/<time>-update-<from>-to-<to>/`: `orange-home.tar.gz` without the program, caches and
  earlier backups, workspace export archives without the registered datasets, reproduction packages and
  writing packs — `data/MANIFEST.sha256` and `DATASHEET.md` stay; the same holds for the backups `orange
  migrate` makes, and no export contains an interrupted data import —, `manifest.json` with
  `schemas/updates/backup-manifest.schema.json`), downloads the new release's `install.sh`, checks it
  against that release's `SHA256SUMS`, runs it with the remembered mirror options, and then runs the new
  version's `orange migrate --all`. A failed update leaves the installed Orange as it was and names the
  backup; what decides is the version the environment reports afterwards, so an installer that fails only
  after the new version is in place (e.g. on the `orange` link) is reported as such, and the workspaces are
  still migrated (exit status 1). A release file that cannot be downloaded is the new
  `updates.release_file_unavailable`, not a release-list error. An Orange that the installer did not
  install (a checkout run with `uv run`, an old uv-tool installation) only gets the manual steps (for a
  checkout: `git pull`, then `sh packaging/install.sh --source . --force` in it). `orange self backup
  [--skip-workspaces]` makes the same backup on demand.
- **Old update backups are removed** (`[updates] keep_backups`, default 3; `0` keeps all): right after its
  backup, `orange self update` keeps the newest three of its own backups and removes older ones with the
  workspace archives their manifests list (only `*.orange.zip` files in a `backups/` folder, never through a
  link) and says so. Backups made by `orange self backup` and anything else in `~/.orange/backups/` are
  never removed.
- **Update reminders, automatic checks off by default** (§5.16, §5.17): after a command in a terminal
  the CLI prints one line when the last check found a newer version (at most once a day per version), or
  suggests `orange self check` when nothing was checked for 30 days (at most weekly); never with `--json`,
  and only from a local file (`~/.orange/cache/update-check.json`). The web UI shows a banner you can hide
  per version and a new **Updates** section in Settings (installed version, channel, automatic check,
  reminders, last result, **Check now**). `[updates] auto_check = true` lets the local server read the
  release list about once a day; it is off by default and never runs in demo mode, and the request
  carries only a generic User-Agent. In demo mode (`ORANGE_RUNTIME=demo`) a release list or release folder
  is read only from a local file, by `orange self check|update` and the server alike. New `GET /updates`
  and `POST /updates/check` (409 `updates.offline` in demo mode unless the list is a local file, 502 for
  feed errors, 422 for a bad `feed_url`); `[updates] remind = false` turns all reminders off.
- **Release workflow, draft only** (§5.16; `docs/dev/CI.md` §2, `packaging/README.md` §1.1): pushing a
  tag `vX.Y.Z` (or a manual run for an existing tag) makes `.github/workflows/release.yml` check the tag
  against the package version, build the release files with `scripts/build_release.sh --smoke` and create
  a **draft** GitHub release (a/b/rc/dev versions as pre-releases). It never publishes: publishing a
  release and the repository's visibility stay the owner's decision. Only its draft job has a write token;
  no caches; actionlint and zizmor pass.

- **More literature sources, a DataCite layer and a DOI cross-check** (§5.8, §5.11, D1′;
  `docs/dev/LITERATURE.md`, user guides 5 and 15.1): new projects also search **OpenReview** (anonymous
  `/notes/search`) and **Europe PMC**, which covers PubMed (`literature.sources` default
  `openalex, crossref, arxiv, dblp, openreview, europepmc`; existing projects keep their list). PubMed ids
  (`pmid:…`, PubMed and Europe PMC URLs) and OpenReview ids (`openreview:…`, forum URLs) are identifiers
  of their own in `verify_reference`, `get_work`, closest works and refutations of research points and
  the library (CSL `PMID`); an OpenReview id is checked through a title search, because OpenReview
  answers no id lookups without an account, so a closest work known only to OpenReview is recorded with
  its title (`search_literature` says so next to such results). An identifier that none of the project's
  sources can look up (a PubMed id in a project without `europepmc`, such as every project created
  before this version) is reported as "can only be checked on europepmc" (`identifier_uncheckable`,
  naming the source to add), never as a reference that does not exist. **Semantic Scholar** is available
  as a non-commercial opt-in only: it is used when an `[apis.<id>]` entry of that kind is enabled
  (`orange api enable semantic_scholar`, Settings → APIs; this also switches on an entry saved under
  another name, such as `orange api add s2 --kind semantic_scholar`) *and* the project lists it. Helpers
  that only receive identifiers: doi.org's registration-agency lookup, **DataCite** (a DOI that Crossref
  and OpenAlex do not know is verified against DataCite's record — Zenodo, figshare, Dryad, software and
  data DOIs — method `datacite`; other agencies stay "confirm by hand"), **OpenCitations** (CC0 citation
  graph for `citation_neighbours` when OpenAlex is switched off or out of credits) and **Unpaywall** (a
  legal open-access PDF link in the agents' `get_work` lookups, only with a contact e-mail; the e-mail of
  the Crossref or OpenAlex entry is used when Unpaywall has none of its own, and Settings shows it).
  `literature.external_search` applies to every service; the contact e-mail now goes only to OpenAlex,
  Crossref and Unpaywall. **DOI cross-check** (`[literature] doi_cross_check`, on by default): a DOI that
  only an aggregator reported (OpenAlex, Europe PMC, Semantic Scholar, dblp) is confirmed at its registry
  before the reference counts as verified; a DOI no agency registered, or one registered for a clearly
  different work, blocks the reference that claims it (`doi_unconfirmed`) and is dropped, with a warning,
  from a work found by title or another id. doi.org's "DOI does not exist" is cached for one day only,
  so a freshly registered DOI is not refused for long. This replaces OpenDraft's "2 of Crossref / OpenAlex /
  Semantic Scholar" rule from the porting plan (decision and rationale in `docs/dev/LITERATURE.md` §8 and
  `docs/porting/README.md`; no OpenDraft code was read).
- **Rate-limit status and today's usage for every literature API** (§5.9, §7; `docs/dev/LITERATURE.md`
  §3–4): Orange records per day and service the requests it sent, "too many requests" answers, failures,
  the latest outcome and the limits the service reports in its headers
  (`~/.orange/cache/literature_usage.json`; the reported window is shown only until it ends), and a
  back-off a service asks for now holds every request of that service; a wait longer than a minute is
  refused locally instead of being sent. Orange's own back-off after a failed request shows as "not
  answering", not as the service asking Orange to slow down. `GET /apis` lists
  all eleven services (search sources, identifier helpers) with `enabled`, `ready`, `opt_in`, `terms`,
  OpenAlex `credits` and a `rate_limit` status (OK, not used today, waiting N s, rate limited, used up
  today, key rejected, blocked, not answering, off); `POST /apis` takes `enabled`; the test button records
  its request. `orange api list` shows the status and credits columns, and `orange api enable|disable
  <id>` switches a service on or off on this computer. Settings → Literature and other APIs groups the
  services, shows each one's status line (requests today, credits, Orange's pacing, the service's window),
  an on/off switch and the test button; Settings → Literature sources picks the project's sources in
  order, what may be sent and the DOI cross-check.

- **The reference library outside the writing job** (§5.1, §5.11, M1b; `docs/dev/REFERENCES.md`, user guides
  15.6 and 13): new `orange ref list|show|add|from-point|confirm|remove|check-retractions|fetch|text`, the
  REST routes under `/workspaces/{ws}/references` and a **References** page in the web UI. Add a work you
  already know by DOI, arXiv id, PubMed id, OpenReview id, dblp key, OpenAlex id or title: it is verified
  exactly like the writing job's proposals (existence, title / author / year match, retraction status), and
  a work that cannot be verified is not added — Orange shows why and the works that came close — unless you
  keep it unverified (`--allow-unverified`); such an entry becomes citable only when you **confirm it by
  hand** with a note of what you checked (books, reports, theses, papers no database knows; never a
  retracted work). `orange ref from-point` (and "Add the works this paper's points name" on the paper page)
  brings the verified works your research points name — closest works, refutations, the papers you gave, and
  the works a card draft found for a title or a PDF you gave — into the library. An identifier the project's
  literature services cannot check (a PubMed id without Europe PMC, an OpenAlex id while OpenAlex is off) is
  reported as such, naming the source to add (`identifier_uncheckable`), never as not found. Adding a work
  that is already there, also under another identifier (a title, or the DOI of a preprint added by its arXiv
  id), leaves the existing entry untouched: a new lookup never downgrades a verified entry. Every change
  records a `reference.*` event (new projection slice `references`; the web refreshes live).
- **Retractions are re-checked before submission** (§5.11 "撤稿检查"): `orange ref check-retractions
  [citekeys…] [--paper W1] [--force]` asks Crossref / OpenAlex again, and Europe PMC for PubMed's
  retraction flag when `europepmc` is enabled (any service saying "retracted" wins, as in verification; a
  work PubMed flagged stays retracted while Europe PMC cannot be asked; works with only a PubMed id are
  checked too; only the DOIs and PubMed ids are sent; works
  checked in the last day are skipped unless forced, and a forced re-check uses no cached answer; the
  stored check time is the time of the services' answer). `orange paper cite-check` now re-checks the cited
  works first (`--no-retraction-check` skips it; the report is returned as `retractions`), and marking a
  paper submittable does the same; the new submittable gate `retractions_unchecked` fails while a cited
  work with a DOI has had no successful check in the last 7 days. A newly retracted work loses its
  citable status and the citation gate reports it; a full text fetched before is kept but marked
  RETRACTED in its title, first heading and a notice line, so every passage agents find in it says so.
  A check that cannot reach the services keeps the stored status and says so.
- **Open-access full texts, fetched on request and searchable by the agents** (plan D8; §5.8): `orange ref
  fetch <citekey…> | --all` (web: "Fetch full text", "Read") downloads the arXiv LaTeX source first —
  unpacked as untrusted data and turned into Markdown with hidden text removed and counted, best effort:
  comments and excluded comment environments, white, phantom, zero-size and tiny text, conditional branches
  that are never typeset (`\iffalse`, `\if0`, `\ifnum0=1`, `\newif` switches never turned on) and the
  arguments of macros that typeset nothing (`\newcommand{\hide}[1]{}`, `\todo` with `todonotes` disabled) —
  else the arXiv PDF, else the open-access PDF OpenAlex names, or Unpaywall's when Unpaywall is enabled with
  a contact e-mail (visible text only). Nothing behind a paywall is fetched, nor anything for a retracted
  work; every download and redirect is restricted to public internet addresses, size-capped and
  rate-limited. Downloads share the literature services' rate limits: when a service has asked Orange to
  wait more than 60 seconds, a download fails at once with `rate_limited` and the time to wait instead of
  hanging. Downloads are refused in demo mode and with literature access off. The files stay in
  `references/pdf/` and `references/parsed/` — git-ignored, never exported or packed — and the knowledge
  base indexes the parsed texts as a new read-only `references` layer (between project and user), so agents
  can search what a cited paper says. No new dependency.

- **Adding a research point is a card draft you confirm, with papers, PDFs and imported notes** (§5.2.1,
  §5.1, §5.2, §5.4, §5.17; user guides 2, 8 and 8.2, `docs/dev/EXPLORE-PIPELINE.md` §3,
  `docs/dev/ARCHITECTURE.md` §6–7): `orange point add` and the board's **+ Add research point** now create a
  point in the new `draft` status. A background `draft` job looks up the papers you gave (DOI, arXiv id,
  PubMed id, OpenReview id or link, OpenAlex / DBLP key or title; only identifiers and title keywords leave
  your computer and each result is shown as found and verified, retracted, not found, cannot be checked,
  invalid or failed; an identifier the project's literature services cannot check — a PubMed id without
  Europe PMC, an OpenReview id without a title, an OpenAlex id while OpenAlex is off — shows "cannot be
  checked", not "not found", and is looked up again once the source is enabled; an OpenAlex id is verified
  through the identifiers OpenAlex lists for it, DOI cross-check and retraction check included; a DOI whose
  registry could not be reached is a failed lookup, tried again), reads your PDFs on this machine with hidden text left out
  (kept in `references/pdf/`, git-ignored and never exported) and has the `explorer` model fill only the
  card fields you left empty; a missing decision goes to the inbox and the draft is redone after your
  answer. You review the card and confirm it (`orange point confirm P11,P12`, **Confirm draft** on the point
  page, **Confirm drafts (n)** for ticked points); only then is it verified and scored, at once with
  `verify_mode = "auto"` (a draft refuses `verify` with `not_confirmed`). The CLI waits for the draft, shows
  it with the resolved papers and asks before confirming (`--yes`, `--no-wait`, `--no-draft` for the old
  behaviour); `--paper` takes PDF paths, `--dataset` repeats. The web add dialog gains method, datasets and
  PDF upload (up to five PDFs of 10 MiB each: each is uploaded in its own request, so no request comes near
  the server's 16 MiB body cap). The target venue you give is checked against the venue registry (unknown →
  `venues.not_found`) and is assessed first when the point is verified, also when it is one of the
  project's targets and even when it is not; its verdict is shown, but only the project's targets decide
  whether the point is kept.
  The papers Orange verified become the card's closest works and are put first among the works the novelty
  critic and the judges compare the point with (a paper found on OpenReview by its title stays among them).
  New `orange point edit` and the web **Edit card** (title, problem, hypothesis, motivation, method, claimed
  contribution, datasets, compute, validation plan, success threshold, stop criteria, risks) change a card
  against the revision you saw: on a 409 the form keeps your values, lists the fields changed on both sides
  and offers **Save my changes over the new version** or **Discard my edits**; **Sync point.md** imports
  file edits from the web. New `orange point import ideas.md` (`-` for stdin, `--max`, `--venue`) and
  **Import ideas** on the board turn the research ideas in your notes or a PDF into drafts, leaving out
  ideas already on the board (archived ones included) or repeated in the file; the import's job page on the
  web lists the drafts it added, the ideas it left out (with the point each one repeats) and says when a
  long source was cut at 60,000 characters. An imported PDF is parsed and identified once per import, not
  once per idea, and the imported text reaches the model escaped as data. API: `POST …/points` takes
  `datasets`, `pdfs` (content, a local path, or `stored` for a PDF uploaded with the new `POST
  …/points:pdf`) and `draft` and answers `draft_job`; new `POST …/points/{pid}/confirm` and `POST
  …/points:import` (202 `draft` job, results in its `progress`); refusals `points.pdf_rejected`,
  `points.import_rejected` (with reason labels), `points.import_source_missing`, `points.import_failed`.
  Verification of a point added with `draft: false` resolves its papers first; recorded verification runs
  replay unchanged. Prompts: `explorer/complete_card` v3 (the whole card, the researcher's papers as data,
  sourced assumptions), new `explorer/extract_points` v1.

- **Fine venue assessment after selection and on demand** (D11a option C, §5.2, §5.4 items 2–3;
  `docs/dev/VENUES.md` §8, `docs/dev/EXPLORE-PIPELINE.md` §3, user guides §5 and §8): selecting a point now
  starts a background `assess` job in which the whole judge panel joins the venue assessor as simulated
  reviewers of the confirmed primary venue (when Orange has a profile of that venue itself — a tier primary
  target such as `tier/ccf-b-ai-ml-conf` was checked during verification and gets no automatic fine pass —,
  the point's scores use the current rubric and no panel verdict of the profile's current version exists;
  `[venues] assess_on_select = false`, or the new checkbox in Settings, turns it off). The select answer
  says what happens next (`fine_assessment: {target, planned, reason}`), and
  the CLI and the web say it too. Any verified point can be assessed by hand against any venue or tier
  profile: `orange point assess P0007 --venue jcp [--venue …] [--budget N]` (shows the plan and asks first),
  `POST …/points:assess {ids, targets?, dry_run?}` (404 `venues.not_found` for an unknown venue, 422
  `points.nothing_to_assess` with the reason per point) and **Assess venues** in the point's venue matrix.
  Only the verdicts change; the cost is charged to the point's budget. A paused or budget-paused assessment
  that is resumed continues where it stopped: venues it already assessed are not assessed or charged again.
  `orange point select --venue` accepts short names (`jcp` → `venue/jcp`), and verification now also
  assesses the venue you gave with `orange point add --venue`, first, and shows its verdict; whether the
  point is kept still depends on your configured targets only (runs recorded earlier keep their steps).
- **Scope similarity to a venue's recently accepted papers** (§5.4 item 2.1): with an embedding model
  configured, the scope check compares the point with up to 50 papers the venue published in the last three
  years (OpenAlex, abstracts only; the profile's exemplars when the venue has no OpenAlex source) and
  reports a calibrated value (1 = as close as the venue's own papers are to each other). The judgment record
  says how many papers, which window and which embedding model (`orange point show`, `venue-fit.md`, the
  web). Without an embedder, in demo mode or with OpenAlex disabled nothing is computed and nothing is sent;
  a failure never stops an assessment. Its OpenAlex requests count in `orange budget report` (stage
  `venue_assess`).
- **Auto-generated venue data: three-year topic distribution and exemplar papers** (§5.4 item 1, §5.21;
  `docs/dev/VENUES.md` §6, `docs/dev/api-notes/openalex-venues.md`): venue profiles gain `openalex_id`,
  `scope.topic_distribution` (the venue's OpenAlex topics of the last three complete years with their
  shares) and five exemplar DOIs, each with field provenance. The scope check shows the reviewers the topic
  shares, and `orange venue show` lists topics, exemplars and the OpenAlex id. A monthly GitHub workflow
  (`venue-refresh.yml`, OpenAlex only, no keys) drafts refreshed profiles and uploads them for review; it
  never changes the built-in profiles itself. `venue/jcp` (profile 2026.12.0) now carries the three fields,
  drafted with the builder from OpenAlex and marked "pending human review"; `venue/neurips` and
  `venue/iclr` have no ISSN and get them once a maintainer has confirmed their OpenAlex source.
- **`orange-venue-builder`, the venue-profile authoring tool** (§5.21; `docs/dev/VENUES.md` §7): `draft`
  builds a new profile from OpenAlex (by ISSN or OpenAlex id; an ambiguous name lists the candidates) and
  the venue's author-guide, AI-policy and scope pages (the `venue_assessor` model extracts each value with a
  verbatim quote; a number whose quote is not on the page is dropped, an unquoted text is flagged;
  `--like tier/…` copies Orange's estimates and says so), and `refresh` re-reads a profile (`--auto-only`,
  `--pages`) with a diff and a `profile_version` bump. Every value carries its source, retrieval and expiry
  dates and "pending human review"; the output is a draft plus a Markdown review checklist in `--out`, never
  the built-in folder, and git is never run. `--no-llm` uses OpenAlex only. Its help is in English or
  Chinese (`--locale`, else the app's UI language).

- **Dataset registry with a checksum manifest** (§5.10 "数据集登记", §5.1 `data/`; `docs/dev/COMPUTE.md` §11,
  user guides 14.3): `orange data import <path> --name … [--processed] [--source --license --version
  --description --citation]` copies a local file or folder into `data/raw/<name>/` (made read-only) or
  `data/processed/<name>/`; `orange data register` records data already under `data/`; `orange data list |
  show | edit | rehash | remove` and `orange data manifest [--refresh | --check]`. Hidden files and folders
  (`.gitattributes`, `.zenodo.json`) are skipped by the import with a warning, as the manifest leaves them
  out, so a fresh dataset is "unchanged". Showing datasets or the manifest reads no data file: files never
  hashed on this computer (a copied project, a deleted cache) are "not checked on this computer" until
  `orange data manifest --check` (web: **Check files**) reads them. `data/` may be a link to another disk.
  Orange keeps `data/MANIFEST.sha256` (`sha256sum -c` format, over every data file) and a generated
  `data/DATASHEET.md` (source, licence — "unknown" is flagged —, version, citation, files, size) up to date
  and tracked in git, while the data files themselves are git-ignored (before anything is copied). Orange
  never downloads data. Runs are checked against the data: `orange run show` has a **Data** line (`GET
  /runs/{id}` `data_manifest`: same data / data changed since the run / not recorded), an import whose
  `run.json` `data_manifest_sha256` is not the current manifest warns, and the dataset list names the runs
  that recorded other data. REST: `/datasets`, `/datasets:import`, `/datasets/{id}` (`PATCH` with
  `revision`, `DELETE`), `/datasets/{id}/rehash`, `/data/manifest`, `/data/manifest:check`; events
  `dataset.created | updated | rehashed | removed` (display ids `D0001` …).
- **Figures and tables generated from the ledger, with provenance** (§5.10 "从账本一键生成图表", §5.11, §5.1
  `results/figures/`, `results/tables/`; `docs/dev/WRITING.md` §7, user guides 14.4): `orange figure chart
  --name … --metric … [--run …] [--kind bar|line] [--x label:<key>] [--split …]` draws a bar or line chart
  (mean ± sample standard deviation over seeds) straight from the ledger into `results/figures/<name>.pdf`
  plus an SVG preview, the chart data and a `.provenance.json` naming the runs and ledger entries —
  byte-identical for the same inputs, no new dependency; a value present for several splits asks for
  `--split`. `orange figure register <image> (--script <path> --run/--entry … | --author)` records the
  provenance of a figure made elsewhere (the script's SHA-256 is kept and `figure list` flags a changed
  script; generative images are refused as before); `orange figure list | show`. `orange table generate
  --name … --metric … [--paper W…]` writes `results/tables/<name>.tex` + `.csv` whose every cell is `\ov{…}`
  of one ledger entry (so it passes lint-numbers), and with `--paper` copies it into the paper
  (`\input{tables/<name>}`); `orange table list | show`. REST: `/figures`, `/figures/{name}` (+ `/preview`,
  `/provenance`), `/charts`, `/tables`, `/tables/{name}`.
- **Reproduction package export** (§5.10 "导出复现包"; `docs/dev/COMPUTE.md` §12, user guides 14.5): `orange
  repro export (--paper W… | --run R… …) [--out PATH] [--zip] [--no-code]` (REST `POST /repro`, download
  `GET /repro/{name}`) writes, for a paper (the runs behind its `\ov` keys, figures and tables) or chosen
  runs: each run's `run.json`, command, metrics, logs and ledger lines; the experiments' contract, configs,
  environment locks and a snapshot of the run's commit when the code repository has it (the files as stored
  in git, read from its object database and written into a deterministic tar by Orange — not `git archive`,
  so no smudge filter or other command from the repository's config runs; once per commit); the dataset
  registry, manifest and datasheet (never the data files, large artifacts — listed with size and SHA-256 —
  or library PDFs); for a paper its values, build record, figures and tables with their provenance and
  plotting scripts (a script in `.orange/`, `.git/`, `references/pdf|parsed/` or `data/` is refused when the
  figure is registered and never packaged); a `README.md` in the workspace language with honest notes on what is missing (partial
  provenance, changed data or files, no code snapshot; the reasons for what was left out are translated
  too), `manifest.json` (`schemas/repro/manifest.schema.json`) and `CHECKSUMS.sha256`. Default destination
  `results/repro/` (git-ignored); nothing is overwritten; void runs are never included.
- **Web page "Data & figures"** (`/w/<ws>/results`, navigation after References; `docs/dev/WRITING.md` part
  4, user guides 11, 14.3–14.5): the dataset registry (source, licence with "unknown licence" flagged,
  version, files, size, fingerprint, whether the files changed; import a path of this computer, register
  data under `data/`, edit with the dataset's revision, rehash, unregister after a confirmation), the state
  of `data/MANIFEST.sha256` with "write manifest and datasheet" when stale, and the runs that recorded other
  data; figures with their provenance status (worded like the build), the runs they name with current marks,
  a preview and the plotted values of an Orange chart; "Chart from the ledger" (citable runs only; a value
  with several splits offers one button per split), "Record provenance…" for figures made elsewhere; tables
  with their LaTeX source and CSV and "Table from the ledger" (optionally copied into a paper); reproduction
  packages of a paper or chosen runs with a download link, contents, what was left out and warnings. A
  paper's page has an "Export reproduction package" box. `dataset.*` events refresh the page; a voided run
  marks the figures that show it invalid. SDK methods for every new endpoint; texts in English and Chinese
  (`web.results.*`).
- **Provenance eval after the review stage** (§5.14 "没有来源的数字个数 = 0"; `evals/README.md`,
  `docs/dev/WRITING.md` part 2 §9): new gold set `provenance-review.v0` (4 papers, en + zh-CN, two with a
  hostile reviser that answers revisions with number tricks and unsafe constructs) and gate
  `provenance-review / unsourced_numbers = 0`: each paper is written by the writing job, then reviewed and
  revised by the review job (2 rounds), and the printed PDF plus lint-numbers are measured after the last
  revision; a paper the review did not revise is a failed unit, so the set cannot pass by measuring nothing.
  Demo run on the development Mac: 4 papers, 6 sections revised, 2 unsafe revisions rejected, 0 unsourced
  numbers. The CI `tex` job runs both provenance sets.

- **CI checks that Orange contacts nothing it should not** (§5.18; `docs/dev/PRIVACY.md` §2,
  `docs/dev/CI.md`): a new egress gate (`packages/orange-server/tests/privacy/test_egress.py`) runs the real
  server in a fresh interpreter with a socket guard installed before any import, drives an exploration, a
  verification, knowledge-base indexing and search, the doctor, the data-flow report and the chat in demo
  mode, and fails when any Python socket tries a host outside the allow-list derived from the configured
  providers and literature services (with their identifier helpers: doi.org, DataCite, OpenCitations; and
  the release-feed host when automatic update checks are on). `orange_core.testing_egress.EgressGuard` and
  an `egress_guard` fixture are available to any test.
- **See where your data goes** (§5.18; user guide 12.1): a data-flow report lists, for every feature that
  can reach outside this computer (model roles; literature search in OpenAlex, Crossref, arXiv, dblp,
  OpenReview, Europe PMC and Semantic Scholar; the identifier helpers doi.org, DataCite and OpenCitations;
  Unpaywall, only with a contact e-mail; open-access full-text downloads; venue data and venue scope
  comparison; component downloads; connection tests; compute servers; update checks and installs;
  telemetry), the hosts it contacts, what it sends under the current settings and whether it is active, off
  or refused by a privacy mode — built from the same settings the features read. The contact e-mail is
  listed only for the services that receive it. The embedding model's entry says that it also receives a
  research point's text (title, problem, hypothesis, method, claimed increment) for the venue scope
  comparison of every verification and venue assessment; the scope comparison shows as off when no
  embedding model can be used; Unpaywall is listed as asked while agents work; an update install lists
  the package index (PyPI or your mirror) and GitHub's file storage; the model entries name the PDFs and
  notes you add to points or import. `orange privacy dataflow [--all]`, `GET
  /api/privacy/dataflow`, web Settings → Privacy.
- **Zero-data-retention-only projects and a local-only switch in the web** (§5.18; user guide 12.1):
  `privacy.zdr_only = true` routes only local models and providers you marked as having a
  zero-data-retention agreement (`orange provider zdr <id> [--off]`, web Settings → Providers); a role
  with no allowed model fails with `models.zdr_only` instead of silently using another model. Both
  modes can be switched in web Settings → Privacy, which shows before saving which roles would be left
  without a model. The ZDR mark is your statement about your account; Orange says it cannot verify it.
- **The chat agent's permissions are yours to set** (D1′ AgentScope / Codex CLI / OpenCode, reference
  rebuild; user guide 12.2): permission modes `default`, `accept_edits`, `read_only` and `bypass`, plus
  `allow / ask / deny` rules per tool, tool group and resource (deny beats ask beats allow), in the app
  config and per project. The policy fails closed: an unknown tool is denied, a rule naming an unknown tool
  is refused, and a broken policy denies every tool that changes something. A project's `orange.toml` (which
  may come from a shared or cloned project) can only make the agent stricter than your app settings — the
  stricter mode wins, its deny and ask rules apply, its allow rules and an automatic reviewer are ignored
  and listed as such — unless you turn on `permissions.project_may_relax` (app setting; web "Let projects
  relax permissions"). Calls that need approval show an approval card in the chat; with
  `permissions.approvals_reviewer = "auto_review"` a model of the new `approval_reviewer` role answers first
  (the tool's arguments and your message reach it as fenced data that cannot forge a request) and any
  failure hands the request to you. `orange permissions show|mode|reviewer|rule add|rule remove`, `GET
  /api/permissions` (rules are saved through the app and project config, which refuses a rule naming an
  unknown tool), web Settings → Agent permissions. Background jobs are unchanged: fixed tools, questions in
  the inbox.
- **Assumptions with a checked basis instead of needless questions** (§5.6; user guide 9): when Orange
  completes the card of a research point you added (the card draft of `orange point add` and `orange point
  import`, or verification), it may fill a small gap (a default parameter, a wording, an ordering) with an
  assumption when it cites a basis the code can check — a paper it was given, an earlier answer of yours, a
  project setting or a note of yours. Without a valid basis, in a category Orange never assumes (hypothesis,
  metric, dataset, venue, budget, ethics) or with `points.ask_policy = "strict"` it asks you instead.
  Assumptions are listed with their basis on the point (`orange point show`, the web point page) and counted
  in the inbox; a card draft whose assumption is refused asks you, and waits for your answer when the
  question is blocking (a non-blocking one is asked while the draft completes; answering it does not draft
  the card again). Other steps still ask questions (non-blocking where the code rule allows).
- **Jobs say what "done" means and prove it** (D1′ DeerFlow `batch_task`, reference rebuild;
  `docs/dev/ARCHITECTURE.md` §6, user guide 7): every job kind has acceptance criteria (a card-draft job:
  every draft was completed, waits for your answer, was confirmed or stopped at its budget; a venue
  assessment: every target of every point that can be assessed got a verdict), and a finished, failed or
  cancelled job records one verification receipt (`job.receipt_recorded`) saying which criteria passed; who
  started a job is recorded (`delegation.via`: CLI, web, chat, an inbox answer, the automatic verification,
  or the fine assessment that follows a selection, shown as "started automatically (fine assessment …)" and
  filtered with `?via=auto_assess`). A machine-wide capacity controller runs at most `jobs.max_running` jobs
  at once (app setting, default 4); further jobs queue (also a resumed job, or one that continues after your
  answer: it then shows running and queued), a job waiting for your answer frees its slot, and a queued job
  is paused or cancelled at once. `orange explore status`, the web job panel and `GET
  /api/workspaces/{ws}/jobs/{jid}` show the criteria, the receipt, who started the job and whether it is
  queued.
- **Three new built-in thinking skills** (§5.8 builtin skill seeds, D1′; user guide 13):
  `research-brainstorming` and `creative-research-thinking` (stage `explore`, ported from Orchestra
  Research AI-Research-SKILLs, MIT) and `claim-appraisal` (stage `verify`, ported from K-Dense
  Scientific Agent Skills, MIT), adapted with Orange's rules: cite only papers a literature tool
  returned, no invented numbers, ask about goals and constraints, kept ideas become research-point
  cards, no scripts, no files, never a change to scores. Licences were checked at pinned commits and
  recorded in `third_party/` and `docs/porting/`; PaperSpine and AutoResearchClaw's skills were checked
  and not ported (reasons in `docs/porting/paperspine.md` and `docs/porting/autoresearchclaw.md`).
- **Collaboration styles** (D1′ AutoResearchClaw, mapping only; user guide 12.3): how `verify_mode`,
  `ask_policy`, the permission mode and reviewer, and budget limits combine into a full-auto, a
  gates-only or a co-pilot way of working; `docs/porting/autoresearchclaw.md` records why SmartPause's
  self-confidence trigger and PIVOT / REFINE were not adopted.

- **The knowledge base is wired into every agent and kept indexed** (§5.8, §D8, §5.7, §5.1;
  `docs/dev/KNOWLEDGE.md`, user guides 4.5 and 13): exploration, verification, writing, reviewing and the
  chat agent now search the workspace's knowledge base (session → project → user → built-in), and each
  exploration round hands the explorers the passages that best match the direction (folded into the
  round's existing context step, so recorded runs replay unchanged). The `embedder` role adds search by
  meaning (vector size from `[kb] embedding_dimensions` or one remembered probe; `[kb]
  request_dimensions` for models that shorten their vectors) and the `reranker` role reorders the best
  20 hits through a `/rerank` server (vLLM, Jina, Xinference, LocalAI); without them, or when
  `privacy.local_models_only` refuses a cloud model, search stays keyword-only and nothing is sent. Demo
  mode (`ORANGE_RUNTIME=demo`) never uses them (state `unusable`, reason `demo`).
  The server re-indexes changed files of `knowledge/` and `~/.orange/knowledge` in the background by
  polling (stat fingerprint, no new dependency; `[kb] watch = false` turns it off), shared user and
  built-in indexes are kept per embedder (the shared indexes earlier versions built directly in
  `~/.orange/cache/index/kb/` are no longer read: delete those `chunks_*` files and folders by hand to
  free the space), and `orange kb add` takes Markdown, text and PDF files and
  folders as well as packs (`--subdir`, `--overwrite`, `--replace`) and starts indexing at once. New
  `orange kb status` (layers, hidden text, rebuild reasons, embedder and reranker state with the reason
  they are not used) and `orange kb refresh [--rebuild] [--wait]`, with `GET /kb/status` and
  `POST /kb/refresh`. Agents also get an **exact search** (`grep_knowledge`: a phrase, symbol or number,
  as grep does) next to `search_knowledge`.
- **A failing embedding model never stops indexing** (`docs/dev/KNOWLEDGE.md` §2–3): when a `ready`
  embedder does not answer (offline, out of credit, 429, a vector size that no longer matches), new and
  changed files are indexed without vectors and are keyword-searchable at once (problem `embed_failed`);
  their vectors are added later from the stored rows, without reading the files again. Layers are
  refreshed independently, and a failed refresh or missing vectors are retried after 30 s, doubling up to
  1 h (a change in the folder is retried at once); searches never wait for such a retry, and for 60 s
  after a failure search does not call the model. `orange kb status` shows the files waiting for vectors
  and the next try (`GET /kb/status`: `vectors_pending` per layer, `retry_at`); `orange kb refresh`
  retries now. `data/raw/` is not indexed or watched (raw data, not knowledge text).
- **Chat attachments** (§5.8 L4): the web chat's **Attach files** gives Markdown, text or PDF files (up
  to 10 MB each, 20 per conversation) to that conversation only; its agent searches them with the
  knowledge base and is told their names. They live in the workspace cache, are never committed, and
  are deleted with **New conversation** or after a day without use
  (`GET/POST/DELETE /workspaces/{ws}/chat/{thread}/attachments`).
- **`ORANGE.md` and `~/.orange/memory` brief every agent** (§5.1, §5.8 L2): the project's `ORANGE.md`
  (8000 characters; `AGENTS.md` instead when `ORANGE.md` is missing, empty or still the `orange init`
  template, as in an existing repository) and the user's memory notes (4000 characters) are added to the
  chat agent and to every background call as quoted background, not instructions, from the next call
  on; the simulated reviewers of someone else's manuscript do not get them.
- **Skills reach the background roles** (§5.8): a skill whose `metadata.orange.stage` is `explore`,
  `verify`, `venue`, `writing` or `reviewing` is given to that stage's agents (project and user skills
  inlined, built-in ones through `load_skill`), a language skill such as the zh–en academic glossary to
  every agent writing in its language; the briefing (by hash) and the skill versions used are recorded
  in each call's `budget.charged` event (`context`) for provenance, and `kb.lock.json` follows hand edits
  of skill folders.
- **Model routing checks the kind of model** (§5.7): `embedder` takes only embedding models,
  `reranker` only reranking models, chat roles and panels neither (422 `models.kind_mismatch`; names the
  catalog does not know, as on your own server, are accepted). The web settings list only the models
  that fit each role and explain the two knowledge roles; **Other model…** takes the name of a model your
  own server serves (such as `ollama:bge-m3`). `orange kb status` describes the reranker in its own
  terms (not set / not usable: results are not reranked).

- **Venue rank data: your institution's lists, open lists on request, and verdicts you can audit**
  (§5.4, §5.8, §5.21, D9; `docs/dev/VENUES.md`, user guides 5.1). Set the **evaluation basis**
  (`venues.systems`, or Settings → Target venues → Evaluation basis): those systems come first, are shown
  to the simulated reviewers (canonical and deduplicated, `cas` → `cas2025`), and tiers are compared only
  within one system. New systems **SJR**, **Scopus** and **CSSCI** (aliases `scimago`, `南大核心`); a new
  unknown id is refused with `venues.unknown_system`, while a basis system whose last list you removed
  stays in Settings, marked "no list", until you untick it. **Import** the ranking lists you hold (JCR,
  CAS, SJR, Scopus exports or a university list) as CSV with `orange venue import FILE --system …
  --edition … [--tier …]` or the upload in **Settings → Ranking lists**: English and Chinese headers, the
  JCR export layout and the scimagojr.com export as is (`SJR Best Quartile` is the tier, never the overall
  rank; multi-ISSN cells split), UTF-8 or GBK, ISSN check digits, per-row warnings shown once for the list
  they concern, and a JCR data-year warning; a file without an edition column asks for one, membership
  lists (SCI, Scopus, EI, 北大核心) need no tier column, and a CSSCI / CSCD list without one asks for
  `--tier core|extended`. File content is never echoed in errors and imported text reaches prompts and
  records as one clipped line. The lists stay in `~/.orange/venues/imports` and are never uploaded; a
  busy imports folder is reported (`venues.imports_busy`) instead of hanging; `orange venue data [remove
  KEY]` lists or removes them with every attribution they need, `orange venue rank QUERY` looks a venue
  up offline (also the agents' `lookup_venue_rank` tool), and imported ranks show beside the profile
  ranks in `venue list` / `show`, Settings and the assessment. **Open lists only on request**, each naming
  the hosts it contacts and refusing a redirect to any other host (`venues.host_refused`):
  `orange venue download ccf` (or `orange init --download-ccf`, or the Settings button) parses the
  official CCF PDF (pinned URL and SHA-256 `271b630b…` of the 7th edition: 37/113/145 journals and
  58/132/196 conferences, 681 entries; a newer edition is stored under its own label such as `8th-2027`),
  adds ISSNs from OpenAlex (only when OpenAlex is enabled in the app and the project's literature sources)
  and dblp keys from ccf-deadlines, lets the official list win and reports tier conflicts and unconfirmed
  entries; `orange venue download doaj` stores the DOAJ list (CC BY-SA 4.0; doaj.org and its file store
  doaj-live-journal-csv.s3.amazonaws.com); your contact e-mail goes only to OpenAlex's polite pool;
  `orange venue facts QUERY` shows OpenAlex facts (publisher, OA, APC, h-index; only the name / ISSN is
  sent). Downloads are refused in demo mode and when the project's literature access is `off`
  (`venues.offline`), and never block the server while parsing. **Data quality is visible**: profile
  fields past their expiry date are marked "⚠ data may be outdated" (CLI, point card, web,
  `orange doctor` count), CI and the nightly job list expired fields without failing
  (`python -m orange_core.venues.expiry --github`), and non-CS / Chinese-language targets say
  "≈ low-confidence estimate" (also on verdicts stored before the flag existed). **Profiles are versioned
  and verified**: every profile has `schema_version` with a JSON Schema in
  `schemas/venues/profile.schema.json`, and the built-in profiles load only when they match
  `content/kb-venues/SHA256SUMS.json` (checked in CI; `orange doctor` names a modified file). **Every
  venue verdict keeps a judgment record**: the scope check, each simulated reviewer's verdict with
  strengths, weaknesses and what is missing, why the level was capped, the weighted composite (a score,
  never a probability), the ranks the reviewers saw and the evaluation basis, plus non-blocking format and
  policy notes; shown in `venue-fit.md`, `orange point show --json` and the web venue-fit matrix. Older
  verdicts load unchanged. en + zh-CN.

- **Work on a selected point until it is done** (§5.2 state machine): `start_work` (selected → in progress,
  stage planning or `--stage`), `advance_stage` (forward freely, back only with a reason) and `complete`, in
  REST (`POST …/points/{pid}/{start_work|advance_stage|complete}`), the CLI (`orange point start | stage |
  complete`, plus `point pause | resume`) and the web point page (stage dialog; **Mark completed** asks
  first, like the CLI, because a completed point never returns to a work stage). The board shows the stage
  on every card and row in progress. en + zh-CN; user guides 8.1.
- **Purge an archived point for good** (§5.2): `POST …/points/{pid}/purge {confirm: true}` (204; without the
  confirmation 422 `point.purge_not_confirmed`, a point that is not archived 409), `orange point purge`
  (asks; `--yes`), and a confirmation dialog on the web point page. The folder and the row go; the event
  log keeps the history (`point.purged`).
- **Re-score with the current rubric, cost first** (§5.3, §5.20): new job kind `rescore` — literature,
  novelty screen and judge panel again for points scored under an older `RUBRIC_VERSION`, nothing else.
  `POST …/points:rescore {ids?, dry_run?, budget?}` returns the points, the skipped ones with the reason
  and the estimate (median of this project's earlier calls per role, else catalog prices; per point and
  total; a role with no model routed leaves the estimate unknown instead of failing) on `dry_run`, and
  starts the job otherwise. `orange point rescore [ids] [--budget] [--yes]` shows
  the estimate and asks; the web board shows a notice and a **Re-score** dialog with the estimate when
  points use an older rubric. `RUBRIC_VERSION` is now tied to the judge prompts' `rubric_version` (a test
  keeps them in step), and verification no longer reuses old-rubric scores.
- **Settle scores the judges disagree on** (§5.3): `POST …/points/{pid}/scores/{dimension}/review {note,
  value?}` keeps the mean or sets a value, with a note shown as "reviewed by you" (event
  `point.score_reviewed`; the judges' scores stay in `critique.md`; a later scoring replaces the review).
  `orange point review-score P0007 C --note … [--value 4.5]` and a review dialog on the web score row. A
  refused review says why (no score yet, an older rubric, or the judges agree) in the web and the CLI.
  Until it is settled the point cannot be recommended; it is still ranked by the judges' mean.
- **Stale when what a verification depended on changes** (§5.1, §5.2): changing the target venue ids,
  `venues.save_threshold`, `venues.systems`, `budget.per_point_verify` or any `mve.*` setting (web, CLI,
  `orange venue target …`, or a hand edit) flags the points with a verification result `stale`, with the
  reason "the target venues changed" / "the project settings changed". The server now takes in hand
  edits of `orange.toml` by itself on the next request (a broken file keeps the last valid settings and is
  logged once); `orange config reload` does it at once and lists the changed settings and stale points.
- **Literature watch** (§5.2 stale on new literature): each exploration first re-checks up to
  `[explore] literature_watch_points` (default 3) verified / selected / in-progress points not checked in
  `literature_watch_days` (30) days against newly published work; a collision flags the point `stale`
  ("a colliding new paper appeared"; event `point.literature_checked`) and the exploration's findings name
  the paper. A lookup that got no answer at all (every source of every query failed: offline,
  rate-limited, blocked) is not recorded as a check, so the point is looked at again next time.
- **A point's own budget pauses only that point** (§5.6): when `budget.per_point_verify` runs out, the job
  pauses the point (‖ on the board; the point page and `point show` say why) and carries on with the
  others. Resuming it while the budget is used up is refused (`budget.point_exhausted`);
  `orange budget raise <amount> --point P0012` (and `POST …/budget/raise {scope: point}`) lifts the pause
  (`resumed_points`); the point page says so, and that the point is then verified again (changing
  `budget.per_point_verify` in Settings does not resume it).
- **`verify_mode = "auto"` really verifies your points** (§5.2): a point you add is queued and, when no
  exploration is running, the server starts one verification job for the points added together.
- **Scores per target everywhere** (§5.4): the composite under each configured target's weights in
  `orange point show` (new Score column, targets not assessed yet included), `venue-fit.md` and the web
  venue matrix.
- **Web batch verify with a depth** (§5.20): tick points on the board's list, pick quick / standard / deep
  and **Verify**: every point is queued (refusals are listed per point), then one verification job takes
  them, or a running exploration does. The ▾ beside a point's **Verify** button picks the depth for that
  point. Batch **Archive** now asks first.

- **Per-provider rate limits shared by every workspace** (§5.5 machine-level scheduling;
  `docs/dev/MODEL-RUNTIME.md` §2): every model request — background jobs of all open projects, the web
  chat, embedding batches — takes a slot of its provider's process-wide limiter
  (`orange_runtime.limits`). New provider settings `max_concurrent` (default 8 requests in flight) and
  `requests_per_minute` (rolling window, default none): `orange config set --app
  providers.deepseek.max_concurrent 4` or `PATCH /config`; the next call uses them, no restart, and
  `orange provider list --json` / `GET /providers` report the effective values. Waiters are served in
  order, across threads and event loops, cancellation-safe; the wait counts toward the call's time
  limit and a wait over 2 s is logged. Changing a limit never rebuilds an SDK client.
- **Chat turns are charged to the budget ledger** (§5.9, §5.20): every model request of the web chat
  writes a `budget.charged` (role `orchestrator`, stage `chat`, the conversation's `conversation_id`,
  the pinned snapshot, tokens incl. cache, runtime or catalog price), checked against the project
  budget before it is sent. A used-up budget refuses the turn before any model is contacted (402
  `budget.exceeded`; 423 for a read-only workspace) or ends a running turn with `RUN_ERROR`
  `budget.exceeded`; a stream cut off by the client is charged with what it consumed. The chat's
  instructions are now the versioned prompt `content/prompts/orchestrator/chat.md`
  (`orchestrator.chat@1`, overridable per project / user like every prompt). The budget summary and
  `orange budget report` show a `chat` stage.
- **Call parameters in the ledger** (§5.20): `budget.charged` also records `params` (temperature,
  max_output_tokens, max_requests, timeout_s, output_language, fallback models, allow_needs_input,
  tool names; unset values left out), `cached` and, for chat, `conversation_id`. Older entries keep
  their shape.
- **LLM request cache with record / replay** (D5 constraint 5, §5.1 `.orange-cache/llm`, §5.14 item 3;
  `orange_core.llm_cache`, `docs/dev/MODEL-RUNTIME.md` §4): a SHA-256 request key over everything that
  shapes an answer (prompt reference, instructions, user prompt, output schema, model and fallbacks,
  tools, language and generation limits — not who pays, idempotency keys or timeouts), modes
  `record` / `replay` (a miss is `runtime.cache_miss`, nothing is sent) / `reuse` (development savings;
  calls with side-effect tools always run). **Off by default**: a developer turns it on for a server
  with `ORANGE_LLM_CACHE=record|replay|reuse` (optional `ORANGE_LLM_CACHE_DIR`); the server then warns
  at start-up and `orange doctor` shows an `llm_cache` warning. Cached answers enter the ledger with
  `cached: true` at zero cost. Evals: `evals/run.py … --runtime real --record-llm` records each set's
  answers and routing (no prompt text, no keys) to `evals/fixtures/llm/<set>/`, and `--runtime replay`
  replays them offline with the LLM gates enforced (a request the recording lacks fails its unit; a
  set without recordings is skipped). No recordings are committed yet (they need real provider keys),
  so the PR gate still runs the demo runtime (`docs/dev/CI.md`).
- **Model per role for a single job** (§5.7 "应用默认 → 项目 → 单次任务"; M1a node 1): every job kind
  takes a `models` parameter (`{role: "provider:model", judge: [...]}`) applied on top of the project
  and app routing for that job only (sub-roles fall back to their base role, fallbacks stay as
  configured). `orange explore start`, `orange point verify`, `orange direction scan`, `orange paper
  write` and `orange paper review` take `--model/-m ROLE=PROVIDER:MODEL` (repeatable; `judge=a:x,b:y,c:z`
  for the panel); REST: `params.models` of `POST /jobs` and `models` on `/points:verify`,
  `/direction/scan`, `/papers/{id}/write` and `/papers/{id}/review`; the web board's exploration and
  writing start dialogs and the paper self-check form have an optional "Models for this job" field.
  Overrides the routing refuses — unknown or non-chat role, a remote model in a local-only project, a
  judge panel under 3 models or of one family, a reviewer of the writer's family — are refused before
  the job exists (422), so nothing is spent. `orange point verify --model` says so when a running
  exploration verifies the points with its own models. en + zh-CN; user guides §4.1, §4.2, §10, §16.

- **Moving, upgrading and rolling back workspaces** (§5.1, §5.2.1, §5.16, §5.19, §7, §8 Q17;
  `docs/dev/WORKSPACE.md`, user guides 11 and 16.1–16.4). In en and zh-CN:
  - **Import.** `orange import ARCHIVE [FOLDER]` restores an `orange export` archive on another computer.
    The archive is treated as untrusted: every entry is checked before anything is written (absolute
    paths, `..`, links, special files, duplicate or colliding names, nested repositories), with size,
    entry-count and compression-ratio limits (`--max-size`, default 20 GB) and a free-space check. Files
    are unpacked into a temporary folder that is renamed into place at the end. The target must be new or
    empty, so an import never overwrites anything. A refused entry is explained in words in both
    languages (for example "a symbolic link"), not with an internal code.
    - The workspace keeps its ID unless this computer already knows it; then it gets a new one, so the
      original and the copy can be open side by side (`--new-id` forces one).
    - Jobs that were still running become failed with "needs restart" and are listed.
    - An older format is migrated during the import; a newer one is refused.
    - Version history from `export --include-git` is kept, with its git configuration reset to the
      repository format only, and hooks and alternates removed. `--no-git` leaves it out.
    - The history folder must be named exactly `.git`. Other spellings that a case-insensitive disk or
      git treats as the same folder (`.GIT`, `.git.`, `git~1`, names with invisible characters …) are
      refused, also nested ones. An `.orange-cache/` folder in an archive is skipped.
  - **Migrations.** `orange migrate` uses a forward-only framework (`orange_core.migrations`). It backs up
    first (an export archive in the cache's `backups/` folder), runs the steps on a copy, refuses a step
    that touches the event log, verifies the copy with strict reducers, then installs the changed files
    with `orange.toml` last. `--dry-run` runs everything on the copy only; `--all` handles every registered
    workspace and reports missing folders.
    - Opening an older workspace now fails with `workspace.needs_migration`, which names
      `orange migrate`; `orange doctor` reports it.
    - CI opens and migrates every release's frozen sample workspace and compares the projection with what
      that release computed. The first sample is `v0.1.0`; `scripts/make_sample_workspace.py` makes the
      next one.
    - `orange self update` and the installer now say to run `orange migrate --all` after an upgrade (it
      backs up each workspace first); the JSON output of `self update` has `migrate_command`.
  - **Cache on this computer.** `orange cache show` and `orange cache move [--back]` move the rebuildable
    `.orange-cache/` to `~/.orange/workspaces/<workspace ID>/` and back. Orange still finds the cache when
    the drive is mounted under another name, and a copy of the workspace keeps its own cache. API:
    `GET/POST /workspaces/{ws}/cache[/move]`.
  - **External drives.** Besides sync folders and network shares, workspaces on external or removable
    drives are now detected (macOS `diskutil`, Linux sysfs, otherwise a guess from the mount).
    - The open/init response and the summary carry `storage_warnings`, `cache_location` and
      `schema_version`.
    - The web UI shows an amber banner on every workspace page, with **Keep Orange's cache on this
      computer**. The banner can be hidden for the session.
    - Opening a workspace in the web UI also warns.
    - `orange doctor` adds a `cache` check.
  - **Version history and rollback.** A new **Version history** page in the web UI lists the versions
    Orange saved automatically, newest first, with localized descriptions. Git, commit IDs and authors are
    hidden while `[git] hide_in_gui` is on. **Roll back to this version** opens a preview (changed files,
    blockers such as running jobs) before you confirm. In the CLI: `orange history` and
    `orange rollback VERSION [--yes]`. API: `GET /workspaces/{ws}/history[/{version}]` and
    `POST …/history/{version}/rollback {confirm: true}`. A rollback:
    1. saves the current state first, so it can be undone;
    2. restores the files (not the event log, not git-ignored files);
    3. appends `workspace.rolled_back`. The log stays append-only, and the projection voids later events,
       except for the ID counters and the budget. IDs are never reused, and money spent stays spent.
       What was voided can be done again: an idempotency key that only voided events used is free again,
       so answering a reopened question again takes effect (budget ledger keys stay used).
    4. marks jobs that were running at that version as needing a restart.

    A rollback is refused while a job runs or a chat answer is being written, and is recorded as an event.
    It holds the snapshot lock from its first snapshot to its last, so an automatic snapshot that was
    already queued cannot save the restored files with the event log of before the rollback.
  - **Server maintenance.** A cache move or a rollback briefly closes the workspace in the server:
    - other requests get `workspace.busy` (503);
    - the operation is refused while a job is active or starting (`workspace.jobs_active`, which now
      names the job IDs) and while a chat answer is still being written (`workspace.chat_active`: the chat
      keeps writing its conversation into the cache folder it started with);
    - SSE streams end and the web reconnects;
    - the workspace reopens afterwards, also after a failure.

- **Optional components** (§5.16, D8, D10; `docs/dev/COMPONENTS.md`, user guides 1.2): `orange component
  list | status [--check] | install [--accept-license] [--no-follow] | cancel | remove` (and
  `/api/components…`) installs, on request only, the local embedding and reranking models
  (Qwen3-Embedding-0.6B, Qwen3-Reranker-0.6B), MinerU 4.2.3, GROBID 0.9.1 and the TeX Live Docker image.
  Each uv component gets its own environment under `~/.orange/runtime/components/<id>/` with hash-locked
  packages (`content/components/locks/`; each lock's header records the component, its pins, Python,
  the cutoff and the SHA-256 of the body, and `scripts/lock_components.py --check` fails on drift or a
  hand edit), revision-pinned model files of which only the pinned ones are downloaded and every one
  (weights, configs, tokenizer, prompts, chat template) must match its SHA-256 (a changed, missing or
  extra file fails the install), and a self-test; Docker images are pinned (GROBID by digest). Installs use
  the `[mirrors]` settings (PyPI, Python, Hugging Face / ModelScope with fallback), show progress, can be
  cancelled (Ctrl-C) and keep verified model files for a retry; failures report the step and the log
  tail (redacted, credentials in mirror URLs included). `remove` refuses while this or another Orange
  process installs the component and holds the install lock while it removes. Afterwards the local
  models and MinerU run offline: a clean environment without keys or proxy, telemetry off, and a
  no-network sandbox where the OS has one (macOS `sandbox-exec`, Linux `unshare -rn`); GROBID listens on
  127.0.0.1 only, with consolidation (Crossref) off, though Docker leaves the container network access
  (the install plan says so). MinerU's licence
  (`LicenseRef-MinerU-Open-Source-License`) must be accepted explicitly and is recorded. `orange doctor`
  has an "Optional components" row; `[components]` settings `pdf_parser`, `pdf_metadata`, `device`
  (`cpu` also keeps MinerU off the GPU through `MINERU_DEVICE_MODE` and co.), `worker_idle_s`. en + zh-CN.
- **Local models as the `local` provider** (D8): `local:qwen3-embedding-0.6b` (1024 dimensions,
  Matryoshka truncation) and `local:qwen3-reranker-0.6b` appear in `orange model list` / `GET /models`
  with their install state and can be routed to the `embedder` and `reranker` roles; `local` is a
  reserved provider id (a `[providers.local]` configured earlier gets an `orange doctor` warning,
  `reserved_provider`, and a log line at server start, with a hint to add it again under another id).
  The reranker loads with sentence-transformers' own `LogitScore` configuration of the pinned revision;
  its score is P("yes"). `orange_runtime.embeddings.build_embedder` / `build_reranker` build them (or a
  provider's embedder) for the role wiring; the knowledge base itself does not use them yet and still
  searches by keywords.
- **Tier-1 PDF parsing in the knowledge base** (D8): with MinerU installed, the knowledge base reads PDFs
  with layout analysis (reading order, formulas as LaTeX, tables, scanned pages) and falls back to the
  built-in reader per file; the index records which reader read each PDF, re-reads when that changes,
  and does not retry a file MinerU could not read until it changes or MinerU is installed again. When
  MinerU itself fails (it cannot start, is being reinstalled, or crashes on several files in a row) no
  file is marked: the built-in reader is used, PDFs MinerU already read keep their text, and MinerU is
  tried again after ten minutes (a circuit breaker; a worker that cannot start is started once, not per
  PDF). With GROBID installed, PDFs without a usable title of their own (none, or a placeholder such as
  "Microsoft Word - draft.docx") get GROBID's; GROBID is only asked then. `[components] pdf_parser =
  "pypdf"` keeps the built-in reader.
- `errors.papers.tex_not_found` now points to `orange component install texlive`.
- Known limitations: the first index update after installing MinerU re-reads every PDF and can take a
  while (about 1.6 s per page on an Apple M4); the knowledge base does not use the local embedding and
  reranking models yet; GROBID provides titles only (authors and references are not used yet); when
  MinerU crashes on every file, the first two files of that sync are marked before the breaker trips.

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
  Fandol fonts, `texlive-bibtex-extra` for `gbt7714`, `texlive-fonts-recommended` (ZapfDingbats for hyperref under XeTeX) and `unicode-data` (for luaotfload); the .deb files are cached, and a cached file is used only when its SHA256 is the one in that day's signed archive index, because the mirror's speed varies from 36 s to over 40 min for the 415 MB), checks that every program and
  template file is there, runs only the tests that compile and then `evals/run.py provenance --runtime
  demo --offline`, whose papers must all be built and read from their PDFs. Tests that compile are
  marked `@pytest.mark.needs_tex` (skipped without TeX) or `@pytest.mark.uses_tex` (also run without
  it) — `orange_core.testing_tex`, loaded by the root `conftest.py`; all 57 cases that start TeX in the
  fast suite are marked. With `ORANGE_REQUIRE_TEX=1` (that job) a TeX test cannot pass by not running:
  missing programs fail it, any other skip of it is a failure, and a test module skipped as a whole is
  a collection error. The job has not run on GitHub yet (nothing pushed), and it was not tried in an
  Ubuntu container (Docker not running on the development Mac).

### Changed

- **What the self-check sends.** When the PDF prints the authors, the reviewers now read a copy that Orange builds on your computer without them, so that names, addresses and affiliations
  cannot reach a model in whatever way a template prints them, also when you wrote them into the template yourself. This takes a few seconds more per round and no money; the reviewers do not see the acknowledgements. In your own
  text a line with a name from `paper.toml` is left out as before, now also with the mark of a footnote behind the name; other spellings are not found. The writing job sends a section that already has text as it stands.
- **Small repairs.** The form for a chart or table from the ledger offers metric names that work also for runs with several seeds or splits. When every check of a paper
  passes and it still cannot be marked ready to submit, the page and the command line say what comes first (confirm the outline, build once more). Every list of venues
  has a link to your own profiles.
- An exported project no longer holds the template files in the build folders of its papers; the PDF is still there.
- **Ready to submit** has a new row, "Format of the venue". Too many pages stop the paper from being marked. "Not
  compared" does not, and is not shown as passed.
- **A new template or page limit no longer makes a finished self-check outdated**, when you set it this way, nor does a change in
  the files of an official template, for the final version say. A new venue still does.
- **A paper whose template is missing or damaged** says what is wrong, and opens also when it was ready to submit before. A template
  also counts as damaged when a file that its `template.toml` lists is not there. A writing job or self-check is then refused
  before it costs anything. Changed files of a template ask for a new build; the next build moves a paper
  that was ready to submit back to "revising".
- An older Orange cannot read a `paper.toml` with a page limit, a short title or a choice about the author names, a venue profile that says what its limit counts or
  whether reviewers see the names, or a template that names its venues.
- Three small changes in the PDF: a section that ends with a displayed formula no longer has an empty line after it,
  text that ran on from one section file into the next is now two paragraphs, and the last line of a section, when it is
  nearly full, has slightly wider word spaces. Papers that were ready to submit stay so.
- On the page of a paper and in the form of a venue profile, what you typed stays when Orange cannot refresh the page or your login ends
  meanwhile. When `paper.toml` was changed elsewhere while the dialog of the format was open, saving changes only what you
  chose in the dialog.
- Recording experiment evidence: a point keeps one record. The dialog and the preview on the command line now name the
  record that will be replaced (metric, comparison, strength), and the preview says whether the point will count as
  verified by experiment, and if not, what is missing.
- When the two sides of a comparison look like a fraction and a percentage (0.93 and 90.2), Orange says so. It is a hint; no
  number is changed.
- **After this update, run `orange server stop` once** if Orange is still running; the next command or `orange web` starts the
  new version. A command line or an open page that meets an Orange server from before this version says so, and how to
  restart it; `orange doctor` and `orange server status` say it too. The address of the web page changes once after this update,
  so open the page again with `orange web`.
- `orange point evidence`: when the point or its plan changed after the preview, nothing is recorded and Orange asks you
  to look again. A run imported in between does not stop it; the recorded evidence then names that run as not used.
- Runs imported for a research point with a locked plan, without an experiment or a title, go into the experiment of
  the plan.
- Orange takes the same port again when it is restarted, so an open page finds it again. Only when another program has
  taken the port does the address change; then copy unsaved text into the new page.
- When the login in the browser has ended (after 12 hours, or because Orange was restarted), what you were writing stays
  in the page: sign in again with `orange web` and go on where you were. Signing out first saves an unsaved experiment
  plan, or asks.
- The import, the lists of runs and the page of a run name the folder that the run was imported from. In the lists this is
  so for runs imported from now on.
- The import dialog names the experiment that a run went into.
- Printed pages are always light, also when the browser shows Orange in dark colours, and leave out the navigation.
- Deleting a research point for good deletes its experiment plan too; experiments and runs stay. The question before
  it now says so.
- Importing results now says when the start time in `run.json` has no time zone (it is read as UTC), has no minutes, is
  before the year 2000 (Python's `time.perf_counter()` is no date), or when a time is later than the import, which
  usually means a local time written with a `Z`.
- **Orange is open source under Apache-2.0, and its repository is public.** The five wheels carry the license, and
  `packaging/verify_wheels.py` checks it. Installing from git needs no GitHub login (`--source git+https://…`); the
  installer and the user guides no longer speak of a private repository. No release has been published yet.
- **Reasoning checks no longer need every reviewer to say yes.** Reviewers of different model families list defects as
  fatal or fixable, and Orange decides from the list. A flaw is fatal only if it cannot be repaired without changing
  the claim, and it needs a proof: a counterexample, a derivation, or a sentence found word for word in a listed work.
  Another model family then checks it. Confirmed means rejected; not settled means inconclusive; otherwise the point
  goes on to the venue assessment, and the remaining defects become its to-do list. A point that passes says "No fatal
  flaw found by reasoning; still to fix: n", not "Verified (reasoning)". This adds at most two short model calls per
  pass (three at `deep`). Open items alone never trigger the automatic revision.
  Known limits: a pass means only that no fatal flaw was found. In a retest of 8 real points against blind ratings by
  another strong model, all 4 points rated worthwhile passed (none did before), but of the 4 rated not worthwhile only
  1 was stopped, 2 passed because the reviewers missed the flaw or could not prove it, and 1 stayed open. The sample is
  small and no person rated it. The same defect in other words is listed twice; prior work can be quoted only from the
  title and the first 400 characters of the abstract; with a panel of two families, the family that wrote the card may
  have to give the second opinion. A prompt `judge.reasoning_verify` that a project overrides is no longer used.
- **Reviewers and second opinions get ten minutes** instead of five: long answers were cut off and lost, and may have
  been charged all the same.
- **A check counts only for the text it judged.** If the problem, hypothesis, method, claimed contribution, datasets
  or validation plan changes afterwards, by you or by a revision and at whatever moment, the point is marked "Card
  changed, not checked again yet", can be verified again, and is not packed as verified for a paper, even after you
  selected it. Going back to the checked text makes the result count again and removes the mark.
- Points checked under the earlier rule keep their verdict and label, with the note "Checked under the earlier rule";
  they can be verified again on request and are never rechecked automatically.
- `orange point show` names the reasons why a point needs re-checking (`~`).
- When the venue starts to forbid AI text during a self-check, the check goes on reviewing but revises and fixes
  nothing more; the writing job also re-checks the rule before it saves a compile fix.
- The paper page and list show the settings of `paper.toml` as it is now, without recording them. Paper and provider
  data are loaded again on navigation and when the window gets focus.
- **Long automatic citekeys are shorter.** The family name and the title word of a citekey are cut to 40 characters
  each, so a very long title can no longer produce a key that verification and removal refuse. Existing keys are kept.
- **`orange provider price` without `--currency` keeps the currency of the stored price** (before, it went back to USD).
- **A paper whose `venue` has no readable profile is not written, revised or marked ready to submit** until the profile
  is imported or `venue` is changed: its policy on AI-written text would be unknown.
- **Data-use notes of the built-in model providers were read on the vendors' own pages** (2026-12-27) instead of
  "Not checked": Kimi, Model Studio, Zhipu, MiniMax, Volcengine Ark, SiliconFlow, OpenRouter, xAI and Mistral, each with
  the page and a quote. "Checked, but the policy does not say" and "used on the free tier, not when you pay" (Google)
  are labels of their own. The notes are for information only and do not hold for relays.
- **A literature service whose key is optional says so** ("No key (optional)") instead of a green "Configured", and
  Semantic Scholar tells you when it is on but not among the project's sources.
- A refuted hypothesis (E = 0) now rejects a point for every evidence kind. A verdict that stops at "borderline" for
  want of an experiment says so and what to do.
- **A refused CCF download is no longer hidden**: the CLI, the web and `orange init --download-ccf` say that the
  official list was NOT used (`ccf_official_unavailable`, cause `refused`/`other`) and give the two steps to get it;
  with no open data either, the download fails with 502 `venues.ccf_site_refused`. `GET /venues/imports` returns
  `official_pages` for the browser step.
- **An official CCF list replaces the open entries of its edition** (their ISSNs are merged, unmatched entries stay
  `unconfirmed`), and a failed download never overwrites a stored official list (`ccf_official_kept`). Loading the list again keeps the ISSNs already stored, even without network.
- **The contract hash is no longer required**: a run is complete without it; the hash is still accepted (also as
  `contract_hash`), stored and shown when recorded. Missing-provenance lists written by older versions are corrected
  when read, so lists, run pages and packages agree; the event log and `run.json` files are never rewritten.
- **The unused `budget.contract_approval_over` setting left the web form**: it is still accepted in existing
  `orange.toml` files, and the stored value survives a save.
- **Orange says plainly that it does not run experiments**: messages, the settings page and both user guides no
  longer promise experiment execution "in a later version"; the unused experiment roles are described as not used, so
  you do not configure models for them. The `standard` depth says that it equals `quick`, and that experimental
  evidence comes from results you import.
- Docs and command help: the examples use `dashscope:deepseek-v4.1-flash` instead of `deepseek:deepseek-v4-pro`, and
  say that DeepSeek's own API calls the same model `deepseek-flash`. The CI configuration examples no longer use the
  retired `deepseek-v4-flash`.
- Reproduction packages are now exported as a stream instead of being assembled in memory: large
  run logs, code snapshots and figures are written one at a time, so memory use no longer grows
  with the package size. The output is byte-for-byte the same as before (zip and folder), and the
  never-overwrite, atomic-finish and cleanup guarantees are unchanged; a file that changes during
  an export is refused rather than producing a package whose checksums no longer match.

- **The TeX Live Docker image is pinned by digest**: `orange component install texlive` and the Docker
  paper build now use `texlive/texlive:TL2025-historic@sha256:3d914d7a…` (the 2026-12-01 build, which the
  Docker TeX CI passed with and which met the 7-day rule), instead of a tag that Docker Hub rebuilds now
  and then; `ORANGE_TEX_DOCKER_IMAGE` still overrides it. An image installed earlier from the tag shows
  as outdated: reinstall it (`orange component install texlive`) to get the pinned build.

- **The web explains read-only workspaces instead of letting every click fail**: a banner at the top of
  each workspace page says why the workspace is read-only (its project file or its event log was written
  by a newer Orange) and what to do — run `orange self update`, or open the workspace with the newer
  Orange — and every control that would change the workspace is disabled with that reason as its
  tooltip. Reading, filtering, downloads and machine-wide settings (providers, API keys, app defaults)
  keep working. The workspace summary and list return `read_only_reason` (`schema`, `events` or null).
  en + zh-CN.

- **A visual polish pass over the web app**, in English and Chinese, light and dark: the venue-fit,
  ledger-number and other wide tables fit their cards (the last column is no longer cut off) or scroll
  inside them; Settings has a sticky section index on wide screens that follows where you are; the
  research-points board shows where it scrolls (edge fades, a position bar); badges and banners are
  calmer in dark mode and muted text has more contrast; short Chinese table headers stay on one line.
  Nothing a button does changed.

- **The retrieval language is derived from the workspace language** (§5.13 "检索语言";
  `docs/dev/LITERATURE.md`, `docs/dev/EXPLORE-PIPELINE.md`): no new setting —
  `orange_core.literature.language.retrieval_languages` derives it from the workspace language and the
  enabled sources. Every built-in source indexes English, so queries to OpenAlex, Crossref, arXiv,
  Europe PMC, OpenReview, dblp … go out in **English even in a zh-CN workspace**: the query-writing
  model call is told to use the field's established English terms (not a word-by-word translation),
  and the mechanical query builder drops CJK terms (keeping English terms embedded in Chinese text,
  and falling back to all terms rather than searching nothing). A future Chinese-searched source adds
  `zh-CN` only when the workspace works in Chinese. The privacy rule is unchanged (every sent term is
  still a substring of the input); the job's settings step records `retrieval_language`, older runs
  replay unchanged, and `search_literature` asks agents for English keywords.
- **zh-CN terminology unified**: agent is now **智能体** and API key **API 密钥** everywhere — the web,
  CLI and server messages share the one catalog tree (`content/locales/zh-CN/`); 代理 remains only in
  its network-proxy and surrogate-model senses.

- **Honest verification-depth hints; the GPU-hour field is removed** (§5.2, §5.5 after the 2026-11-28
  decision; `docs/dev/EXPLORE-PIPELINE.md` §3, user guide 7): the depth hints now say what the depths really
  do — quick = a wider literature scan, novelty re-check and reasoning verification by two judge-panel
  families, venue assessment until one target meets the save rule; standard = the same for now (Orange
  cannot run experiments yet, so it verifies by reasoning and records `mve_fallback_reasoning`); deep = a
  third family verifies the reasoning and every target gets a venue assessment with extra judge models (no
  seeds, no ablations). The web exploration dialog's GPU-hour field is gone (nothing read
  `ExploreParams.gpu_hours`); `orange explore start --gpu-hours` is hidden but still accepted for old
  scripts, and its help says it is not used yet. The server keeps accepting the parameter. en + zh-CN.
- **The judge always uses its panel** (§5.7): `resolve_all` now reports the configured `[models.panels]`
  entry for a panel role even when a single `roles.judge` value is set; the single value is ignored (no code
  path used it) and reported as `models.warning.panel_role_model_ignored`, with a **Remove** button in the
  web. The unset hints for panel roles point to Settings → Model routing or `orange model panel …` instead
  of a `config.toml` line. `orange config set --app models.panels.judge '[…]'` still works as an alternative.

- **A workspace written by a newer Orange opens read-only** (§5.19): not only a newer
  `orange.toml` `schema_version` but also a newer event-log envelope `v` switches the workspace to read-only
  (`Workspace.read_only_reason` `schema`/`events`), on open and live while it is open. `orange doctor`
  (CLI and server) reports it (`doctor.events_newer` / `doctor.schema_newer`) and tells the user to upgrade;
  `orange import` refuses an archive whose log is newer (`import.newer_events`) and `orange migrate` refuses
  such a workspace. `write_kb_lock` never downgrades a newer `kb.lock.json`. The web mocks emit events typed
  against the generated contract.

- **The installer puts Orange into `~/.orange/runtime/env` and checks every package's hash** (§5.15,
  §5.16, §7; `packaging/README.md` §2.3 and §3, user guide 1): a release now carries `requirements.txt`
  (every third-party package of `uv.lock` with its sha256) and its own `install.sh`, and
  `packaging/install.sh` installs them with `uv pip sync --require-hashes` into a relocatable environment,
  the Orange wheels by path with their sha256, with the uv-managed Python in `runtime/python`. Before,
  `uv tool install` pinned versions but ignored hashes, so a mirror or a damaged cache could have handed
  over a different file; now every file must match, also through `--mirror cn`. A new version is built in
  `runtime/env.new` and replaces the old environment only once it runs; after that switch no later step
  (removing the old environment, the link, the record) can fail the installer any more, it only prints a
  note. `orange` is linked into
  `~/.local/bin` (or `ORANGE_BIN_DIR` / `XDG_BIN_HOME`); an existing installation is left alone without
  `--force`, which also moves an old uv-tool installation over. Uninstall: delete `~/.orange/runtime` and
  the `orange` link.
- **Installing without a published release** (§5.16; `packaging/README.md` §1.2, READMEs): no Orange
  release has been published yet. When the default GitHub release cannot be downloaded, `install.sh`
  now says so and names the alternatives (this checkout, a fresh clone, or release files with
  `--source`) instead of a bare download error; `--source git+ssh://…[@ref]` clones and builds like a
  checkout. Once a release is published, `curl -LsSf
  https://github.com/BennettL569/Orange-agent/releases/latest/download/install.sh | sh` installs it.
- **npm packages follow the 7-day rule too** (§5.16; `docs/dev/CI.md` §4): `web/pnpm-workspace.yaml`
  sets `minimumReleaseAge: 10080`, which pnpm checks on every frozen install. The new
  `scripts/check_release_age.py` (in `ci.yml` and `scripts/check_all.sh`) fails when the rule is not
  configured: pnpm's setting, uv's `exclude-newer` at least 7 days old, `uv.lock` resolved with it (every
  upload time before the cutoff) and the optional components' locks.
- `orange self update` no longer just prints the installer command; the install test
  (`packaging/install_test.sh`, `install-test.yml`) checks the new layout and runs `orange self check`,
  `orange self update --dry-run` and `orange self backup` against a local release list.
  `packaging/measure_install.py` measures `runtime/env` (`--env`; `--tool-env` still works).

- **`orange doctor` reports the TeX engine paper builds will really use** (D10, §5.16; `docs/dev/WRITING.md`
  §6): the `tex` check now uses the build's own discovery (`PATH` plus `/Library/TeX/texbin` and
  `/usr/local/texlive/<year>/bin/*`, so a MacTeX installation outside the server's `PATH` is found) and says
  which engine each template program gets — TeX Live (with version), or the TeX Live Docker image (daemon
  answering, image present, its digest) — with a hint when nothing can build (install TeX Live, or `orange
  component install texlive` when Docker answers but the image is missing). New rows: biber installed but
  not starting (Chinese papers then use the `gbt7714` BibTeX style), and Tectonic found but refused (it
  records no inputs; builds stay refused).
- **CI compiles the biber path and the Docker engine** (`docs/dev/CI.md` §2): the `tex` job installs
  `biber`, checks biblatex and biblatex-gb7714-2015 are present and runs a new test that builds a Chinese
  paper with biber and GB/T 7714-2015, next to a test that makes biber count as broken and compiles the
  `gbt7714` BibTeX fallback (what users without a working biber get); a biber that is installed but does not
  start counts as missing for the test markers, so local runs on the development Mac skip cleanly. New
  workflow `.github/workflows/tex-docker.yml` (weekly, manual, and on changes to the build code or
  templates) pulls the default TeX Live image itself — Orange never pulls — and runs the new
  `needs_docker_tex` tests (`ORANGE_REQUIRE_DOCKER_TEX=1`: both templates build in the image, the digest is
  recorded, two builds give the same PDF) and writes the image's digest and creation date to the job
  summary. The default image tag `texlive/texlive:TL2025-historic` is documented as not frozen (Docker Hub
  rebuilds it; every build records the digest; `ORANGE_TEX_DOCKER_IMAGE=…@sha256:…` pins bytes and is used
  unchanged); pinning the default by digest (plan D10's "pinned image") stays open until a digest that
  passed `tex-docker.yml` is 7 days old (`docs/dev/COMPONENTS.md` §8).

- **"Send crash reports" became "Record crash reports on this computer"** (§5.18; user guide 12.1): the
  setting (`telemetry.crash_reports`, off by default) used to be saved but did nothing. When on, an
  unhandled server error, an internal job failure or an unexpected CLI error writes a small local report —
  error types, code locations and versions only, never prompts, points, papers, literature, messages or
  paths. Nothing is ever sent (the data-flow report shows them as "Stays on this computer"); `orange privacy
  crash-reports list|show|clear` and web Settings → Privacy let you read or delete them and attach one to a
  bug report yourself. Telemetry stays at zero.

- **pydantic-ai-slim 2.78.0 / pydantic-ai-harness 0.78.0** (monthly paired upgrade, D2 / §5.16;
  `docs/dev/CI.md` §4, `docs/dev/api-notes/`): from 2.71.0 / 0.71.0 (`pydantic-graph` follows), with the
  `exclude-newer` cutoff moved from 2026-11-20 to **2026-12-03T00:00:00Z** in the root `pyproject.toml`
  and the optional components' definitions (`orange_core.components.definitions.EXCLUDE_NEWER`).
  `uv.lock` changed only these three packages (plus pydantic-ai-slim's new `truststore` requirement,
  already locked); `dbos` stays 3.6.0 and the licence report is unchanged apart from the three versions.
  The optional-component hash locks were regenerated with the new cutoff (26 pins changed and 1 added in
  `mineru.txt` — `kernels` 0.19.1, Apache-2.0 — and 12 changed in each Qwen3 lock). Installed optional
  components (MinerU, Qwen3 embedding / reranker) therefore show as `outdated` in `orange component list`
  and `orange doctor` until reinstalled (`orange component install <id>`, which moves their environment to
  the new pins); they keep working meanwhile. Error handling follows pydantic-ai's new error types, so a
  background job step no longer retries a model call that cannot succeed: a request the provider or
  pydantic-ai rejects (also before sending: a model whose profile cannot serve Orange's output tool,
  GPT-5.4 / 5.6 with tools and reasoning), a response that does not match the provider's API, and exhausted
  credits — even when the provider sends them as an HTTP 429 (OpenAI `insufficient_quota`, Moonshot,
  Z.ai) — are now `ModelUnavailable` with `details.transient = false`. An empty provider response is
  `ModelUnavailable` (retryable) with or without fallback models, also in the chat
  (`runtime.model_unavailable` instead of `runtime.output_invalid`), and a model that cannot do tool
  output now hands the call to the next fallback model instead of failing it. Stored chats load in both
  directions (rollback-safe). Upstream behaviour you may notice: a request to a deprecated model (e.g.
  `claude-sonnet-4-5`, `gemini-2.5-pro`, `gpt-5.1`, `o3`) prints a `DeprecatedModelWarning` on the
  server; settings a Claude / Gemini model rejects are dropped with a warning instead of sent; an
  Anthropic output tool cut off by `max_tokens` fails at once (`runtime.output_invalid`) instead of being
  retried; and every request to a **gpt-oss** model, on every OpenAI-compatible host (Ollama, LM Studio,
  SiliconFlow, vLLM, OpenRouter), now starts with an extra system message of about 130 words explaining
  `<system>` blocks, and any later system prompt is sent as a `<system>` block inside a user turn (more
  input tokens; the sent prompt is no longer exactly the prompt template). Orange keeps this upstream
  default, which upstream added because gpt-oss follows its system prompt more reliably with it
  (`docs/dev/api-notes/pydantic-ai-core.md` describes the opt-out).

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

- A results file that cannot be read (for example, missing permissions) is now named as the cause, instead of "internal
  error".
- One damaged line in the results file (`results/ledger.jsonl`) no longer hides all results: it is skipped, as other
  unusable lines are.
- `orange run import` says when `run.json` cannot be read. Before, the command line only listed everything as missing.
- After going back to an earlier state of the project, a new run, or an assumption Orange makes, no longer gets a number that was already
  used.
- **A copy of a project never writes into the original.** The ID stays with the folder on Orange's list; a copy is
  refused with a message that names both folders and what to do. `--workspace` never works on another project than the
  one you name. Known limit: while the folder on the list cannot be found (a drive that is not connected), a copy takes
  its place.
- **Orange never deletes chats when it moves a cache or changes an ID, and says where they are.** `orange cache show`
  and `orange doctor` name chats of the project, or of a copy, that are in another cache. Known limit: when the cache
  was moved to this computer, a copy opened while the original is away gets its chats; the guide (16.6) says how to get
  them back.
- **Jobs run in a copy you keep, in a backup put back in place, and after a resume that was interrupted.** `orange
  import` withdraws the open questions of the jobs it marks as failed, and a folder exchanged while Orange is running is
  noticed.
- When the server from before an update is still running, commands that need the server say so and how to stop it,
  instead of failing halfway.
- Clearer messages for a folder that cannot be read; `orange doctor` names the project and no longer stops at
  an ID that is not valid; a new project name counts at once.
- **Settings → Verification and questions saves only what you changed there.** It also wrote back the other options as
  they were when the page was opened, and undid what had been changed elsewhere meanwhile.
- A typed archive reason, and the titles and hypotheses of research points, are cleaned (line breaks, tags) before they
  go into a prompt.
- Dialogs in the web UI: Escape while a Chinese input method is still composing no longer closes the dialog and throws
  away what you typed (checked with simulated input only). Tab stays inside a dialog while its content loads.
- The settings page of the web console stays fast with thousands of models.
- A `~` in the note of a citation (`[@key, Sec.~3]`) is a space that does not break, in the PDF and in Word; it was
  printed.
- `orange point show` shows terminal control characters in model or web text as escapes instead of sending them to the
  terminal.
- The writing package's warning about a point marked for re-checking no longer names a wrong cause; the card lists the
  reasons.
- **Moved, replaced and unreadable project folders.** A project moved while the server held it open is no longer
  written to at its old path (with a job or chat answer still active, opening the new folder is refused and says what
  to do). When another project now sits at that path, it is no longer served as the old one and no longer receives its
  events: the old entry shows "folder missing" and the project there opens as itself. A folder that cannot be read is
  listed as missing instead of breaking the list. Neither an open web page nor knowledge indexing re-creates a deleted
  or moved folder.
- **Old data is no longer shown as current.** A failed background reload no longer replaces the paper page, paper
  list, provider list or model list when the server did not answer or failed (5xx): the data stays, marked as not
  current, and typed outline text is kept. When the request is refused (for example the paper no longer exists, or
  `paper.toml` is invalid), the error or "not checked" is shown instead, and a paper cannot be marked ready to submit
  from old checks.
- An outline change request for a venue that forbids AI text, or whose profile cannot be read, is refused at once
  instead of failing the job.
- An empty `[disclosure]` table, or an inline one, no longer makes recording `ai_text_rewritten_on` outdate a
  self-check.
- The list of self-check rounds says "revised" only when a section was revised.
- A changed model price shows as soon as the model list answers, without waiting for the provider list; a cleared
  price shows "Updating price…" instead of the old amount.
- **A venue's ban on AI-written text is no longer lost or passed over.** It used to vanish when the venue's profile file
  was missing. A paper is not ready to submit while the venue forbids AI-written text and Orange's ledger shows
  model-written sections; after rewriting them yourself, record the date as `[disclosure] ai_text_rewritten_on` in
  `paper.toml` (your own declaration, which Orange cannot check; a date in the future does not count).
- **The venue's policy is checked again while a writing job runs.** A ban or a missing venue profile that appears while
  the job waits for the outline refuses the confirmation (the question stays open); one that appears later stops the
  job before the next section, and what was written stays.
- **Changing the target venues now makes a version**, with the rewritten venue-fit files in it, and edits of
  `paper.toml` are named in the timeline.
- **Local-only mode refuses an assessment before a job exists**; reference verification no longer says that data is sent
  when none is; a resumed self-check reports accepted items and earlier rounds truthfully; a submittable paper says that
  it must be reopened before the next self-check.
- **Smaller faults**: Version history translates the reference and dataset entries, very long titles and keys wrap, the
  venue-fit table fits a phone screen, and `orange doctor` names the faulty fields of a project's venue profile.
- **The weekly upstream canary no longer shows green when it never ran.** A job that GitHub did not start (no
  runner, billing) was hidden by `continue-on-error`; a second job now fails the run unless the canary got to
  its report.
- **Embedding and reranking requests count towards the budget.** They were not recorded, so a project cost more than
  Orange showed. Every request to a remote service is now checked against price and budget first and charged to the
  job, point or chat that caused it; indexing appears as "Knowledge base" in `orange budget --by stage`. Models on this
  computer and on your own server stay free. Without a price, or when the budget is used up, search and indexing go on
  by keywords, say why, and add the missing vectors within minutes of the fix; a running job pauses at its limit.
  Vectors that were paid for are kept when a later request fails, so a retry buys only the missing ones.
- **Cancelling a verification job no longer leaves its points stuck in "queued".** Each unfinished point returns to the
  status, scores and "needs re-checking" mark it had before, whether the job was running, pending, paused by a budget
  limit, abandoned after a crash or cancelled by an older version. Points that Orange queued itself, or that another
  live job or an exploration will verify, stay queued. A cancel now takes effect between the paid stages of a point;
  after the last paid call its verdict is kept.
- **Citations in Chinese text.** The check for invented citations ran on through `）`, `；`, `，` and the text after
  them: it deleted sentences from scan reports and reviews, called retrieved papers unverified and dropped evidence
  that cited them. A work key now ends where it ends, also with parentheses in its DOI, and a retrieved paper is
  recognised however the model writes it (`arXiv:2607.00768v2`).
- **The field scan of a direction written in Chinese asks for English search terms** even when the text contains a few
  English words. It used to search with those words alone (data-set and tool names) and found nothing about the topic.
- Texts in Chinese, Japanese and Korean are asked for with “ ” quotes: a straight quote ended the JSON string early and
  the rest of the sentence was lost.
- **Novelty checks of cards written in Chinese find the right papers.** The papers are in English, so only the stray Latin
  words of the card ("filtration", "EF", "ORACLE") could match them, and works of other fields came first. Such a card is
  now searched and ranked by its own English search queries. Novelty scores given to Chinese cards before this
  change are not reliable: verify the point again.
- **A revision never overwrites what you changed meanwhile.** If the card was edited while the reviewers or the explorer
  ran, Orange keeps your text and the first verdict and says so. A revision that fails on demand keeps the stored
  verdict and its reasons.
- **A revision with missing fields is asked for again at once.** In a real run a plain quotation mark ended a text early,
  the fields after it were lost, and the paid revision was thrown away. The model is now told what is missing.
- **A revised card no longer tells its next reviewers that it was revised.** Some cards said "the reviewer pointed out" or
  "the original card", although the second review is meant to be independent of the first.
- **A resumed verification job skips the points it had finished**, instead of verifying, revising and charging them again.
- **Reviewers get the works a card cites.** A work named in the card but not returned by the search of that verification
  was missing from the reviewers' list, so they called it unverified and failed the point. A key that no service knows
  still counts as unverified.
- **A verification updates the closest works on the card.** The card kept the works of the first search, also after the
  card had been revised. Works the user gave or chose are not replaced.
- **A research point that fails the reasoning verification is revised once and checked again.** In the first real run
  the reviewers' objections were specific and mostly repairable, but the point just ended rejected. Now an explorer
  revises the card by the objections (or says why the idea cannot be saved), and the revised card goes through literature,
  novelty, scoring and reasoning review from the start; the reviewers are not told that it is a revision. Points you
  added, and cards whose text you edited, are never rewritten on their own. The earlier text, the objections and the answers stay on the point. Setting:
  `[points] revise_after_review`; for points that already failed: `orange point verify P0001 --revise`.
- **Literature requests that keep being answered "too many requests" (HTTP 429) get a rest** of 2 minutes, doubled up
  to 15, per service and kind of request: OpenAlex lookups by id go on while its keyword search rests. Any other
  answer breaks the streak, and a good answer still in flight ends the rest.
- **A resumed exploration continues the interrupted round** instead of running, and paying for, the explorers, the
  novelty screen and the judges again. This holds after a budget pause, a pause by you and an interruption; only a round
  stopped before its ideas were recorded starts over. Ideas that all judges had scored are kept when the budget ends.
- **Cancelling an exploration takes effect between its paid stages**, not only once the round has scored its ideas.
- **A model call that timed out is not repeated unchanged.** The retry has twice the time and starts with the role's
  next fallback model.
- `orange model routing` no longer calls a relay's own models unknown, and prints equal notes once.
- `critique.md` prints a judge's reason once instead of under each of the five scores, and reasons are cut later.
- **Relay usage counts against the budgets.** Relay models used to be recorded at 0, so no limit applied. They are now
  charged at the vendor's price times the multiplier, or at the price you entered, and a configured remote model or
  fallback without a known price is refused before any token is spent (`budget.price_unknown`).
- **Costs that were missing from the ledger**: calls that failed after using tokens are charged, usage a service does
  not report is estimated from the text and marked as such, and each model of a fallback chain has its own price.
- An entered price also applies when an alias resolves to an exact snapshot; Anthropic-compatible relays get the key in
  both common headers; Gemini models are listed under the IDs that calls use.
- **CCF list: names, short names and matches.** Names that end with their publisher are no longer cut ("Journal of the
  ACM", "Proceedings of the IEEE", NAACL), words printed in two pieces are joined (ICSOC), and an abbreviation is
  found with or without its spaces (PACMPL). A short name that two venues share (FSE, CC, SEC, WWW) no longer gives one
  the other's tier or ISSN, and a CSV without a type column also matches conferences. A refused download that brings
  only CORE ranks keeps the stored official list's report.

- **Chinese titles and names in an English paper build.** An English pdfLaTeX paper whose title, authors,
  keywords, sections or cited references contain Chinese (CJK) characters now loads CJKutf8 with the Arphic fonts
  (simplified `gbsn`, falling back per character to traditional `bsmi`) and prints them; Chinese in headings is set in
  normal weight. In formulas, use `\text{…}` for Chinese and `\todo` markers switch to text mode automatically.
  An English paper that prints no CJK characters is unchanged, also when a label or a link target has some. DOIs and
  web addresses in the references are percent-encoded; Chinese in a printed address (`\url`, `\path|…|`) is refused.
- **A character no font can print fails the build.** Every `Missing character` line (and LaTeX's Unicode /
  no-glyph / font-plane errors) is now a `missing_character` error naming the character and its place, instead of a
  silent gap in the PDF — in all engines and languages, Chinese papers included. Missing CJK TeX files stop the build
  before TeX runs (`cjk_support_missing`), and `MKTEXTFM=0` keeps kpathsea from writing into the user's TeX tree.
  Section text cannot redefine or bypass the commands that print a CJK character or report a lost one.
- CCF list: a conference is no longer matched to a journal with the same dblp short key (e.g. WWW), which reported
  false tier differences; a malformed PDF is refused instead of crashing the import.
- The stage badge on the Skills settings page now shows the stage name in your language (for
  example "Stage: Verification" / "阶段：验证") instead of the raw code; a stage Orange does not
  know still shows its code.
- Listing past conversations no longer reads the full message history of every untitled
  conversation: the shown title is derived once and remembered, so the conversation list stays
  fast as your chats grow. Existing conversations keep exactly the titles they showed before,
  including after renaming or clearing a title.

- **A reproduction package is no longer written into a read-only workspace**: exporting to the default
  `results/repro/` is refused there, as the writing package already was; exporting to a folder outside
  the workspace still works.

- **Exporting a workspace with its history no longer fails when git cleans up meanwhile**: git's
  background maintenance creates and removes lock and temporary files inside `.git` while
  `orange export --include-git` walks it; lock files in `.git` are now left out, and a file that is gone
  by the time it would be written is skipped instead of failing the export.

- **Dialogs render through a portal**: `Dialog` mounts on `document.body` (`createPortal`), so an
  ancestor's overflow, `contain: paint` or stacking context can no longer clip the overlay or put it
  behind other content; the focus trap, Escape and focus return are unchanged.
- **Chat errors are rendered by code**: a failed chat run looks up `errors.<code>` in the catalogs and
  shows it in the UI language (the server's own message is only a fallback, then a generic "this run
  failed"), instead of the server's raw text; conversation and budget refusals
  (`chat.conversation_active`, `jobs.budget_exhausted`) go through the same localized error mapping.
  en + zh-CN.
- **Ranking-import warnings carry params**: each warning is now `{code, row, params}` (plus a
  `message` for older clients), so the web renders `venues.import.<code>` with its params in the UI
  language — a skipped row, a bad ISSN, a new CCF edition — with the server's message only as a
  fallback; the server localizes that message for the workspace locale and the CLI prints it.
  en + zh-CN.

- **Paper operations respect a read-only workspace** (`docs/dev/WRITING.md`, user guides 16.4): regenerating
  paper values, building a paper and exporting a writing pack into the workspace are refused when the workspace
  is read-only (for example one written by a newer Orange). The citation check still runs but no longer rewrites
  `library.bib` (`bib_written: false` in its result). Before, these wrote files even though the workspace was
  read-only.

- **Write-job receipt on machines without TeX** (`docs/dev/WRITING.md`, user guides 14): the "build attempted"
  criterion now counts only a build this job recorded (a build from before the job no longer counts), and reads
  "not applicable — no TeX installed" when no TeX engine was found, instead of failing the receipt. The web job panel
  and `orange` show the reason.
- **Docker TeX builds with biber** (`docs/dev/WRITING.md`, `docs/dev/CI.md`): the build sandbox now mounts `/tmp` as
  an executable tmpfs (`rw,exec,nosuid,nodev`, 256 MB) with `TMPDIR=/tmp`, so biber can unpack its libraries; every
  other sandbox flag is unchanged. A failed build now reports the last lines of the engine's output, and the
  `tex-docker` workflow uploads the build folders when it fails.

- **The external-review upload never follows a planted link and cleans up stale copies** (§5.17;
  `docs/dev/WRITING.md` part 3 §6): the temporary folder chain
  (`<home>/reviews/external/.incoming/<random>/`) is checked for links *before* anything is created and each
  missing level is made `0700` (the file `0600`, `O_CREAT | O_EXCL | O_NOFOLLOW`); a link at `reviews` or
  `reviews/external` is refused (`papers.file_link`) with nothing created at its target. Copies older than
  six hours (a crashed review) are removed before a new upload — links and files unlinked, real folders
  removed, never following links — so someone else's manuscript does not stay on disk; a younger entry (a
  review still running) is kept. The upload is still deleted after the review, also on refusal or failure.
- **Per-item blocker acceptance and the start dialog's data** (§5.12; `docs/dev/WRITING.md` part 4): the
  self-check acceptance lists each open blocker with a tick box (all ticked by default) and sends only the
  ticked ids; **Start a paper** has a collapsed "Experiments and runs this paper uses" part (the for-paper
  runs of the chosen points and experiments are used, an unmarked run only when ticked, a void run never).

- **API usage units** (§5.9): the APIs page showed OpenAlex's request count against its daily *credit*
  limit ("12/100000"). It now shows requests as requests and OpenAlex's credits used / left / limit
  separately; a daily limit is shown only where a service publishes a daily request limit (Unpaywall).
  The OpenAlex test request sends its key in the `Authorization` header instead of the URL.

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

### Security

- **Hidden text is removed from PDFs before they enter the knowledge base** (§5.17 item 7): ingestion
  now uses the review stage's visible-text extractor (moved to `orange_core.pdftext.visible`;
  `orange_core.papers.visible` re-exports it), so white, tiny, off-page, clipped or covered text cannot
  slip instructions to the agents. Files that had some are reported (`hidden_text_removed`, column
  "Hidden text" of `orange kb status`); PDFs indexed by an earlier version are read again once (the
  first refresh after the upgrade can take a while for a large library). PDFs over 64 MB or 2000 pages
  are no longer indexed (`too_large` / `too_many_pages`).
- **The briefing never follows symbolic links** (§5.17 item 6): an `ORANGE.md`, `AGENTS.md` or
  `~/.orange/memory` note that is a link, or resolves outside its folder, is skipped, so a cloned
  repository cannot make the agents read a file outside the project and send it to the model provider.

- Orange's own git calls (automatic snapshots, history, rollback) run with `core.fsmonitor=false` in
  addition to disabled hooks. A repository's configuration can no longer make git run programs.
- `orange import` refuses archives whose history folder is spelled other than `.git` (for example
  `.GIT`). On a case-insensitive disk such a folder is the workspace's repository, but it escaped the
  reset of the git configuration (and `--no-git`), so the snapshot after the import could run a filter
  program from the archive.

### Known limitations

- Official templates: archives that somebody changed on purpose were looked at when the import was built and reviewed; a
  separate check of the finished feature was not done, so add only files from the venue's own site. Small faults that are known: with MNRAS the note on the corresponding author needs keywords, and `[t]`
  behind `\begin{figure}` is printed; ACM's journals print two commas behind an affiliation in the contact line; Elsevier's
  `cas` prints an empty "ORCID(s):".
- No public release or tag exists, so the installer's default source and the default release list answer
  404 until the owner publishes one; `release.yml` and the install test's update step have not run on
  GitHub yet.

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
