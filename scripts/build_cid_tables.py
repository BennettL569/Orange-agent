#!/usr/bin/env python3
"""Build Orange's CID → Unicode tables of the Adobe character collections
(``packages/orange-core/src/orange_core/pdftext/data/mapping-resources-pdf/<collection>.cidmap``; the
format is in :mod:`orange_core.pdftext.cidmaps`) from Adobe's ToUnicode mapping resources for PDF.

Source: https://github.com/adobe-type-tools/mapping-resources-pdf, tag ``20190401`` (commit
``a709991e67196a87af053e2c16d7a65108613a41``), ``pdf2unicode/Adobe-<Ordering>-UCS2`` (BSD-3-Clause).
TeX Live ships the same files (byte for byte: the sha256 below) under
``texmf-dist/fonts/cmap/adobemapping/mapping-resources-pdf/``; without ``--source`` the script finds
them with ``kpsewhich``. Every source file must have the pinned sha256 (``SOURCES``): a different
release is a deliberate update of this script, ``third_party/mapping-resources-pdf/UPSTREAM.md`` and
the NOTICE.

Usage (from the repository root)::

    uv run --frozen python scripts/build_cid_tables.py                 # TeX Live's copies
    uv run --frozen python scripts/build_cid_tables.py --source DIR    # a checkout of the tag (its root)
    uv run --frozen python scripts/build_cid_tables.py --check         # the committed tables are current

The parser is strict: only ``bfchar`` / ``bfrange`` lines with ``<hex>`` operands (no array form), every
CID mapped once, every destination valid UTF-16 (``<0000>``, which Adobe-KR uses for a few CIDs without
Unicode, is left out: no mapping). The output is deterministic, and ``LICENSE.txt`` (the
upstream ``LICENSE.txt``, verbatim) is copied next to the tables.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "packages" / "orange-core" / "src"))

from orange_core.pdftext.cidmaps import DATA_DIR, decode_table, encode_table  # noqa: E402

UPSTREAM = "https://github.com/adobe-type-tools/mapping-resources-pdf"
TAG = "20190401"
COMMIT = "a709991e67196a87af053e2c16d7a65108613a41"
#: collection → (source file under pdf2unicode/, its sha256 at the tag above)
SOURCES: dict[str, tuple[str, str]] = {
    "Adobe-GB1": ("Adobe-GB1-UCS2", "01ba1aadce97dd9ce49e087aaf2f729e344ee5051f030be888cb5c4fd3827f6c"),
    "Adobe-CNS1": ("Adobe-CNS1-UCS2", "57018b0cadcddc537e995894befd93e63c2917b876e382713931eb6809d648fd"),
    "Adobe-Japan1": ("Adobe-Japan1-UCS2", "0fcc0476db4fedb96426f71c64b611c6a88f431428132f1a877492c820a803b7"),
    "Adobe-Korea1": ("Adobe-Korea1-UCS2", "45bcf869acdcec2507f75836919e589e7137b9f9dbaa8e4975747035024248ef"),
    "Adobe-KR": ("Adobe-KR-UCS2", "829dd0a894da99fd85c5cbe72e2685d585abfdab8fb1f12577ebd7afed7aa3a7"),
}
LICENSE = ("LICENSE.txt", "feb8b068a417681821823ef2e8995072aa111121fa11f8664038f78717f4497c")
_TEXLIVE_REL = Path("fonts") / "cmap" / "adobemapping" / "mapping-resources-pdf"
_HEX = re.compile(r"<([0-9A-Fa-f]+)>")


def _die(msg: str) -> None:
    print(f"build_cid_tables: error: {msg}", file=sys.stderr)
    raise SystemExit(2)


def find_source() -> Path:
    """TeX Live's copy of the mapping resources (``kpsewhich -var-value TEXMFDIST``)."""
    try:
        dist = subprocess.run(["kpsewhich", "-var-value", "TEXMFDIST"], capture_output=True, text=True,
                              check=True, timeout=30).stdout.strip()  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        _die(f"no TeX Live found ({exc}); pass --source with a checkout of {UPSTREAM} at {TAG}")
    folder = Path(dist) / _TEXLIVE_REL
    if not folder.is_dir():
        _die(f"{folder} does not exist; pass --source with a checkout of {UPSTREAM} at {TAG}")
    return folder


def _utf16(hexdigits: str, where: str) -> str:
    if len(hexdigits) % 4:
        raise ValueError(f"{where}: destination <{hexdigits}> is not UTF-16")
    try:
        return bytes.fromhex(hexdigits).decode("utf-16-be")  # strict: a lone surrogate is an error
    except UnicodeDecodeError as exc:
        raise ValueError(f"{where}: destination <{hexdigits}> is not UTF-16 ({exc})") from exc


def parse_ucs2(text: str, name: str) -> tuple[int, str, dict[int, str]]:
    """``(supplement, version, CID → text)`` of an ``Adobe-<Ordering>-UCS2`` mapping resource."""
    supplement = re.search(r"/Supplement\s+(\d+)\s+def", text)
    version = re.search(r"^%%Version:\s*(\S+)", text, re.MULTILINE)
    if supplement is None or version is None:
        raise ValueError(f"{name}: no /Supplement or %%Version")
    mapping: dict[int, str] = {}

    seen: set[int] = set()

    def put(cid: int, value: str, where: str) -> None:
        if not 0 <= cid <= 0xFFFF or cid in seen or not value:
            raise ValueError(f"{where}: CID {cid} out of range, mapped twice or empty")
        seen.add(cid)
        if value != "\x00":  # <0000>: the CID has no Unicode (Adobe-KR has a few)
            mapping[cid] = value

    mode = ""
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        where = f"{name}:{number}"
        if re.fullmatch(r"\d+ beginbfchar", line):
            mode = "char"
        elif re.fullmatch(r"\d+ beginbfrange", line):
            mode = "range"
        elif line in ("endbfchar", "endbfrange"):
            mode = ""
        elif mode and line:
            if "[" in line:
                raise ValueError(f"{where}: array destinations are not supported")
            hexes = _HEX.findall(line)
            if mode == "char":
                if len(hexes) != 2 or _HEX.sub("", line).strip():
                    raise ValueError(f"{where}: not a bfchar line: {line!r}")
                put(int(hexes[0], 16), _utf16(hexes[1], where), where)
            else:
                if len(hexes) != 3 or _HEX.sub("", line).strip():
                    raise ValueError(f"{where}: not a bfrange line: {line!r}")
                lo, hi = int(hexes[0], 16), int(hexes[1], 16)
                first = _utf16(hexes[2], where)
                if hi < lo:
                    raise ValueError(f"{where}: empty range")
                for k in range(hi - lo + 1):
                    last = ord(first[-1]) + k
                    if 0xD800 <= last <= 0xDFFF or last > 0x10FFFF:
                        raise ValueError(f"{where}: the range runs into surrogates or past U+10FFFF")
                    put(lo + k, first[:-1] + chr(last), where)
    if not mapping:
        raise ValueError(f"{name}: no mappings")
    return int(supplement.group(1)), version.group(1), mapping


def build(source: Path) -> dict[str, bytes]:
    """File name → content of every output file (the tables and ``LICENSE.txt``)."""
    out: dict[str, bytes] = {}
    for collection, (file, sha) in SOURCES.items():
        path = source / "pdf2unicode" / file
        try:
            data = path.read_bytes()
        except OSError as exc:
            _die(f"{path}: {exc}")
        digest = hashlib.sha256(data).hexdigest()
        if digest != sha:
            _die(f"{path}: sha256 {digest} is not the pinned {sha} (mapping-resources-pdf {TAG})")
        supplement, version, mapping = parse_ucs2(data.decode("latin-1"), file)
        table = encode_table(collection, supplement, mapping, f"{file} {version} {sha}")
        back = decode_table(table)  # the round trip must be exact
        if dict(back.items()) != mapping or back.supplement != supplement:
            _die(f"{collection}: the table does not decode to the source mapping")
        out[f"{collection}.cidmap"] = table
        print(f"  {collection}: {len(mapping)} CIDs, supplement {supplement}, {file} {version} -> {len(table)} bytes")
    lic = source / LICENSE[0]
    data = lic.read_bytes()
    if hashlib.sha256(data).hexdigest() != LICENSE[1]:
        _die(f"{lic}: not the pinned upstream LICENSE.txt")
    out[LICENSE[0]] = data
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, help="the mapping-resources-pdf folder (default: TeX Live's copy)")
    parser.add_argument("--out", type=Path, default=DATA_DIR, help=f"output folder (default: {DATA_DIR})")
    parser.add_argument("--check", action="store_true", help="compare with the files in --out, write nothing")
    args = parser.parse_args(argv)
    source = args.source.expanduser().resolve() if args.source else find_source()
    print(f"mapping-resources-pdf {TAG} ({COMMIT[:12]}) from {source}")
    files = build(source)
    if args.check:
        stale = [name for name, data in files.items() if not (args.out / name).is_file()
                 or (args.out / name).read_bytes() != data]  # fmt: skip
        if stale:
            print(f"stale or missing in {args.out}: {', '.join(stale)} (run scripts/build_cid_tables.py)")
            return 1
        print(f"ok: {len(files)} files in {args.out} are current")
        return 0
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (args.out / name).write_bytes(data)
    total = sum(len(d) for n, d in files.items() if n.endswith(".cidmap"))
    print(f"wrote {len(files)} files to {args.out} (tables: {total} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
