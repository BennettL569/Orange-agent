# Porting note — Adobe mapping-resources-pdf (CID → Unicode tables)

| | |
|---|---|
| Source | Mapping Resources for PDF (Adobe), https://github.com/adobe-type-tools/mapping-resources-pdf |
| Upstream commit | `a709991e67196a87af053e2c16d7a65108613a41` (tag `20190401`, 2019-04-01), retrieved 2026-11-29 from TeX Live 2026 and checked byte for byte against a clone of the tag |
| License | BSD-3-Clause, verified from the repository's `LICENSE.txt` at this commit ("Copyright 1990-2019 Adobe. All rights reserved."; every mapping resource carries the same text); no NOTICE file |
| Plan | D1′ license rules (BSD: direct port); needed by the review stage (B3), the provenance eval and knowledge-base ingestion (§D8 layer 0), which read PDF text with pypdf |
| Method | direct port of data: the ToUnicode mapping resources `pdf2unicode/Adobe-{GB1,CNS1,Japan1,Korea1,KR}-UCS2` converted to compact tables by `scripts/build_cid_tables.py`; the mappings are unchanged; no code copied |
| Records | `third_party/mapping-resources-pdf/` — `LICENSE`, `UPSTREAM.md` (files + sha256), `CHANGES.md` |
| Files | `packages/orange-core/src/orange_core/pdftext/data/mapping-resources-pdf/` (`<collection>.cidmap`, `LICENSE.txt` verbatim, `NOTICE.md`; moved from `orange_core/papers/data/` on 2026-11-29: the tables and `LICENSE.txt` byte for byte, `NOTICE.md` with its paths updated); format and loader in `orange_core/pdftext/cidmaps.py`, used by `orange_core/pdftext/fonts.py` |
| Tests | `packages/orange-core/tests/papers/test_visible_cid.py`, `packages/orange-core/tests/kb/test_ingest_cid.py`, `evals/tests/test_provenance.py`; `uv run --frozen python scripts/build_cid_tables.py --check` |

## Why

XeLaTeX + ctex with the Fandol fonts (ctex's default fontset on Linux / WSL) writes Type 0 fonts with
`/CIDSystemInfo` Adobe-GB1-5, encoding `Identity-H` and no `/ToUnicode`. PDF readers (Acrobat, poppler's
`pdftotext`) find the text of such fonts through the character collection's ToUnicode mapping; pypdf
does not and returns garbage code points, some of them Unicode digits. With these tables,
`orange_core.pdftext.fonts` gives such fonts an in-memory `/ToUnicode` before pypdf extracts a page, for
the review stage's visible text (`orange_core.papers.visible.extract_visible_text`) and for
knowledge-base ingestion (`orange_core.kb.ingest.read_pdf`); details: `docs/dev/WRITING.md` part 3 §2.
Nothing is fetched at run time.

## What was taken

| Upstream file (`pdf2unicode/`) | Version | Orange table |
|---|---|---|
| `Adobe-GB1-UCS2` | 8.004 (Adobe-GB1-5) | `Adobe-GB1.cidmap` |
| `Adobe-CNS1-UCS2` | 14.001 (Adobe-CNS1-7) | `Adobe-CNS1.cidmap` |
| `Adobe-Japan1-UCS2` | 9.002 (Adobe-Japan1-7) | `Adobe-Japan1.cidmap` |
| `Adobe-Korea1-UCS2` | 5.005 (Adobe-Korea1-2) | `Adobe-Korea1.cidmap` |
| `Adobe-KR-UCS2` | 1.001 (Adobe-KR-9) | `Adobe-KR.cidmap` |
| `LICENSE.txt` | — | `LICENSE.txt` (verbatim) |

The build script refuses source files whose sha256 is not the pinned one, so a new release is always a
deliberate update (procedure in `third_party/mapping-resources-pdf/UPSTREAM.md`).

## What was not taken, and why

- The CMap headers, comments and PostScript code of the resources — Orange needs only the mapping.
- `pdf2other/` (mappings between collections and legacy encodings such as `90ms-RKSJ-UCS2`,
  `Adobe-GB1-GBK-EUC`), the `Makefile` and the `README.md` — Orange decodes only `Identity-H` / `-V`
  fonts of the five collections; pypdf decodes the predefined CMaps it knows itself.
- Release `20230118` — TeX Live keeps `20190401`, so the tables can be rebuilt from any TeX Live 2023 or
  later without a download; the differences are listed in `UPSTREAM.md`.
