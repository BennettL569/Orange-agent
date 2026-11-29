# Changes Orange made to mapping-resources-pdf

Upstream commit: `a709991e67196a87af053e2c16d7a65108613a41` (tag `20190401`; see `UPSTREAM.md`).
License: BSD-3-Clause (copyright notice, conditions and disclaimer kept in `LICENSE` here and in
`LICENSE.txt` next to the tables).

## 2026-11-29 — tables of the ToUnicode mapping resources (tag `20190401`)

- `pdf2unicode/Adobe-{GB1,CNS1,Japan1,Korea1,KR}-UCS2` (PostScript CMap resources, CID → UTF-16) are
  converted by `scripts/build_cid_tables.py` into one compact table per collection
  (`packages/orange-core/src/orange_core/pdftext/data/mapping-resources-pdf/<collection>.cidmap`:
  zlib-compressed text, runs of consecutive CIDs and code points delta-coded; format in
  `orange_core/pdftext/cidmaps.py`). The mapping itself is unchanged: every CID maps to the same text as
  in the source, checked by a round trip when the tables are built. The CMap headers, comments and
  PostScript code are not kept (the copyright and license text are, in `LICENSE.txt`).
- `<0000>` destinations (27 CIDs of Adobe-KR) mean "no Unicode" and are left out of the table.
- Total: 118 794 bytes of tables (Adobe-GB1 25 807, Adobe-CNS1 33 634, Adobe-Japan1 31 850,
  Adobe-Korea1 15 994, Adobe-KR 11 509) from 1 132 499 bytes of sources.
- Moved the same day from `orange_core/papers/data/mapping-resources-pdf/` to
  `orange_core/pdftext/data/mapping-resources-pdf/`, so that knowledge-base ingestion shares them with
  the review stage: the five tables and `LICENSE.txt` byte for byte, `NOTICE.md` with its paths updated
  (its heading names the folder, and it names the loader). The loader moved from
  `orange_core/papers/cidmaps.py` to `orange_core/pdftext/cidmaps.py` with only its docstring updated;
  `orange_core/papers/cidmaps.py` re-exports it.
