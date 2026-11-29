# Third-party data in `orange_core/pdftext/data/mapping-resources-pdf/`

The `*.cidmap` files are tables of **Mapping Resources for PDF** by Adobe
(<https://github.com/adobe-type-tools/mapping-resources-pdf>, release `20190401`, commit
`a709991e67196a87af053e2c16d7a65108613a41`; the same files ship with TeX Live under
`texmf-dist/fonts/cmap/adobemapping/mapping-resources-pdf/`): the ToUnicode mappings of the Adobe
character collections Adobe-GB1 (`Adobe-GB1-UCS2` 8.004), Adobe-CNS1 (`Adobe-CNS1-UCS2` 14.001),
Adobe-Japan1 (`Adobe-Japan1-UCS2` 9.002), Adobe-Korea1 (`Adobe-Korea1-UCS2` 5.005) and Adobe-KR
(`Adobe-KR-UCS2` 1.001), converted by Orange's `scripts/build_cid_tables.py` into a compact format
(`orange_core/pdftext/cidmaps.py`); the mappings themselves are unchanged. Orange uses them to read the
text of PDF fonts of these collections that carry no `/ToUnicode` map, as PDF readers do.

They are distributed under the BSD 3-Clause License of the upstream project; its text is in
`LICENSE.txt` next to this file (verbatim, sha256
`feb8b068a417681821823ef2e8995072aa111121fa11f8664038f78717f4497c`). Provenance, hashes of the source
files and the update procedure: `third_party/mapping-resources-pdf/UPSTREAM.md` in the Orange
repository.
