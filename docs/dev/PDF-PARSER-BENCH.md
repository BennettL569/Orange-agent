# PDF parser comparison (M0 P2-10, plan D8)

Status: run on 10 open-access arXiv papers; parsers last run on 2026-11-29 under the strict network
sandbox, scored with the revised metrics (see "Revision"). The plan asks for the user's own 10 papers;
the harness takes any folder of PDFs (user guide §13.1), so that run is still open (see "Open").

## Decision

* **Tier 0 (built in): keep pypdf.** No change to `orange_core.kb.ingest`. The four tier-0 paths are
  equal on text: F1 97.5–97.8, recall 99.0–99.2, recall of the prose without formulas 99.7–99.8.
  pypdf is ahead on what separates them: display equations (96.3 % found vs 93.7 % for pypdfium2 and
  79.3 % for pdfminer.six) and table rows (94.4 vs 88.9 vs 3.2). pypdf maps the glyphs of the Computer
  Modern Type 1 math fonts to Unicode (ε, ∑, ≃) where PDFium returns the fonts' raw codes (`\x0f`, `X`,
  `'`), and PDFium splits sub- and superscripts onto lines of their own. pypdf has its own failure,
  though: on one paper (1908.10407) it returns the text of embedded figures in a shifted encoding
  (`KLGGHQ` for "hidden", control characters for digits and spaces), which PDFium decodes correctly.
  pypdfium2 is ten times faster (0.002 vs 0.022 s/page), but that does not decide it: 0.02 s/page is
  small next to embedding the text. pypdf parses in pure Python (PDFium is a large C++ engine), and it
  is already in the lock. pdfminer.six is out: it loses table rows (3 % of rows kept on one line),
  emits `(cid:N)` glyph codes (2.7 % garbage), reads in a worse order (92.4 vs 94.6), and it is the
  slowest of the three.
* **Tier 1 (optional component): MinerU, `basic` tier, as the plan's D8 already says; Docling (MIT)
  as the alternative.** MinerU found every display equation of the corpus, as LaTeX (100 % ≥ 80, mean
  score 99.4). It has the best text F1 (98.9) and precision (98.4): page headers, the arXiv stamp and
  the text drawn inside figures are left out. It costs 1.6 s/page on an M4 (MPS), 6 465 MB peak
  RSS, and 1.2 GB of environment plus 0.85 GB of models. Its table recognition sometimes merges or swaps
  cells of wide tables (table rows 83.9 vs 94.8 for Docling). Docling's default pipeline replaces every
  formula with `<!-- formula-not-decoded -->` (0.1 % of equations found), which also costs it the words
  inside formulas (recall 97.1). With the CodeFormula model it matches MinerU on formulas (100 % on the
  VAE paper), but at 75.3 s/page on this machine, so it ran on that one paper only. Docling is the
  choice when tables matter more than formulas, or when MinerU's extra license terms are a problem.
  MinerU's `standard` tier (adds a 1.2B VLM) gains nothing on text (F1 98.9 for both tiers) and a little
  on table rows (86.6 vs 83.9), at 3.7 s/page and 1.2 GB more models: an option for a GPU machine, not
  the default.
* **Integrated (2026-12-04) as the optional component `mineru`** (`orange component install mineru`,
  `docs/dev/COMPONENTS.md`): MinerU 4.2.3, `basic` tier, called through `mineru.parser.MinerUParser` in
  its own environment and worker process, offline and in the network sandbox, with the three rules
  below. The knowledge base uses it automatically once installed (`[components] pdf_parser = "auto"`)
  and falls back to the built-in reader per file.
* **When Orange integrates MinerU (M2), the component must**
  1. call the parser SDK (`mineru.parser.MinerUParser`) or `mineru-kit parse`, not the `mineru` CLI or
     server. Those go through "Doclib", whose telemetry to `mineru.net` is **on by default** in MinerU 4
     (`mineru/cli/telemetry.py`: "Doclib telemetry is enabled by default");
  2. set `MINERU_TELEMETRY_DISABLED=1`, `HF_HUB_DISABLE_TELEMETRY=1` and `DO_NOT_TRACK=1`;
  3. run offline after the model download (`MINERU_MODEL_SOURCE=local`, `HF_HUB_OFFLINE=1`).
  Every run below ran inside the no-network sandbox (`--no-network`: macOS `sandbox-exec` denying all
  outbound IP traffic, connections to localhost included, and no proxy), and all of them completed.
  So the parsers need no network once their models are on disk, and any attempt to send was blocked.

GROBID (optional in D8, for bibliographic metadata and references) was not run: it needs Docker or
a Java build of the service, and the Docker daemon is not running on this machine.

## Corpus

Ten arXiv papers with their LaTeX sources, ids in [`pdf-bench/papers.toml`](pdf-bench/papers.toml)
(versions pinned so that the PDF and the source belong together). Five CS / AI papers, including
math-heavy ML; five computational engineering / physics papers (mechanics, CFD, materials). 217 pages
in all. The first CS / AI choice, Adam (1412.6980), was replaced by the VAE paper (1312.6114): Adam's
arXiv "source" only wraps the PDF with `\includepdf`. The harness now rejects such a source.

| Paper | Group | Pages | Layout | Reference tokens | Display equations | Tables (rows) |
|---|---|---|---|---|---|---|
| 1312.6114v11 VAE | cs-ai | 14 | NeurIPS-style, one column | 5 386 | 48 | 0 |
| 1512.03385v1 ResNet | cs-ai | 12 | CVPR, two columns | 7 705 | 2 | 20 (109) |
| 1706.03762v7 Transformer | cs-ai | 15 | NeurIPS, one column | 5 228 | 7 | 4 (53) |
| 2006.11239v2 DDPM | cs-ai | 25 | NeurIPS, one column | 6 969 | 26 | 4 (45) |
| 2106.09685v2 LoRA | cs-ai | 26 | ICLR, one column | 10 523 | 6 | 18 (236) |
| 2003.02751v2 PINN solid mechanics | eng | 24 | Elsevier preprint | 6 752 | 17 | 1 (6) |
| 1908.10407v2 deep energy method | eng | 51 | Elsevier preprint | 12 468 | 108 | 2 (9) |
| 2102.01010v1 ML-accelerated CFD | eng | 13 | PNAS-style | 7 235 | 5 | 1 (6) |
| 1710.10324v3 CGCNN | eng | 15 | APS / REVTeX, two columns | 5 142 | 21 | 6 (75) |
| 1707.09571v2 Deep Potential MD | eng | 22 | APS / REVTeX, two columns | 5 235 | 29 | 4 (24) |

The Transformer source has no `.bbl` file, so its reference lacks the bibliography. Every parser loses
about the same precision on that paper.

## Method

Everything is in [`scripts/bench_pdf_parsers.py`](../../scripts/bench_pdf_parsers.py) (module
docstring: exact definitions); its tests are `packages/orange-core/tests/kb/test_pdf_bench_script.py`.

* **Isolation.** Each parser runs in a child process of its own interpreter: tier 0 in a small uv venv,
  Orange's path in the workspace venv, MinerU and Docling in their own uv environments outside the
  repository (pinned, installed with the workspace's `exclude-newer` cutoff, never in `uv.lock`). The
  child gets a clean environment with telemetry switches off.
* **Reference.** The LaTeX source turned into plain text: main file, `\input`s, macros expanded, `.bbl`
  in place of `\bibliography`; display equations and `tabular` cells collected on the side.
* **Math as text.** A formula is linearised the way a PDF text layer prints it: symbols as Unicode,
  structure dropped, atoms written next to each other joined (`p_\theta(x_t)` → `pθ(xt)`), a space only
  where TeX prints one (function names, `\quad`, fraction parts, cells). The same code linearises the
  reference and the LaTeX that MinerU and Docling emit, so a correct formula gives the same words in
  both. About 4 % of the reference tokens come from formulas (0.1–7.5 % per paper).
* **Normalisation.** NFKC, case folding, accents stripped; the glyph variants of a text layer unified
  first (spacing accents as in `na¨ıve` or `Poincar´e`, dotless `ı`, U+2206 for `\Delta`); Markdown and
  HTML markup removed; line-end hyphens joined.
* **Metrics.** Text recall / precision / F1 on normalised word tokens (bag of words). **Prose recall**:
  recall of the reference without its formulas, which separates text recovery from math handling.
  Reading order: the longest increasing subsequence of the word trigrams that are unique in both
  texts, over their number. Math: each display-equation line, canonicalised, fuzzy-matched
  (`rapidfuzz.partial_ratio`) against the whole output; "found" = score ≥ 80. The **control** columns
  match the same equations against another paper's output by the same parser: the chance level of the
  metric (0 % found, score 34–37 for every parser). The metric is structure-blind: `x^2`, `x_2` and
  `x2` are the same. Table cells: share of cells found anywhere. Table rows: share of rows whose cells
  appear in order on one output line. Boilerplate: repeated header / footer lines, page numbers and
  the arXiv stamp. Garbage: `(cid:N)`, U+FFFD, private-use / control characters, letter runs ≥ 25 (lost
  spaces), letter-spaced runs; measured on the rendered text (a formula's LaTeX source is not garbage).
* **Cost.** Seconds per page (sum of per-document times / pages; start-up = import + model load + a
  warm-up page, reported apart), peak RSS of the child (`wait4`), install size (tier 0: the
  distribution's files and those of the distributions it requires; tier 1: the whole environment,
  plus the models downloaded for it).
* **External parsers.** `--command NAME='program {pdf} {out}'` plugs in any other parser, including
  one that runs on a server (GROBID, a MinerU service on a GPU machine). The PDF then leaves the
  computer, and only the local process is timed. Not used for the results below.
* Single run, M4 (10 cores, 16 GB), macOS 27.2, Python 3.12. MinerU ran on MPS (its log: "torch
  accelerator"); Docling ran with its default accelerator setting.

## Results

Macro averages over the papers (%; `docling-formula` covers only the VAE paper, see below). All
runs ran with `--offline --no-network`.

| Parser | Tier | Text F1 | Recall | Prose recall | Precision | Reading order | Math ≥80 | Math score | Control ≥80 / score | Table cells | Table rows | Boilerplate % | Garbage % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| orange (pypdf + sanitise + fold) | 0 | 97.5 | 99.1 | 99.7 | 95.9 | 94.6 | 96.8 | 96.40 | 0.0 / 37.1 | 99.1 | 97.2¹ | 0.12 | 0.05 |
| pdfminer | 0 | 97.8 | 99.0 | 99.7 | 96.5 | 92.4 | 79.3 | 88.64 | 0.0 / 37.0 | 96.9 | 3.2 | 0.12 | 2.70 |
| pypdf | 0 | 97.5 | 99.2 | 99.8 | 95.8 | 94.6 | 96.3 | 96.26 | 0.0 / 37.1 | 99.0 | 94.4 | 0.21 | 0.27 |
| pypdfium2 | 0 | 97.6 | 99.0 | 99.8 | 96.3 | 94.6 | 93.7 | 93.28 | 0.0 / 36.8 | 98.5 | 88.9 | 0.19 | 0.22 |
| docling | 1 | 97.7 | 97.1 | 99.4 | 98.3 | 94.4 | 0.1 | 46.18 | 0.0 / 34.4 | 99.1 | 94.8 | 0.05 | 0.00 |
| docling-formula (VAE only) | 1 | 98.6 | 99.3 | 99.4 | 98.0 | 94.3 | 100.0 | 99.70 | – | – | – | 0.00 | 0.00 |
| mineru-basic | 1 | 98.9 | 99.4 | 99.7 | 98.4 | 94.9 | 100.0 | 99.44 | 0.0 / 36.9 | 96.9 | 83.9 | 0.05 | 0.03 |
| mineru-standard | 1 | 98.9 | 99.3 | 99.6 | 98.4 | 94.9 | 100.0 | 99.44 | 0.0 / 36.9 | 96.3 | 86.6 | 0.05 | 0.02 |

¹ inflated by line folding, see Observations.

| Parser | Version | Papers | s/page | Start-up s | Peak RSS MB | Install MB | Models MB² | License |
|---|---|---|---|---|---|---|---|---|
| orange | 0.1.0 | 10/10 | 0.023 | 0.06 | 205 | – (pypdf) | – | Apache-2.0 |
| pdfminer | 20260107 | 10/10 | 0.046 | 0.02 | 89 | 20.6 (with charset-normalizer, cryptography, cffi, pycparser) | – | MIT |
| pypdf | 7.1.1 | 10/10 | 0.022 | 0.02 | 183 | 1.7 | – | BSD-3-Clause |
| pypdfium2 | 5.15.2 | 10/10 | 0.002 | 0.02 | 111 | 7.8 | – | Apache-2.0 OR BSD-3-Clause; PDFium BSD-3-Clause with permissive bundled code (FreeType FTL, ICU, HarfBuzz, libjpeg-turbo, OpenJPEG, lcms2, libpng, libtiff, abseil …) |
| docling | 2.151.1 | 10/10 | 0.328 | 3.09 | 4 258 | 1 099 | 670 | MIT (models: Apache-2.0 / CDLA-Permissive-2.0) |
| docling-formula | 2.151.1 | 1 (VAE) | 75.3 | 6.07 | 3 608 | 1 099 | 1 281 | MIT |
| mineru-basic | 4.2.3 | 10/10 | 1.609 | 4.64 | 6 465 | 1 212 | 854 | Apache-2.0 + extra terms³ |
| mineru-standard | 4.2.3 | 10/10 | 3.694 | 6.27 | 6 293 | 1 212 | 2 038 | Apache-2.0 + extra terms³ |

² Models needed by that configuration (`du -m`; the harness's own "models" column counts every model
in the component's folder). ³ "MinerU Open Source License": a separate commercial licence above 100 M
monthly active users or USD 20 M monthly revenue; online services built on MinerU must say so; the
licence ends automatically if either term is broken. Install MB: tier 0 = the distribution's files and
those of its required dependencies; tier 1 = the whole environment (PyTorch, ONNX Runtime,
transformers …). A licence scan of both tier-1 environments (package metadata and licence files)
found no GPL / AGPL package. Model weights: Docling's layout models are Apache-2.0, TableFormer and
CodeFormula CDLA-Permissive-2.0 (their model cards); MinerU 4's basic tier uses PaddlePaddle-derived
models (PP-DocLayoutV2, PP-FormulaNet, PP-OCRv6, SLANet), whose licences were not checked one by one.

Text F1 per paper (%):

| Paper | Group | Pages | orange | pdfminer | pypdf | pypdfium2 | docling | docling-formula | mineru-basic | mineru-standard |
|---|---|---|---|---|---|---|---|---|---|---|
| 1312.6114v11 | cs-ai | 14 | 98.5 | 98.4 | 98.5 | 98.1 | 96.8 | 98.6 | 99.1 | 99.1 |
| 1512.03385v1 | cs-ai | 12 | 98.3 | 98.3 | 98.5 | 98.5 | 99.3 | – | 99.6 | 99.6 |
| 1706.03762v7 | cs-ai | 15 | 96.9 | 98.7 | 97.0 | 97.1 | 98.8 | – | 99.4 | 99.4 |
| 1707.09571v2 | eng | 22 | 96.9 | 96.2 | 96.9 | 96.6 | 97.1 | – | 98.0 | 98.1 |
| 1710.10324v3 | eng | 15 | 97.7 | 97.9 | 97.7 | 98.2 | 98.3 | – | 99.2 | 99.2 |
| 1908.10407v2 | eng | 51 | 96.9 | 98.0 | 96.0 | 96.2 | 96.3 | – | 98.9 | 98.9 |
| 2003.02751v2 | eng | 24 | 98.8 | 98.8 | 98.9 | 98.8 | 98.2 | – | 99.5 | 99.5 |
| 2006.11239v2 | cs-ai | 25 | 96.6 | 96.5 | 96.6 | 98.3 | 96.5 | – | 98.8 | 98.6 |
| 2102.01010v1 | eng | 13 | 97.4 | 97.7 | 97.5 | 97.4 | 99.2 | – | 99.2 | 99.3 |
| 2106.09685v2 | cs-ai | 26 | 96.9 | 97.1 | 97.0 | 96.9 | 96.3 | – | 97.0 | 96.9 |

Per group (text F1 / display equations found ≥ 80, %):

| Parser | Text F1 CS/AI | Text F1 eng | Equations CS/AI | Equations eng |
|---|---|---|---|---|
| orange | 97.4 | 97.5 | 96.2 | 97.3 |
| pdfminer | 97.8 | 97.7 | 81.2 | 77.5 |
| pypdf | 97.5 | 97.4 | 96.2 | 96.3 |
| pypdfium2 | 97.8 | 97.5 | 94.3 | 93.0 |
| docling | 97.6 | 97.8 | 0.0 | 0.2 |
| mineru-basic | 98.8 | 99.0 | 100.0 | 100.0 |
| mineru-standard | 98.7 | 99.0 | 100.0 | 100.0 |

All parsers on the VAE paper (14 pages, 48 display-equation lines; it has no tables):

| Parser | Text F1 | Reading order | Math ≥80 | Math score | Garbage % | s/page |
|---|---|---|---|---|---|---|
| orange | 98.5 | 94.4 | 97.9 | 97.7 | 0.00 | 0.014 |
| pdfminer | 98.4 | 94.3 | 91.7 | 91.5 | 4.11 | 0.028 |
| pypdf | 98.5 | 94.4 | 97.9 | 97.7 | 0.01 | 0.013 |
| pypdfium2 | 98.1 | 94.4 | 95.8 | 93.6 | 0.31 | 0.002 |
| docling | 96.8 | 94.3 | 0.0 | 55.7 | 0.00 | 0.177 |
| docling-formula | 98.6 | 94.3 | 100.0 | 99.7 | 0.00 | 75.3 |
| mineru-basic | 99.1 | 94.3 | 100.0 | 99.9 | 0.03 | 2.618 |
| mineru-standard | 99.1 | 94.3 | 100.0 | 99.9 | 0.02 | 4.420 |

## Observations

* **Where the text differences come from.** Recall is 99.0–99.4 for every parser that keeps formulas,
  and prose recall 99.4–99.8 for all of them: every parser finds nearly every word. The F1 differences
  are precision, that is text the source does not have: words drawn inside figures (axis labels,
  legends, embedded plots), page headers and the arXiv stamp. MinerU and Docling leave figure text out.
* **pypdf vs pypdfium2.** Same words, same order. PDFium is 10× faster (0.002 vs 0.022 s/page) and
  needs less memory (111 vs 183 MB peak over all ten papers). Its weaknesses are the math-font
  mapping described above (control characters on the VAE paper: 89 for PDFium, 0 for pypdf; CGCNN
  420 vs 0) and line breaks around sub- and superscripts (`O(n\n2\n· d)`). The line breaks cost table
  rows (88.9 vs 94.4); Orange's line folding would hide them. PDFium also marks a line-end hyphen with
  U+0002 and drops the line break, so a consumer has to join such words itself. pypdf's weakness is
  fonts without a usable Unicode map in embedded figures: 1 578 control characters on 1908.10407 (126
  for PDFium) plus shifted words (`1HXURQV SHU KLGGHQ OD\HU` for "Neurons per hidden layer"). The
  garbage metric counts the control characters, not the shifted words. Side check, not part of the
  harness: with every PDF cut to 95 % of its bytes, PDFium still extracted text from 5 of 10 files,
  while pypdf and pdfminer.six raised on all 10. At 50 % and 80 %, all three failed on every file
  (arXiv PDFs keep their objects in compressed streams).
* **Orange's own path** (`orange`: pypdf + `sanitize_text` + line folding) has the lowest garbage of all
  text extractors (0.05 %): sanitising removes the control and private-use characters pypdf emits. Its
  table-row score is inflated, because folding joins a whole table into one line (all cells then appear
  "in order"), so read that column only for unfolded outputs.
* **pdfminer.six** extracts table columns one after another (rows lost), maps unknown glyphs to
  `(cid:N)`, and reads the arXiv stamp as a column of single characters.
* **Docling** gives clean Markdown with structured tables (best table rows of the tier-1 parsers) and
  no boilerplate, but drops all formulas unless the CodeFormula model runs. It peaks at 4 258 MB.
* **MinerU** emits LaTeX for every formula and HTML tables. It also embeds images as base64 data URIs
  in the Markdown (the harness strips them before measuring). Once it wrote a raw form feed into the
  text, which the harness counts as garbage. Its peak memory (6 465 MB basic, 6 293 MB standard) is
  the highest, which is a lot on a 16 GB laptop. The `standard` tier adds the MinerU2.5 VLM (1.2B, GGUF via llama.cpp): the
  same text, a few more table rows (86.6 vs 83.9), 2.3× the time. The VLM can also run elsewhere:
  `MINERU_MODEL_VLM_SERVER_URL` points it at an OpenAI-compatible server (`mineru-openai-server` on a
  GPU machine). In the harness that is
  `--env mineru-standard:MINERU_MODEL_VLM_SERVER_URL=http://127.0.0.1:30000`, with an SSH tunnel to that
  port and `--no-network --allow-localhost` (the strict sandbox blocks localhost as well). This was not
  tried here: there was no GPU server. I only checked that MinerU maps the variable to
  `model.vlm.server_url`.
* **Reading order** hardly separates the parsers on this corpus (92–95). All of them read the
  two-column papers in the right column order. What is left is floats and footnotes, which sit in a
  different place in the PDF than in the source.
* **Timing noise.** The tier-1 runs of 2026-11-28 (localhost still allowed in the sandbox) gave the
  same output byte for byte, but 1.95 s/page for mineru-basic and 4.69 for mineru-standard, against
  1.61 and 3.69 here: read the tier-1 speeds as ±25 %.

## Revision (2026-11-29)

The first version of this report (2026-11-28) had metric defects, found in review and fixed with
tests; the parsers were then run again under the stricter sandbox and all numbers above are new.

* REVTeX `.bbl` files print `\bibinfo{author}{…}` through `\@secondoftwo`, which the reference builder
  did not know: the field names ("author", "journal", "year" …) became reference words, 7–8 % of the
  reference of 1707.09571, 1710.10324 and 2102.01010. That lowered every parser's recall on those three
  engineering papers by about 7 points and made the "eng" group look worse than it is.
* Formulas were linearised with a space between every symbol, so the words inside them (`pθ`, `DKL`,
  `ΔW`) were missing from the reference and counted against text extractors' precision; LaTeX
  emitters were not penalised. Now both sides print them joined, as a text layer does.
* `\text{\quad where \quad}` lost its spaces (`wherez`), U+2206 (a text layer's `\Delta`) did not match
  U+0394, and spacing accents split words (`na ıve`).
* A `$` in a text extractor's output was read as LaTeX math (words glued); `a < b … c > d` in
  extracted text was removed as an HTML tag; garbage was measured on MinerU's LaTeX source
  (`\mathrm { A t t e n t i o n }` counted as letter-spaced text).
* The sandbox allowed localhost. No proxy was configured on this machine, so nothing could leave
  through it, but a local proxy would have opened a way out; now localhost is blocked too (unless
  `--allow-localhost`) and the worker uses no proxy.
* pdfminer.six's install size left out its required `cryptography` and `cffi` (9.2 → 20.6 MB).

The decision did not change: on the old numbers too, pypdf and MinerU basic were the picks.

## Threats to validity

* Ten English arXiv papers typeset with LaTeX. Scanned papers, Word-made PDFs and Chinese papers were
  not tested; the user's own papers may differ (run the harness on them).
* The reference is the LaTeX source, not the visible page. Text drawn inside figures, author-year
  citation text ("et al.") and running heads are not in it, which lowers every parser's precision,
  most for those that keep figure text (the text extractors). That's why the absolute precision is
  around 96–98 % and not 100 %.
* Words from formulas match only where a parser prints a formula's symbols in source order. TeX prints
  a superscript before a subscript (`D_{ij}^{\alpha}` comes out as `Dα ij`), so text extractors lose a
  few such words that LaTeX-emitting parsers keep. Prose recall is free of this.
* Table cells "found anywhere" is close to its ceiling for everyone (numbers also occur in the
  running text); the row metric is the informative one.
* One run per parser; tier-0 timings are a few seconds in total, so ±20 % noise is normal, and the
  tier-1 timings moved by up to 25 % between two runs.

## Reproduce

```sh
uv run python scripts/bench_pdf_parsers.py fetch --dest ~/orange-bench/arxiv          # ~1 min, 3 s apart
uv run python scripts/bench_pdf_parsers.py setup --root ~/orange-bench/env tier0 mineru docling
B="--input ~/orange-bench/arxiv --out ~/orange-bench/out --tier1-root ~/orange-bench/env --offline --no-network"
uv run python scripts/bench_pdf_parsers.py run $B --parsers pypdf,pypdfium2,pdfminer,orange,docling,mineru-basic
uv run python scripts/bench_pdf_parsers.py run $B --parsers mineru-standard                   # ~15 min
uv run python scripts/bench_pdf_parsers.py run $B --parsers docling-formula --limit 1 --timeout 3600  # VAE, ~20 min
uv run python scripts/bench_pdf_parsers.py score --input ~/orange-bench/arxiv --out ~/orange-bench/out
```

Without `--parsers`, `bench` / `run` take the tier-0 parsers plus every tier-1 parser found under
`--tier1-root`, except the slow ones (`mineru-standard`, `docling-formula`).

Versions: pypdf 7.1.1, pypdfium2 5.15.2 (PDFium 159.0.8149.0), pdfminer.six 20260107, MinerU 4.2.3,
Docling 2.151.1; all uploaded to PyPI before the workspace's `exclude-newer` cutoff (2026-11-20; the
latest, Docling, on 2026-11-19). Package installs took about 1 min each, model downloads 1.5–3.5 min
each (Hugging Face). Measured sizes (`du`): MinerU environment 1.3 GB (PyTorch 0.6 GB of it),
basic-tier models 0.85 GB, the standard tier's VLM (MinerU2.5-Pro 1.2B GGUF) another 1.2 GB; Docling
environment 1.2 GB, layout + TableFormer models 0.67 GB, CodeFormula another 0.61 GB.

The metric-only results of this run: [`pdf-bench/results.json`](pdf-bench/results.json) and
[`pdf-bench/results.md`](pdf-bench/results.md). The extracted text and the HTML side-by-side stay
outside the repository.

## Open

* The plan's own run: the user's 10 papers (`bench --input <folder>`; with LaTeX sources if available).
* Chinese-language PDFs (CJK tokens are supported by the metrics, but untested here).
* GROBID, if bibliographic extraction is needed before M2.
