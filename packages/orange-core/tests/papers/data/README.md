# Test data of `tests/papers/`

| File | What it is |
|---|---|
| `xdvipdfmx-20250410-fandol.pdf` | The PDF the CI `tex` job built on 2026-11-29 (GitHub `ubuntu-latest`, TeX Live from Ubuntu's archive, `xdvipdfmx (20250410)`) for the demo paper of the provenance eval item `pv-empirical-zh` (template `article-zh-cn`, scripted demo text, author "Eval Author"; copied unchanged, sha256 `c8e9aeace44780438a86cc2efa532a500aa1cfed24eb47c992b8fde34acb44c9`, 72 117 bytes). ctex used its Linux default, the Fandol fonts: Type 0 fonts with Adobe-GB1-5, `Identity-H` and no `/ToUnicode`, next to Latin Modern fonts that have one. `test_visible_cid.py` and `evals/tests/test_provenance.py` check that its text is decoded. It embeds subsets of Fandol (GPL with the font exception) and Latin Modern (GUST Font License), which both allow embedding in documents. |
