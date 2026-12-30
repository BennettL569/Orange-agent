# Citation Style Language styles (GB/T 7714-2015)

| Field | Value |
|---|---|
| Source | https://github.com/citation-style-language/styles @ `9944257b253caac773421f348751a62c88f87459` |
| License | CC BY-SA 3.0 Unported (data with attribution, not code) |
| Method | two style files copied byte for byte and renamed |
| Files | `content/csl/gb7714-2015-numeric.csl`, `content/csl/gb7714-2015-author-date.csl`, `content/csl/NOTICE.md` |
| Record | `third_party/csl-styles/` (license text, upstream file names and hashes, changes) |

The styles are read by pandoc's citeproc during the Word export (`docs/dev/WRITING.md` §11). The share-alike
terms cover the style files: a changed style must stay under the same license and say that it was changed.
Orange's "et al." / "等" handling is its own Lua filter and does not edit the styles.
