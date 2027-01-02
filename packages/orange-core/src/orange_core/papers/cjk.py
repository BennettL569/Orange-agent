"""Chinese (CJK) characters in an English paper (``docs/dev/WRITING.md`` §5).

The English template is pdfLaTeX with Latin Modern, which has no definition for a CJK character:
TeX stops at ``Unicode character … not set up``. When an English pdfLaTeX paper prints one, Orange
loads **CJKutf8** with the Arphic Type 1 fonts — ``gbsn`` (simplified), falling back per character to
``bsmi`` (traditional and many name characters) — through :data:`CJK_PREAMBLE`, which
:func:`~orange_core.papers.build.render_main` puts before the bibliography package. A zh-CN paper is
never touched (its template brings its own fonts); a template that already mentions ``CJK`` / ``ctex``
loads its own support. A character no font can print is an error, never a PDF with a gap.
"""

from __future__ import annotations

import re

from orange_core.papers.texscan import strip_comments

__all__ = [
    "CJK_FALLBACK_FILES",
    "CJK_FILES",
    "CJK_PREAMBLE",
    "CJK_RE",
    "first_cjk",
    "first_fallback_cjk",
    "in_gb2312",
    "template_has_cjk",
]

#: A character the CJK fonts print: CJK radicals, kana, bopomofo, the unified ideographs (incl. the
#: compatibility and extension planes), Hangul, and the full-width forms. Not Chinese quotes or dashes.
CJK_RE = re.compile(
    "[\u2e80-\u2fdf\u2ff0-\u30ff\u3100-\u4dbf\u4e00-\u9fff\ua960-\ua97f\uac00-\ud7ff"
    "\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef\U00020000-\U0003ffff]"
)
#: What kpsewhich must find; the plane 4e files stand for the whole font.
CJK_FILES = ("CJKutf8.sty", "c70gbsn.fd", "gbsnu4e.tfm", "gbsnu4e.pfb")
CJK_FALLBACK_FILES = ("c70bsmi.fd", "bsmiu4e.tfm", "bsmiu4e.pfb")


def first_cjk(text: str) -> str | None:
    """The first CJK character of ``text`` (:data:`CJK_RE`), or ``None`` when there is none."""
    m = CJK_RE.search(text)
    return m.group(0) if m else None


def first_fallback_cjk(text: str) -> str | None:
    """The first CJK character outside GB 2312, for which we also need the bsmi font."""
    return next((m[0] for m in CJK_RE.finditer(text) if not in_gb2312(m[0])), None)


def in_gb2312(char: str) -> bool:
    """Whether ``char`` belongs to GB 2312, which the gbsn font prints (all but ― and ・)."""
    try:
        char.encode("gb2312")
    except UnicodeEncodeError:
        return False
    return True


def template_has_cjk(template_text: str) -> bool:
    """Whether the template already loads CJK support itself (``CJK`` / ``ctex``, comments ignored)."""
    return re.search(r"CJK|(?<![A-Za-z])ctex", strip_comments(template_text)) is not None


# CJK@addcmap off: no duplicate /ToUnicode when pdfTeX writes its own. CJKbold = CJKnormal: CJK's bold
# prints each glyph three times ("引引引言言言"), so Chinese in headings is set in normal weight. CJK,
# not CJK*: the space after a Chinese word stays. It opens behind everything that packages do at the
# begin of the document: graphicx and some classes load another package there, which LaTeX refuses in
# a group. The labelled hook and rule close the CJK group before natbib compares its citations (else
# "multiply defined" and extra runs). \protected\def, not \DeclareRobustCommand: the saved copy would
# call itself.
# Save LaTeX's UTF-8 byte definitions before \begin{CJK} and restore them afterwards for labels,
# links and upper-casing. Only the final typesetting step goes to CJK. On LaTeX before 2022-06
# the \ifdefined leaves CJK's own definitions in place. In math the math font would print another
# glyph, so report an error unless the character is in text mode (\text{训练} or \mbox{…}).
CJK_PREAMBLE = r"""% Chinese characters in an English paper: CJKutf8 with the Arphic fonts (simplified, then traditional)
\usepackage{CJKutf8}
\makeatletter
\ifnum\pdfgentounicode>0 \def\CJK@addcmap#1{}\fi
\let\CJKbold\CJKnormal
\let\orange@cjksymbol\CJKsymbol
\def\orange@noglyph#1{\PackageError{orange-cjk}{No glyph for character \CJK@plane/\number\numexpr#1\relax}{}}
\protected\def\CJKsymbol#1{%
  \ifmmode\orange@noglyph{#1}\else
    \iffontchar\font\numexpr#1\relax\orange@cjksymbol{#1}\else
      {\fontfamily{bsmi}\selectfont
       \iffontchar\font\numexpr#1\relax\orange@cjksymbol{#1}\else\orange@noglyph{#1}\fi}%
    \fi
  \fi}
\let\CJKpunctsymbol\CJKsymbol
\def\orange@bytes#1{\count@="80 \loop\begingroup\uccode`\~\count@\uppercase{\endgroup#1~}%
  \ifnum\count@<"FF \advance\count@\@ne\repeat}
\def\orange@save#1{\expandafter\let\csname orange@byte\the\count@\endcsname#1}
\def\orange@restore#1{\expandafter\let\expandafter#1\csname orange@byte\the\count@\endcsname}
\def\orange@cjkbegin{\orange@bytes\orange@save\begin{CJK}{UTF8}{gbsn}%
  \ifdefined\UTFviii@three@octets@combine
    \orange@bytes\orange@restore
    \def\UTFviii@two@octets@combine{\CJK@XX}%
    \def\UTFviii@three@octets@combine{\CJK@XXX}%
    \def\UTFviii@four@octets@combine{\CJK@XXXX}%
  \fi}
\AddToHook{begindocument/end}[orange-cjk]{\orange@cjkbegin}
\AddToHook{enddocument}[orange-cjk]{\clearpage\end{CJK}}
\DeclareHookRule{enddocument}{orange-cjk}{before}{natbib}
\makeatother
"""
