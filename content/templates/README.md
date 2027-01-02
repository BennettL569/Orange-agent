# Paper templates

Templates for `orange paper new` / `orange paper build` (`docs/dev/WRITING.md` §5). They were
written for Orange and are licensed under Apache-2.0 like the rest of this repository; no
third-party conference or journal style files are bundled.

| Id | Engine | Language | References |
|---|---|---|---|
| `article-en` | pdfLaTeX | English | natbib + BibTeX, `plainnat` (author–year) |
| `article-zh-cn` | XeLaTeX + ctex | Simplified Chinese | GB/T 7714-2015 via `biblatex-gb7714-2015` (biber); fallbacks: `gbt7714` (BibTeX), then `unsrtnat` (numeric, not GB/T 7714) |

An English pdfLaTeX template gets CJK support when it needs it: if the paper prints a Chinese (CJK)
character, `main.tex` loads CJKutf8 with the Arphic fonts (simplified `gbsn`, falling back per character
to traditional `bsmi`); otherwise it stays unchanged. A XeLaTeX / LuaLaTeX template loads a CJK font
itself (the built-in `article-zh-cn` uses ctex); Orange adds nothing to it, and a character its fonts
lack fails the build (`docs/dev/WRITING.md` §5–6).

A template is a folder `<id>/` with `template.toml` and a `main.tex` that contains Orange's
markers (`@@ORANGE_HEADER@@`, `@@ORANGE_PREAMBLE@@`, `@@ORANGE_TITLE@@`, `@@ORANGE_AUTHORS@@`,
`@@ORANGE_ABSTRACT@@`, `@@ORANGE_KEYWORDS@@`, `@@ORANGE_BODY@@`, `@@ORANGE_BACKMATTER@@`). The official
template of a journal or conference is added with `orange template add` or on the page Papers → Paper templates…
(`docs/dev/WRITING.md` §5a): it lands in `~/.orange/templates/<id>/`. A template written by hand goes there too or,
for one project, into `.orange/templates/<id>/`, which travels with the project; a project template wins over a user template, which wins
over a built-in one.

`files = ["conf.cls", "conf.sty"]` lists every other file of the template. Each must be in the folder; a template that
lacks one cannot be used, and Orange says so before a model is paid for a text that no build could use.

`template.toml` may list `environments = ["acks", "lstlisting"]`: body environments your template's
class or packages define. Section text may use them besides the usual ones (`figure`, `table`,
`tabular`, `itemize`, `equation`, `align`, theorem-like names …); any other environment is refused by
the build's source check.

`venues = ["venue/iclr"]` (at the top, before the first table) says that the template is the official one of
these venues. Only then does Orange compare the pages of a paper with the venue's page limit, and new papers for
the venue take it by themselves (`docs/dev/WRITING.md` §6b).
