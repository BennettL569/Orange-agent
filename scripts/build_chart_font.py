#!/usr/bin/env python3
"""Build ``content/fonts/OrangeChartSans.pfb``, the font Orange embeds in the charts it draws
(:mod:`orange_core.results.draw`): the 95 printable ASCII characters of TeX Gyre Heros Regular.

pdfTeX makes the subset from TeX Live's ``qhvr.pfb``; this script gives it the new name that the GUST Font
License asks of a derived work. The result does not depend on the computer: ``--check`` compares it with the
committed file. What was changed is recorded in ``content/fonts/NOTICE.md``.

Usage (from the repository root, needs TeX Live)::

    uv run --frozen python scripts/build_chart_font.py            # write the font
    uv run --frozen python scripts/build_chart_font.py --check    # the committed font is current
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

from pypdf import PdfReader

OUT = Path(__file__).resolve().parent.parent / "content" / "fonts" / "OrangeChartSans.pfb"
SOURCE_SHA256 = "df26dfd6987c9b6a1df471179bc8db08c90acf7d515045c8bd23e0980d2ab9a3"
#: 8r.enc has the straight quotes of ASCII 39 and 96 at 31 and 30, and the curly ones in their places.
CODES = [31 if c == 39 else 30 if c == 96 else c for c in range(32, 127)]
TEX = (
    r"\pdfcompresslevel=0 \pdfmapfile{}"
    r'\pdfmapline{=ec-qhvr TeXGyreHeros-Regular " enc ReEncodeFont " <[8r.enc <qhvr.pfb}'
    r"\font\heros=ec-qhvr \heros" + "".join(f"\\char{code} " for code in CODES) + r"\bye"
)
NAME = b"OrangeChartSans"
#: No address in it: the font goes into papers that must not show who wrote them.
NOTE = b"% Derived from TeXGyreHeros-Regular 2.004 for the charts of Orange: only ASCII 32-126 kept, new name.\n"


def build() -> bytes:
    source = Path(subprocess.run(["kpsewhich", "qhvr.pfb"], capture_output=True, text=True, check=True).stdout.strip())
    if hashlib.sha256(source.read_bytes()).hexdigest() != SOURCE_SHA256:
        raise SystemExit("build_chart_font: qhvr.pfb is not version 2.004; update NOTICE.md and SOURCE_SHA256")
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "font.tex").write_text(TEX, encoding="ascii")
        subprocess.run(["pdftex", "-interaction=batchmode", "font.tex"], cwd=tmp, check=True, stdout=subprocess.DEVNULL)
        fonts = PdfReader(Path(tmp) / "font.pdf").pages[0]["/Resources"]["/Font"]
        font = next(iter(fonts.values())).get_object()
        stream = font["/FontDescriptor"]["/FontFile"]
        data, clear = stream.get_data(), stream["/Length1"]
    name = str(font["/BaseFont"])[1:].encode("ascii")
    head = data[:clear].replace(b"%%EndComments\n", NOTE + b"%%EndComments\n")
    for old in (name, b"TeXGyreHeros-Regular", b"TeXGyreHeros"):
        for before in (b"/", b"(", b"1.0: "):
            head = head.replace(before + old, before + NAME)
    parts = ((1, head), (2, data[clear:]), (1, (b"0" * 64 + b"\n") * 8 + b"cleartomark\n{restore}if\n"))
    return b"".join(b"\x80%c%b%b" % (kind, len(part).to_bytes(4, "little"), part) for kind, part in parts) + b"\x80\x03"


if __name__ == "__main__":
    font = build()
    if "--check" in sys.argv[1:]:
        raise SystemExit(0 if OUT.is_file() and OUT.read_bytes() == font else "build_chart_font: the font is not current")
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_bytes(font)
    print(f"{OUT} {len(font)} bytes, sha256 {hashlib.sha256(font).hexdigest()}")
