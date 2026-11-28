# PDF parser comparison (M0 P2-10, plan D8)

Status: run on 2026-11-28 on 10 open-access arXiv papers. The plan asks for the user's own 10 papers;
the harness takes any folder of PDFs (user guide §13.1), so that run is still open (see "Open").

## Decision

* **Tier 0 (built in): keep pypdf.** No change to `orange_core.kb.ingest`. pypdfium2 is ten times
  faster, but it is not better on text, and it is worse on math. pypdf maps the glyphs of
  Computer Modern Type 1 math fonts to Unicode (ε, ∑, ≃). PDFium returns the fonts' raw codes for
  them (`\x0f`, `X`, `'`). It also splits sub- and superscripts onto lines of their own. Text F1
  (94.9 vs 95.2) and reading order (94.5 both) are the same within noise. Speed doesn't decide it:
  pypdf needs about 0.02 s/page, which is small next to embedding the text. pypdf is pure Python, so
  untrusted PDFs never reach native code, and it is already in the lock. pdfminer.six is out: it
  loses table rows (3 % of rows kept on one line), emits `(cid:N)` glyph codes (2.7 % garbage), and it
  is the slowest of the three.
* **Tier 1 (optional component): MinerU, `basic` tier, as the plan's D8 already says; Docling (MIT)
  as the alternative.** MinerU recovered every display equation of the corpus as LaTeX (100 % ≥ 80,
  mean score 99.2). Its text F1 (97.2) and precision (98.5) are among the best: headers, the arXiv
  stamp and figure-internal text are dropped. It costs about 2 s/page on an M4 (MPS), 5.6 GB peak RSS,
  and 1.2 GB of environment plus 0.85 GB of models. Its table recognition sometimes merges or swaps
  cells of wide tables (table rows 83.7 vs 94.7 for Docling). Docling's default pipeline replaces
  every formula with `<!-- formula-not-decoded -->` (math 0.1 %). With the CodeFormula model it
  matches MinerU on formulas (100 % on the VAE paper), but at 84 s/page on this machine, so it was
  run on that one paper only. Docling is the choice when tables matter more than formulas, or when
  MinerU's extra license terms are a problem. MinerU's `standard` tier (adds a 1.2B VLM) is a
  little better again (text F1 97.7, table rows 86.6) at 4.7 s/page and 1.2 GB more models: an
  option for a GPU machine, not the default.
* **When Orange integrates MinerU (M2), the component must**
  1. call the parser SDK (`mineru.parser.MinerUParser`) or `mineru-kit parse`, not the `mineru` CLI or
     server. Those go through "Doclib", whose telemetry to `mineru.net` is **on by default** in MinerU 4;
  2. set `MINERU_TELEMETRY_DISABLED=1`, `HF_HUB_DISABLE_TELEMETRY=1` and `DO_NOT_TRACK=1`;
  3. run offline after the model download (`MINERU_MODEL_SOURCE=local`, `HF_HUB_OFFLINE=1`).
  Every run below ran inside a no-network sandbox (`--no-network`: macOS `sandbox-exec` denying
  all outbound IP traffic except to localhost), and all of them completed. So the parsers need no
  network once their models are on disk, and any attempt to send would have been blocked.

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
| 1312.6114v11 VAE | cs-ai | 14 | NeurIPS-style, one column | 5 088 | 48 | 0 |
| 1512.03385v1 ResNet | cs-ai | 12 | CVPR, two columns | 7 697 | 2 | 20 (109) |
| 1706.03762v7 Transformer | cs-ai | 15 | NeurIPS, one column | 5 193 | 7 | 4 (53) |
| 2006.11239v2 DDPM | cs-ai | 25 | NeurIPS, one column | 6 588 | 26 | 4 (45) |
| 2106.09685v2 LoRA | cs-ai | 26 | ICLR, one column | 10 244 | 6 | 18 (236) |
| 2003.02751v2 PINN solid mechanics | eng | 24 | Elsevier preprint | 6 613 | 17 | 1 (6) |
| 1908.10407v2 deep energy method | eng | 51 | Elsevier preprint | 12 038 | 108 | 2 (9) |
| 2102.01010v1 ML-accelerated CFD | eng | 13 | PNAS-style | 7 808 | 5 | 1 (6) |
| 1710.10324v3 CGCNN | eng | 15 | APS / REVTeX, two columns | 5 429 | 21 | 6 (75) |
| 1707.09571v2 Deep Potential MD | eng | 22 | APS / REVTeX, two columns | 5 465 | 29 | 4 (24) |

The Transformer source has no `.bbl` file, so its reference lacks the bibliography. Every parser loses
precision on that paper by the same amount.

## Method

Everything is in [`scripts/bench_pdf_parsers.py`](../../scripts/bench_pdf_parsers.py) (module
docstring: exact definitions); its tests are `packages/orange-core/tests/kb/test_pdf_bench_script.py`.

* **Isolation.** Each parser runs in a child process of its own interpreter: tier 0 in a small uv venv,
  Orange's path in the workspace venv, MinerU and Docling in their own uv environments outside the
  repository (pinned, installed with the workspace's `exclude-newer` cutoff, never in `uv.lock`). The
  child gets a clean environment with telemetry switches off.
* **Reference.** The LaTeX source turned into plain text: main file, `\input`s, macros expanded, `.bbl`
  in place of `\bibliography`; display equations and `tabular` cells collected on the side.
* **Metrics.** Text recall / precision / F1 on normalised word tokens (bag of words). Reading order:
  longest increasing run of the word trigrams that are unique in both texts. Math: each display-equation
  line, canonicalised, fuzzy-matched (`rapidfuzz.partial_ratio`) against the whole output; "found" =
  score ≥ 80. The **control** column matches the same equations against another paper's output, which
  gives the chance level of the metric: 0.0 for every parser. Table cells: share of cells found
  anywhere. Table rows: share of rows whose cells appear in order on one output line. Boilerplate:
  repeated header / footer lines, page numbers and the arXiv stamp. Garbage: `(cid:N)`, U+FFFD,
  private-use / control characters, letter runs ≥ 25 (lost spaces), letter-spaced runs.
* **Cost.** Seconds per page (sum of per-document times / pages; start-up = import + model load + a
  warm-up page, reported apart), peak RSS of the child (`wait4`), install size (tier 0: the
  distribution's files; tier 1: the whole environment, plus the models downloaded for it).
* **External parsers.** `--command NAME='program {pdf} {out}'` plugs in any other parser, including
  one that runs on a server (GROBID, a MinerU service on a GPU machine). The PDF then leaves the
  computer, and only the local process is timed. Not used for the results below.
* Single run, M4 (10 cores, 16 GB), macOS 27.2, Python 3.12. MinerU ran on MPS (its log: "torch
  accelerator"); Docling ran with its default accelerator setting.

## Results

Macro averages over the papers (%; `docling-formula` covers only the VAE paper, see below). All
tier-0 and tier-1 runs ran with `--offline --no-network`.

| Parser | Tier | Text F1 | Recall | Precision | Reading order | Math ≥80 | Math score | Math control | Table cells | Table rows | Boilerplate % | Garbage % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| orange (pypdf + sanitise + fold) | 0 | 94.9 | 96.7 | 93.3 | 94.5 | 96.4 | 95.95 | 0.0 | 99.1 | 97.1¹ | 0.12 | 0.05 |
| pdfminer | 0 | 95.3 | 96.7 | 94.0 | 92.3 | 78.8 | 88.19 | 0.0 | 96.9 | 3.2 | 0.12 | 2.70 |
| pypdf | 0 | 94.9 | 96.7 | 93.2 | 94.5 | 95.9 | 95.80 | 0.0 | 98.9 | 94.3 | 0.21 | 0.27 |
| pypdfium2 | 0 | 95.2 | 96.8 | 93.9 | 94.5 | 93.2 | 92.83 | 0.0 | 98.5 | 88.8 | 0.19 | 0.22 |
| docling | 1 | 96.2 | 95.8 | 96.7 | 94.3 | 0.1 | 46.08 | 0.0 | 99.1 | 94.7 | 0.05 | 0.00 |
| docling-formula (VAE only) | 1 | 97.2 | 99.2 | 95.2 | 94.2 | 100.0 | 99.11 | – | – | – | 0.00 | 0.00 |
| mineru-basic | 1 | 97.2 | 96.1 | 98.5 | 94.7 | 100.0 | 99.23 | 0.0 | 96.9 | 83.7 | 0.08 | 0.08 |
| mineru-standard | 1 | 97.7 | 97.0 | 98.5 | 94.6 | 99.7 | 99.23 | 0.0 | 96.3 | 86.6 | 0.08 | 0.02 |

¹ inflated by line folding, see Observations.

| Parser | Version | Papers | s/page | Start-up s | Peak RSS MB | Install MB | Models MB² | License |
|---|---|---|---|---|---|---|---|---|
| orange | 0.1.0 | 10/10 | 0.023 | 0.09 | 204 | – (pypdf) | – | Apache-2.0 |
| pdfminer | 20260107 | 10/10 | 0.046 | 0.03 | 88 | 9.2 (+ charset-normalizer) | – | MIT |
| pypdf | 7.1.1 | 10/10 | 0.022 | 0.06 | 182 | 1.7 | – | BSD-3-Clause |
| pypdfium2 | 5.15.2 | 10/10 | 0.002 | 0.17 | 110 | 7.9 | – | Apache-2.0 OR BSD-3-Clause; PDFium BSD-3-Clause with permissive bundled code (FreeType FTL, ICU, libjpeg-turbo, OpenJPEG, lcms2, zlib …) |
| docling | 2.151.1 | 10/10 | 0.318 | 5.39 | 4 436 | 1 098 | 670 | MIT |
| docling-formula | 2.151.1 | 1 (VAE) | 84.3 | 5.02 | 3 629 | 1 099 | 1 281 | MIT |
| mineru-basic | 4.2.3 | 10/10 | 1.953 | 4.71 | 5 582 | 1 211 | 854 | Apache-2.0 + extra terms³ |
| mineru-standard | 4.2.3 | 10/10 | 4.694 | 5.15 | 5 981 | 1 212 | 2 038 | Apache-2.0 + extra terms³ |

² Models needed by that configuration (`du -m`; the harness's own "models" column counts every model
in the component's folder). ³ "MinerU Open Source License": a separate commercial licence above 100 M
monthly active users or USD 20 M monthly revenue; online services built on MinerU must say so.
Install MB: tier 0 = the distribution's files; tier 1 = the whole environment (PyTorch, ONNX
Runtime, transformers …).

Text F1 per paper (%):

| Paper | Group | Pages | orange | pdfminer | pypdf | pypdfium2 | docling | docling-formula | mineru-basic | mineru-standard |
|---|---|---|---|---|---|---|---|---|---|---|
| 1312.6114v11 | cs-ai | 14 | 95.9 | 96.0 | 96.0 | 95.9 | 96.7 | 97.2 | 97.8 | 99.0 |
| 1512.03385v1 | cs-ai | 12 | 98.2 | 98.2 | 98.4 | 98.4 | 99.3 | – | 99.5 | 99.5 |
| 1706.03762v7 | cs-ai | 15 | 96.5 | 98.3 | 96.6 | 96.7 | 98.1 | – | 99.0 | 99.4 |
| 1707.09571v2 | eng | 22 | 92.0 | 91.7 | 92.0 | 92.1 | 92.9 | – | 94.5 | 94.9 |
| 1710.10324v3 | eng | 15 | 93.7 | 93.9 | 93.7 | 94.0 | 95.0 | – | 95.4 | 95.6 |
| 1908.10407v2 | eng | 51 | 94.4 | 95.5 | 93.6 | 94.4 | 96.4 | – | 97.9 | 98.5 |
| 2003.02751v2 | eng | 24 | 96.1 | 96.1 | 96.2 | 96.5 | 97.0 | – | 98.0 | 98.8 |
| 2006.11239v2 | cs-ai | 25 | 93.9 | 94.0 | 93.9 | 95.9 | 96.5 | – | 98.4 | 98.6 |
| 2102.01010v1 | eng | 13 | 93.4 | 93.7 | 93.5 | 93.4 | 95.1 | – | 95.2 | 95.4 |
| 2106.09685v2 | cs-ai | 26 | 94.9 | 95.2 | 95.1 | 95.1 | 95.5 | – | 96.8 | 97.2 |

Per group (text F1 / display equations found ≥ 80, %):

| Parser | Text F1 CS/AI | Text F1 eng | Equations CS/AI | Equations eng |
|---|---|---|---|---|
| orange | 95.9 | 93.9 | 95.5 | 97.3 |
| pdfminer | 96.4 | 94.2 | 81.2 | 76.4 |
| pypdf | 96.0 | 93.8 | 95.5 | 96.3 |
| pypdfium2 | 96.4 | 94.1 | 93.5 | 92.9 |
| docling | 97.2 | 95.3 | 0.0 | 0.2 |
| mineru-basic | 98.3 | 96.2 | 100.0 | 100.0 |
| mineru-standard | 98.7 | 96.6 | 100.0 | 99.3 |

All parsers on the VAE paper (14 pages, 48 display-equation lines; it has no tables):

| Parser | Text F1 | Reading order | Math ≥80 | Math score | Garbage % | s/page |
|---|---|---|---|---|---|---|
| orange | 95.9 | 94.4 | 97.9 | 97.1 | 0.00 | 0.014 |
| pdfminer | 96.0 | 94.3 | 91.7 | 90.9 | 4.11 | 0.029 |
| pypdf | 96.0 | 94.4 | 97.9 | 97.1 | 0.01 | 0.014 |
| pypdfium2 | 95.9 | 94.4 | 95.8 | 93.0 | 0.31 | 0.002 |
| docling | 96.7 | 94.2 | 0.0 | 55.6 | 0.00 | 0.170 |
| docling-formula | 97.2 | 94.2 | 100.0 | 99.1 | 0.00 | 84.3 |
| mineru-basic | 97.8 | 94.3 | 100.0 | 99.3 | 0.05 | 2.627 |
| mineru-standard | 99.0 | 94.5 | 100.0 | 99.3 | 0.02 | 6.992 |

## Observations

* **pypdf vs pypdfium2.** Same words, same order. PDFium is 10× faster (0.002 vs 0.022 s/page) and
  needs less memory (110 vs 182 MB peak over all ten papers). Its weaknesses are the math-font
  mapping described above and line breaks around sub- and superscripts (`O(n\n2\n· d)`). The line
  breaks cost table rows (88.8 vs 94.3); Orange's line folding would hide them. PDFium also marks a
  line-end hyphen with U+0002 and drops the line break, so a consumer has to join such words itself.
  Side check, not part of the harness: with every PDF cut to 95 % of its bytes, PDFium still
  extracted text from 5 of 10 files, while pypdf and pdfminer.six raised on all 10. At 50 % and 80 %,
  all three failed on every file (arXiv PDFs keep their objects in compressed streams).
* **Orange's own path** (`orange`: pypdf + `sanitize_text` + line folding) has the lowest garbage of all
  text extractors (0.05 %): sanitising removes the private-use bracket glyphs pypdf emits. Its table-row
  score is inflated, because folding joins a whole table into one line (all cells then appear "in
  order"), so read that column only for unfolded outputs.
* **pdfminer.six** extracts table columns one after another (rows lost), maps unknown glyphs to
  `(cid:N)`, and reads the arXiv stamp as a column of single characters.
* **Docling** gives clean Markdown with structured tables (best table rows of the tier-1 parsers) and
  no boilerplate, but drops all formulas unless the CodeFormula model runs. It peaks at 4.4 GB.
* **MinerU** emits LaTeX for every formula and HTML tables. It also embeds images as base64 data URIs
  in the Markdown (the harness strips them before measuring). Once it wrote a raw form feed into the
  text, which the harness counts as garbage. Its peak memory (5.6 GB) is the highest.
  The `standard` tier adds the MinerU2.5 VLM (1.2B, GGUF via llama.cpp). It gains a little text
  (97.7 vs 97.2 F1, mostly recall) and table rows (86.6 vs 83.7), at 2.4× the time and 6.0 GB
  peak memory. The VLM can also run elsewhere: `MINERU_MODEL_VLM_SERVER_URL` points it at an
  OpenAI-compatible server (`mineru-openai-server` on a GPU machine). In the harness that is
  `--env mineru-standard:MINERU_MODEL_VLM_SERVER_URL=http://127.0.0.1:30000`. With an SSH tunnel
  to that localhost port, it should also work under `--no-network`, which still allows localhost.
  This was not tried here: there was no GPU server. I only checked that MinerU reads the variable.
* **Reading order** hardly separates the parsers on this corpus (92–95). All of them read the
  two-column papers in the right column order. What is left is floats and footnotes, which sit in a
  different place in the PDF than in the source.

## Threats to validity

* Ten English arXiv papers typeset with LaTeX. Scanned papers, Word-made PDFs and Chinese papers were
  not tested; the user's own papers may differ (run the harness on them).
* The reference is the LaTeX source, not the visible page. Text drawn inside figures, author-year
  citation text and running heads are not in it, which lowers every parser's precision. That's
  why the absolute precision is around 93–98 % and not 100 %.
* Table cells "found anywhere" is close to its ceiling for everyone (numbers also occur in the
  running text); the row metric is the informative one.
* One run per parser; tier-0 timings are a few seconds in total, so ±20 % noise is normal.

## Reproduce

```sh
uv run python scripts/bench_pdf_parsers.py fetch --dest ~/orange-bench/arxiv          # ~1 min, 3 s apart
uv run python scripts/bench_pdf_parsers.py setup --root ~/orange-bench/env tier0 mineru docling
uv run python scripts/bench_pdf_parsers.py bench --input ~/orange-bench/arxiv --out ~/orange-bench/out \
    --tier1-root ~/orange-bench/env --parsers pypdf,pypdfium2,pdfminer,orange,docling,mineru-basic \
    --offline --no-network
uv run python scripts/bench_pdf_parsers.py bench ... --parsers docling-formula,mineru-standard   # slow
```

Versions: pypdf 7.1.1, pypdfium2 5.15.2 (PDFium 159.0.8149.0), pdfminer.six 20260107, MinerU 4.2.3,
Docling 2.151.1; all released before the workspace's `exclude-newer` cutoff (2026-11-20). Package
installs took about 1 min each, model downloads 1.5–3.5 min each (Hugging Face). Measured sizes (`du`): MinerU environment 1.3 GB (PyTorch 0.6 GB of it), basic-tier
models 0.85 GB, the standard tier's VLM (MinerU2.5-Pro 1.2B GGUF) another 1.2 GB; Docling environment
1.2 GB, layout + TableFormer models 0.67 GB, CodeFormula another 0.61 GB.

The metric-only results of this run: [`pdf-bench/results.json`](pdf-bench/results.json) and
[`pdf-bench/results.md`](pdf-bench/results.md). The extracted text and the HTML side-by-side stay
outside the repository.

## Open

* The plan's own run: the user's 10 papers (`bench --input <folder>`; with LaTeX sources if available).
* Chinese-language PDFs (CJK tokens are supported by the metrics, but untested here).
* GROBID, if bibliographic extraction is needed before M2.
