"""A tiny vector canvas written as a one-page PDF and as an SVG (Orange's own plotting code, no library).

Coordinates are PostScript points with the origin at the bottom left (as in PDF); the SVG flips them.
Text must be printable ASCII. The PDF embeds ``content/fonts/OrangeChartSans.pfb`` (TeX Gyre Heros, which has
the letter widths of Helvetica); the SVG, a preview, names Helvetica.
Output is deterministic: no dates, no ids, coordinates printed with two decimals, so the same drawing
always gives the same bytes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
from typing import Literal
from xml.sax.saxutils import escape, quoteattr

from orange_core.resources import content_root

__all__ = ["OKABE_ITO", "Canvas", "is_printable_ascii", "text_width"]

#: Okabe & Ito's colour-blind-safe palette (black first for axes; series start at orange).
OKABE_ITO = (
    (0.902, 0.624, 0.0),  # orange #E69F00
    (0.337, 0.706, 0.914),  # sky blue #56B4E9
    (0.0, 0.620, 0.451),  # bluish green #009E73
    (0.941, 0.894, 0.259),  # yellow #F0E442
    (0.0, 0.447, 0.698),  # blue #0072B2
    (0.835, 0.369, 0.0),  # vermillion #D55E00
    (0.800, 0.475, 0.655),  # reddish purple #CC79A7
)
BLACK = (0.0, 0.0, 0.0)
GREY = (0.6, 0.6, 0.6)

# Helvetica advance widths (1/1000 em) for ASCII 32-126, WinAnsiEncoding (Adobe AFM).
_WIDTHS = (
    278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
    556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
    1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
    667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,
    333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
    556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584,
)  # fmt: skip

_FONT = "OrangeChartSans"

Color = tuple[float, float, float]
Anchor = Literal["start", "middle", "end"]


def is_printable_ascii(text: str) -> bool:
    return all(32 <= ord(ch) <= 126 for ch in text)


def text_width(text: str, size: float) -> float:
    return sum(_WIDTHS[ord(ch) - 32] if 32 <= ord(ch) <= 126 else 556 for ch in text) * size / 1000.0


def _n(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _hex(color: Color) -> str:
    return "#" + "".join(f"{round(c * 255):02X}" for c in color)


def _pdf_string(text: str) -> str:
    return "(" + text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"


@cache
def _font_file() -> tuple[bytes, int]:
    """The font as a PDF holds it, and the length of its part in clear text."""
    pfb = (content_root() / "fonts" / f"{_FONT}.pfb").read_bytes()
    clear = int.from_bytes(pfb[2:6], "little")
    rest = pfb[6 + clear :]
    return pfb[6 : 6 + clear] + rest[6 : 6 + int.from_bytes(rest[2:6], "little")], clear


@dataclass
class _Line:
    points: list[tuple[float, float]]
    color: Color
    width: float
    dash: bool = False


@dataclass
class _Rect:
    x: float
    y: float
    w: float
    h: float
    fill: Color
    stroke: Color | None = None


@dataclass
class _Circle:
    x: float
    y: float
    r: float
    fill: Color
    stroke: Color


@dataclass
class _Text:
    x: float
    y: float
    text: str
    size: float
    anchor: Anchor = "start"
    rotate: bool = False
    color: Color = BLACK


@dataclass
class Canvas:
    width: float
    height: float
    items: list[_Line | _Rect | _Circle | _Text] = field(default_factory=list)

    # --- drawing -------------------------------------------------------------------------------
    def line(
        self,
        points: list[tuple[float, float]],
        color: Color = BLACK,
        width: float = 0.8,
        *,
        dash: bool = False,
    ) -> None:
        if len(points) >= 2:
            self.items.append(_Line(list(points), color, width, dash))

    def rect(self, x: float, y: float, w: float, h: float, fill: Color, stroke: Color | None = None) -> None:
        if h < 0:
            y, h = y + h, -h
        self.items.append(_Rect(x, y, w, h, fill, stroke))

    def circle(self, x: float, y: float, r: float, fill: Color, stroke: Color = BLACK) -> None:
        self.items.append(_Circle(x, y, r, fill, stroke))

    def text(self, x: float, y: float, text: str, size: float = 8.0, *, anchor: Anchor = "start",
             rotate: bool = False, color: Color = BLACK) -> None:  # fmt: skip
        if not is_printable_ascii(text):
            raise ValueError("canvas text must be printable ASCII")
        if text:
            self.items.append(_Text(x, y, text, size, anchor, rotate, color))

    # --- PDF -----------------------------------------------------------------------------------
    def _content(self) -> bytes:
        ops: list[str] = ["q", "1 1 1 rg", f"0 0 {_n(self.width)} {_n(self.height)} re f", "1 J 1 j"]
        for item in self.items:
            if isinstance(item, _Line):
                r, g, b = item.color
                ops.append(f"{_n(r)} {_n(g)} {_n(b)} RG {_n(item.width)} w")
                ops.append("[2 2] 0 d" if item.dash else "[] 0 d")
                x0, y0 = item.points[0]
                path = [f"{_n(x0)} {_n(y0)} m"] + [f"{_n(x)} {_n(y)} l" for x, y in item.points[1:]]
                ops.append(" ".join(path) + " S")
            elif isinstance(item, _Rect):
                r, g, b = item.fill
                ops.append(f"{_n(r)} {_n(g)} {_n(b)} rg")
                box = f"{_n(item.x)} {_n(item.y)} {_n(item.w)} {_n(item.h)} re"
                if item.stroke is not None:
                    sr, sg, sb = item.stroke
                    ops.append(f"{_n(sr)} {_n(sg)} {_n(sb)} RG 0.5 w [] 0 d {box} B")
                else:
                    ops.append(f"{box} f")
            elif isinstance(item, _Circle):
                r, g, b = item.fill
                sr, sg, sb = item.stroke
                k = 0.5523 * item.r
                x, y, rr = item.x, item.y, item.r
                ops.append(f"{_n(r)} {_n(g)} {_n(b)} rg {_n(sr)} {_n(sg)} {_n(sb)} RG 0.5 w [] 0 d")
                ops.append(
                    f"{_n(x + rr)} {_n(y)} m "
                    f"{_n(x + rr)} {_n(y + k)} {_n(x + k)} {_n(y + rr)} {_n(x)} {_n(y + rr)} c "
                    f"{_n(x - k)} {_n(y + rr)} {_n(x - rr)} {_n(y + k)} {_n(x - rr)} {_n(y)} c "
                    f"{_n(x - rr)} {_n(y - k)} {_n(x - k)} {_n(y - rr)} {_n(x)} {_n(y - rr)} c "
                    f"{_n(x + k)} {_n(y - rr)} {_n(x + rr)} {_n(y - k)} {_n(x + rr)} {_n(y)} c B"
                )
            else:
                r, g, b = item.color
                w = text_width(item.text, item.size)
                shift = {"start": 0.0, "middle": w / 2, "end": w}[item.anchor]
                if item.rotate:  # reads bottom to top
                    matrix = f"0 1 -1 0 {_n(item.x)} {_n(item.y - shift)}"
                else:
                    matrix = f"1 0 0 1 {_n(item.x - shift)} {_n(item.y)}"
                ops.append(
                    f"BT {_n(r)} {_n(g)} {_n(b)} rg /F1 {_n(item.size)} Tf {matrix} Tm {_pdf_string(item.text)} Tj ET"
                )
        ops.append("Q")
        return ("\n".join(ops) + "\n").encode("ascii")

    def to_pdf(self, *, title: str = "") -> bytes:
        """One-page PDF 1.4 (streams not compressed, no dates: the same bytes on every computer)."""
        content, (font, clear) = self._content(), _font_file()
        info = "<< /Producer (Orange chart 2)" + (f" /Title {_pdf_string(title)}" if title else "") + " >>"
        objects: list[tuple[str, bytes | None]] = [
            ("<< /Type /Catalog /Pages 2 0 R >>", None),
            ("<< /Type /Pages /Kids [3 0 R] /Count 1 >>", None),
            (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_n(self.width)} {_n(self.height)}] "
             "/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>", None),
            (f"<< /Length {len(content)} >>", content),
            (f"<< /Type /Font /Subtype /Type1 /BaseFont /{_FONT} /Encoding /WinAnsiEncoding /FirstChar 32 "
             f"/LastChar 126 /Widths [{' '.join(map(str, _WIDTHS))}] /FontDescriptor 7 0 R >>", None),
            (info, None),
            (f"<< /Type /FontDescriptor /FontName /{_FONT} /Flags 32 /FontBBox [-529 -284 1353 1148] /ItalicAngle 0 "
             "/Ascent 729 /Descent -216 /CapHeight 729 /XHeight 524 /StemV 93 /FontFile 8 0 R >>", None),
            (f"<< /Length {len(font)} /Length1 {clear} /Length2 {len(font) - clear} /Length3 0 >>", font),
        ]  # fmt: skip
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = []
        for number, (head, stream) in enumerate(objects, start=1):
            offsets.append(len(out))
            out += f"{number} 0 obj\n{head}".encode("ascii")
            if stream is not None:
                out += b"\nstream\n" + stream + b"\nendstream"
            out += b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
        out += b"0000000000 65535 f \n"
        for offset in offsets:
            out += f"{offset:010d} 00000 n \n".encode("ascii")
        out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 6 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode(
            "ascii"
        )
        return bytes(out)

    # --- SVG -----------------------------------------------------------------------------------
    def to_svg(self, *, title: str = "") -> bytes:
        """The same drawing as a standalone SVG (no scripts, no external references)."""
        h = self.height
        parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{_n(self.width)}pt" height="{_n(h)}pt" '
            f'viewBox="0 0 {_n(self.width)} {_n(h)}" font-family="Helvetica, Arial, sans-serif">',
        ]
        if title:
            parts.append(f"<title>{escape(title)}</title>")
        parts.append(f'<rect x="0" y="0" width="{_n(self.width)}" height="{_n(h)}" fill="#FFFFFF"/>')
        for item in self.items:
            if isinstance(item, _Line):
                pts = " ".join(f"{_n(x)},{_n(h - y)}" for x, y in item.points)
                dash = ' stroke-dasharray="2 2"' if item.dash else ""
                parts.append(
                    f'<polyline points="{pts}" fill="none" stroke="{_hex(item.color)}" '
                    f'stroke-width="{_n(item.width)}" stroke-linecap="round" stroke-linejoin="round"{dash}/>'
                )
            elif isinstance(item, _Rect):
                stroke = (
                    f' stroke="{_hex(item.stroke)}" stroke-width="0.5"' if item.stroke is not None else ""
                )
                parts.append(
                    f'<rect x="{_n(item.x)}" y="{_n(h - item.y - item.h)}" width="{_n(item.w)}" '
                    f'height="{_n(item.h)}" fill="{_hex(item.fill)}"{stroke}/>'
                )
            elif isinstance(item, _Circle):
                parts.append(
                    f'<circle cx="{_n(item.x)}" cy="{_n(h - item.y)}" r="{_n(item.r)}" fill="{_hex(item.fill)}" '
                    f'stroke="{_hex(item.stroke)}" stroke-width="0.5"/>'
                )
            else:
                x, y = _n(item.x), _n(h - item.y)
                rotate = f' transform="rotate(-90 {x} {y})"' if item.rotate else ""
                parts.append(
                    f'<text x="{x}" y="{y}" font-size="{_n(item.size)}" text-anchor="{item.anchor}" '
                    f"fill={quoteattr(_hex(item.color))}{rotate}>{escape(item.text)}</text>"
                )
        parts.append("</svg>")
        return ("\n".join(parts) + "\n").encode("utf-8")
