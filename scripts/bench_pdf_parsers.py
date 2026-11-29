#!/usr/bin/env python3
"""PDF parser comparison harness (plan D8, M0 P2-10). Method and results: docs/dev/PDF-PARSER-BENCH.md.

    # arXiv papers, with their LaTeX sources as the reference (ids: docs/dev/pdf-bench/papers.toml)
    uv run python scripts/bench_pdf_parsers.py fetch --dest ~/orange-bench/arxiv
    uv run --with pypdfium2 --with pdfminer.six python scripts/bench_pdf_parsers.py bench \\
        --input ~/orange-bench/arxiv --out ~/orange-bench/out-arxiv

    # your own PDFs: a folder of *.pdf (no reference: speed, garbage / boilerplate ratio and an
    # HTML side-by-side view). A sub-folder <name>/paper.pdf + <name>/src/*.tex is scored against
    # its LaTeX source like the arXiv papers.
    uv run --with pypdfium2 --with pdfminer.six python scripts/bench_pdf_parsers.py bench \\
        --input ~/papers --out ~/orange-bench/out-mine

    # optional tier-1 parsers (MinerU, Docling) in their own uv environments, outside the repository
    uv run python scripts/bench_pdf_parsers.py setup --root ~/orange-bench/env mineru docling
    uv run ... bench --input ... --out ... --tier1-root ~/orange-bench/env --no-network

Subcommands: ``fetch``, ``setup``, ``run``, ``score``, ``bench`` (= run + score), ``parsers``, and
``worker`` (internal: runs one parser inside the parser's own Python environment).

Design
------
* **Every parser runs in a child process** (``python -I <this file> worker``) of the interpreter that
  has the parser installed: the workspace venv for pypdf / Orange's own path, ``uv run --with`` or a
  separate venv for pypdfium2 / pdfminer.six, a separate uv environment for MinerU / Docling (never
  the workspace lock). The child gets a clean environment (no Orange keys, telemetry switches off:
  ``HF_HUB_DISABLE_TELEMETRY``, ``DO_NOT_TRACK``, ``MINERU_TELEMETRY_DISABLED`` …). ``--no-network``
  additionally runs it in an OS sandbox without outbound network (macOS ``sandbox-exec``; Linux
  ``unshare -rn``), which proves that a parser works offline and sends nothing. Localhost is blocked
  too (a local proxy could forward traffic) unless ``--allow-localhost`` is given, and no proxy is used.
* **Timing**: the worker times import + model initialisation + a warm-up on a generated one-page PDF
  (``startup_s``) separately from each document (``seconds``; s/page = sum of seconds / pages).
  **Peak memory** is the child's ``ru_maxrss`` from ``wait4`` (the largest process of the tree).
* **External parsers** (``--command NAME=TEMPLATE``): any program that turns ``{pdf}`` into text or
  Markdown at ``{out}``. This is the hook for a parser that runs on a server (for example a MinerU or
  GROBID service on a GPU machine): the PDF then leaves this computer, so only use it on purpose.
  Time and memory are measured for the local command only.
* **Reference** (LaTeX source): the main ``.tex`` file (the one with ``\\documentclass`` and
  ``\\begin{document}``, largest after expansion, or ``main`` in papers.toml) with ``\\input`` /
  ``\\include`` expanded (contained in the source folder), comments, ``\\iffalse`` blocks and drawing
  environments removed, ``\\newcommand`` / ``\\def`` / ``\\DeclareMathOperator`` macros expanded (and
  the kernel helpers ``\\@firstoftwo`` / ``\\@secondoftwo`` … that REVTeX's ``\\bibinfo`` uses), the
  ``.bbl`` file put in place of ``\\bibliography``, then converted to plain text. Display equations and
  ``tabular`` cells are collected on the side. Labels, references and citation keys are dropped
  (their rendered numbers are not words).
* **Math linearisation** (reference and LaTeX in parser output alike): symbols as Unicode, structure
  dropped, atoms joined the way a PDF text layer prints them (TeX ignores spaces in math):
  ``p_\\theta(x_t)`` -> ``pθ(xt)``, ``\\mathrm{l o g}`` -> ``log``; a gap only around function names,
  fraction parts, cells, rows and explicit spaces (``\\text`` keeps the spaces it prints, ``\\quad``
  included). So a LaTeX-emitting parser and a text extractor produce the same word tokens for the same
  formula, as far as the extractor keeps a script next to its base.
* **Normalisation** (both sides): Markdown / HTML markup removed (known HTML element names only), LaTeX
  math in parser output (``$…$``, ``$$…$$``, ``\\(…\\)``, ``\\[…\\]``) linearised as above, line-end
  hyphens joined (when the joined word occurs elsewhere in the same output, or the second half starts
  in lower case and not both halves are words of the output), NFKC, case folding, accents stripped.
  Glyph variants of a text layer are unified first: spacing accents (``na¨ıve``, ``Poincar´e``,
  ``ˆx``) removed before NFKC (which would turn them into a space inside the word), dotless ``ı`` /
  ``ȷ`` as ``i`` / ``j``, U+2206 INCREMENT (the glyph "Delta") as U+0394.
  **Tokens** are runs of two or more letters, and single CJK characters (numbers and single letters
  are left out: page, equation and citation numbers are not in the source).

Metrics (per document; summaries are macro averages over documents)
------------------------------------------------------------------
* ``text_recall`` / ``text_precision`` / ``text_f1``: bag-of-tokens overlap with the reference.
  ``text_recall_prose``: recall of the reference without its formulas (about 4 % of the tokens of the
  arXiv corpus come from math): text recovery apart from how a parser prints formulas.
* ``reading_order``: tokens are cut into word trigrams; trigrams that occur exactly once in both texts
  are anchors; the score is the longest increasing subsequence of the anchors' output positions taken in
  reference order, divided by the number of anchors (1.0 = same order; ``None`` below 30 anchors).
* ``math_found`` / ``math_score``: every display-equation line of the reference (≥ 8 symbols after
  canonicalisation: NFKC, symbol synonyms unified, whitespace / braces / ``^ _ &`` removed) is cut into
  chunks of ≤ 48 symbols, each scored with ``rapidfuzz.fuzz.partial_ratio`` against the whole output in
  the same canonical form; the equation's score is the chunk mean. ``math_found`` = share of equations
  scoring ≥ 80. ``math_control`` / ``math_control_score`` are the same against another paper's output by
  the same parser (the chance level of the metric: about 0 for ``math_found``, 35–40 for the score).
  The metric is structure-blind by design (a text layer has no sub- / superscripts): ``x^2``, ``x_2``
  and ``x2`` are the same, so it measures which symbols survive in which order, not whether the
  formula's structure does.
* ``table_cells``: share of reference table cells (≥ 2 visible characters) found in the output
  (whitespace removed, numbers matched on digit boundaries). ``table_rows``: share of reference rows
  with ≥ 2 cells whose cells all appear, in order, on one output line (a Markdown / HTML table row is one
  line). ``tables_structured``: Markdown pipe tables + HTML ``<table>`` elements emitted.
* ``boilerplate``: share of visible characters in repeated page headers / footers (a line among the
  first or last three lines of a page that recurs, digits ignored, on ≥ max(3, 30 %) of the pages), bare
  page numbers there, and the arXiv side stamp.
* ``garbage``: share of visible characters that are ``(cid:N)`` glyph codes, U+FFFD, private-use or
  control characters, letter runs of ≥ 25 letters (missing spaces) or runs of ≥ 6 single letters
  separated by spaces (letter-spaced text). Garbage and boilerplate are measured on the rendered text
  (markup removed, LaTeX math linearised), not on Markdown / LaTeX source.
* Speed (s/page), start-up, peak RSS, install size (tier 0: the files of the distribution and of the
  distributions it requires; tier 1: the whole environment plus downloaded models) and the license
  are reported per parser.

Everything in ``--out`` (extracted text, references, HTML) contains paper content: never commit it.
Commit only papers.toml, this script and the metric-only ``results.json`` / ``results.md``.
"""

from __future__ import annotations

import argparse
import bisect
import contextlib
import gzip
import html
import io
import json
import math
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import tomllib
import unicodedata
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve()
REPO_ROOT = SCRIPT.parent.parent
DEFAULT_PAPERS = REPO_ROOT / "docs" / "dev" / "pdf-bench" / "papers.toml"
RESULTS_SCHEMA_VERSION = 1
USER_AGENT = "Orange-pdf-bench/0.1 (+https://github.com/)"  # no contact data, ever
ARXIV_BASE = "https://export.arxiv.org"
ARXIV_DELAY_S = 3.0  # arXiv API terms: one request every three seconds

# ============================================================================================
# parser registry
# ============================================================================================


@dataclass(frozen=True)
class ParserSpec:
    name: str
    tier: int
    adapter: str  # worker adapter id
    dist: str  # distribution whose version is reported
    license: str
    modules: tuple[str, ...]  # must be importable in the worker's interpreter
    install_dists: tuple[str, ...] = ()  # install size = their files + required deps; () = the whole env
    options: tuple[tuple[str, str], ...] = ()
    env_dir: str = ""  # sub-folder of --tier1-root holding this parser's environment
    output: str = "text"  # text | markdown
    note: str = ""
    slow: bool = False  # left out of the default selection: run it with --parsers NAME


PARSERS: dict[str, ParserSpec] = {
    spec.name: spec
    for spec in (
        ParserSpec(
            "pypdf", 0, "pypdf", "pypdf", "BSD-3-Clause", ("pypdf",), ("pypdf",),
            note="pure Python; page.extract_text()",
        ),
        ParserSpec(
            "pypdfium2", 0, "pypdfium2", "pypdfium2",
            "Apache-2.0 OR BSD-3-Clause (PDFium: BSD-3-Clause; bundled third-party code permissive)",
            ("pypdfium2",), ("pypdfium2",),
            note="PDFium (Chromium's PDF engine) via ctypes; textpage.get_text_bounded()",
        ),
        ParserSpec(
            "pdfminer", 0, "pdfminer", "pdfminer.six", "MIT", ("pdfminer",), ("pdfminer.six",),
            note="pure Python layout analysis; high_level.extract_text() (default LAParams)",
        ),
        ParserSpec(
            "orange", 0, "orange", "orange-core", "Apache-2.0", ("orange_core",),
            note="Orange's knowledge-base path: orange_core.kb.ingest.extract_pdf_pages "
            "(tier-0 extraction + sanitising + line folding)",
        ),
        ParserSpec(
            "mineru-basic", 1, "mineru", "mineru",
            "MinerU Open Source License (Apache-2.0 + extra terms: commercial licence above "
            "100 M MAU or USD 20 M monthly revenue, attribution for online services)",
            ("mineru",), options=(("tier", "basic"),), env_dir="mineru", output="markdown",
            note="MinerU 4 SDK, tier basic (layout / formula / table models), image analysis off",
        ),
        ParserSpec(
            "mineru-standard", 1, "mineru", "mineru",
            "MinerU Open Source License (Apache-2.0 + extra terms)",
            ("mineru",), options=(("tier", "standard"),), env_dir="mineru", output="markdown",
            note="MinerU 4 SDK, tier standard (adds the MinerU2.5 VLM via llama.cpp), image analysis off",
            slow=True,
        ),
        ParserSpec(
            "docling", 1, "docling", "docling", "MIT", ("docling",), env_dir="docling", output="markdown",
            note="Docling standard PDF pipeline (layout + TableFormer), OCR off, no formula model",
        ),
        ParserSpec(
            "docling-formula", 1, "docling", "docling", "MIT", ("docling",),
            options=(("formula", "1"),), env_dir="docling", output="markdown",
            note="Docling with the CodeFormula enrichment model (LaTeX for equations), OCR off",
            slow=True,
        ),
    )
}
TIER0_DEFAULT = ("pypdf", "pypdfium2", "pdfminer", "orange")

#: Pinned component versions for ``setup`` (all released before the workspace's uv exclude-newer cutoff).
SETUP_COMPONENTS: dict[str, dict[str, Any]] = {
    "tier0": {"requirements": ["pypdf==7.1.1", "pypdfium2==5.15.2", "pdfminer.six==20260107"], "models": []},
    "mineru": {
        "requirements": ["mineru==4.2.3"],
        "models": [["mineru-kit", "models", "download", "--tier", "basic"],
                   ["mineru-kit", "models", "download", "--tier", "standard"]],
    },
    "docling": {
        "requirements": ["docling==2.151.1"],
        "models": [["docling-tools", "models", "download", "-o", "{root}/models",
                    "layout", "tableformer", "code_formula"]],
    },
}

#: Switches that keep parser dependencies quiet (plan §5.18). Set for every worker.
TELEMETRY_OFF = {
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
    "DO_NOT_TRACK": "1",
    "MINERU_TELEMETRY_DISABLED": "1",
    "ANONYMIZED_TELEMETRY": "False",
    "SCARF_NO_ANALYTICS": "true",
    "TOKENIZERS_PARALLELISM": "false",
    "PYTHONNOUSERSITE": "1",
}
OFFLINE_ENV = {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "MINERU_MODEL_SOURCE": "local"}
_ENV_KEEP = ("PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE", "SYSTEMROOT", "USERPROFILE")

# ============================================================================================
# worker (runs inside the parser's interpreter: standard library + the parser only)
# ============================================================================================


def minimal_pdf(text: str = "Warm up") -> bytes:
    """A valid one-page PDF showing ``text`` in Helvetica (ASCII only; used for warm-up and tests)."""
    safe = "".join(ch for ch in text if 32 <= ord(ch) < 127).replace("\\", "\\\\")
    safe = safe.replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 24 Tf 72 720 Td ({safe}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _adapter_pypdf(opts: dict[str, str]) -> Callable[[str], list[str]]:
    from pypdf import PdfReader

    def run(pdf: str) -> list[str]:
        reader = PdfReader(pdf)
        return [page.extract_text() or "" for page in reader.pages]

    return run


def _adapter_pypdfium2(opts: dict[str, str]) -> Callable[[str], list[str]]:
    import pypdfium2 as pdfium

    def run(pdf: str) -> list[str]:
        doc = pdfium.PdfDocument(pdf)
        try:
            pages = []
            for index in range(len(doc)):
                page = doc[index]
                textpage = page.get_textpage()
                pages.append(textpage.get_text_bounded())
                textpage.close()
                page.close()
            return pages
        finally:
            doc.close()

    return run


def _adapter_pdfminer(opts: dict[str, str]) -> Callable[[str], list[str]]:
    from pdfminer.high_level import extract_text

    def run(pdf: str) -> list[str]:
        pages = extract_text(pdf).split("\x0c")
        if pages and not pages[-1].strip():
            pages.pop()  # the converter ends every page with a form feed
        return pages

    return run


def _adapter_orange(opts: dict[str, str]) -> Callable[[str], list[str]]:
    from orange_core.kb.ingest import extract_pdf_pages

    def run(pdf: str) -> list[str]:
        pages, _title = extract_pdf_pages(Path(pdf))
        return pages

    return run


def _adapter_mineru(opts: dict[str, str]) -> Callable[[str], list[str]]:
    from mineru.parser import MinerUParser

    parser = MinerUParser(tier=opts.get("tier", "basic"), parse_mode="auto", image_analysis=False)

    def run(pdf: str) -> list[str]:
        result = parser.parse(pdf)
        return _mineru_pages(result)

    return run


def _mineru_pages(result: Any) -> list[str]:
    """Per-page Markdown of a MinerU ``ParseResult`` (whole document as one page if that fails)."""
    try:
        from mineru.render import render_markdown

        middle = result.middle_json
        pages = [render_markdown(middle.model_copy(update={"pages": [page]})) for page in list(middle.pages)]
        if pages:
            return pages
    except Exception as exc:  # pragma: no cover - depends on the MinerU version
        print(f"per-page markdown failed ({type(exc).__name__}: {exc}); using the whole document", file=sys.stderr)
    return [result.markdown()]


def _adapter_docling(opts: dict[str, str]) -> Callable[[str], list[str]]:
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    options = PdfPipelineOptions()
    options.do_ocr = False  # born-digital papers: the text layer is used
    options.do_table_structure = True
    options.do_formula_enrichment = opts.get("formula") == "1"
    artifacts = os.environ.get("DOCLING_ARTIFACTS_PATH")
    if artifacts:
        options.artifacts_path = artifacts
    converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})

    def run(pdf: str) -> list[str]:
        document = converter.convert(pdf).document
        numbers = sorted(document.pages)
        if not numbers:
            return [document.export_to_markdown()]
        return [document.export_to_markdown(page_no=number) for number in numbers]

    return run


def _adapter_selftest(opts: dict[str, str]) -> Callable[[str], list[str]]:
    """Harness self-test only: a file containing ``CRASH`` kills the worker, ``HANG`` never returns."""

    def run(pdf: str) -> list[str]:
        data = Path(pdf).read_bytes()
        if b"CRASH" in data:
            os._exit(9)
        if b"HANG" in data:
            time.sleep(3600)
        return [f"{len(data)} bytes"]

    return run


ADAPTERS: dict[str, Callable[[dict[str, str]], Callable[[str], list[str]]]] = {
    "_selftest": _adapter_selftest,
    "pypdf": _adapter_pypdf,
    "pypdfium2": _adapter_pypdfium2,
    "pdfminer": _adapter_pdfminer,
    "orange": _adapter_orange,
    "mineru": _adapter_mineru,
    "docling": _adapter_docling,
}


def _dist_version(name: str) -> str:
    from importlib import metadata

    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return ""


def _requirement_applies(marker: str) -> bool | None:
    """Whether a requirement's environment marker holds here (``None``: cannot tell without
    ``packaging``, which the worker's interpreter need not have)."""
    if not marker.strip():
        return True
    if re.search(r"\bextra\b", marker):
        return False  # optional extras are not part of the install
    try:
        from packaging.markers import Marker
    except ImportError:
        return None
    try:
        return bool(Marker(marker).evaluate())
    except Exception:
        return None


def dist_closure(names: Sequence[str]) -> list[str]:
    """The given distributions and, recursively, the installed distributions they require
    (``Requires-Dist`` without extras), in discovery order."""
    from importlib import metadata

    found: dict[str, str] = {}
    queue = list(names)
    while queue:
        name = queue.pop(0)
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in found:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue  # not installed: a requirement whose marker does not hold here
        found[key] = dist.metadata["Name"] or name
        for requirement in dist.requires or ():
            spec, _, marker = requirement.partition(";")
            if _requirement_applies(marker) is False:
                continue
            m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
            if m:
                queue.append(m.group(1))
    return list(found.values())


def _dist_bytes(names: Sequence[str]) -> int:
    """Bytes of the installed files (RECORD) of the given distributions."""
    from importlib import metadata

    total = 0
    for name in names:
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        for file in dist.files or ():
            try:
                total += Path(str(dist.locate_file(file))).stat().st_size
            except OSError:
                continue
    return total


def _tree_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).lstat().st_size
            except OSError:
                continue
    return total


def _model_dirs() -> list[Path]:
    dirs = []
    for var in ("MINERU_HOME", "HF_HOME", "DOCLING_ARTIFACTS_PATH", "MODELSCOPE_CACHE"):
        value = os.environ.get(var)
        if value and Path(value).is_dir():
            dirs.append(Path(value))
    return dirs


def _install_info(spec: ParserSpec | None) -> dict[str, Any]:
    if spec is None:
        return {}
    if spec.install_dists:
        dists = dist_closure(spec.install_dists)
        return {"install_bytes": _dist_bytes(dists), "install_scope": "distributions", "install_dists": dists}
    if spec.tier == 0:
        return {}
    env = Path(sys.prefix)
    models = {str(d): _tree_bytes(d) for d in _model_dirs()}
    return {"install_bytes": _tree_bytes(env), "install_scope": "environment", "models_bytes": sum(models.values()),
            "model_dirs": sorted(models)}


def worker_main(args: argparse.Namespace) -> int:
    """Run one parser over a list of PDFs, writing ``<out>/<doc>.txt`` and JSON events."""
    spec = PARSERS.get(args.parser)
    adapter_id = args.adapter or (spec.adapter if spec else args.parser)
    opts = dict(spec.options) if spec else {}
    for item in args.option or ():
        key, _, value = item.partition("=")
        opts[key] = value
    docs = json.loads(Path(args.docs).read_text(encoding="utf-8"))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(args.events, "a", encoding="utf-8") as events:

        def emit(**record: Any) -> None:
            events.write(json.dumps(record, ensure_ascii=False) + "\n")
            events.flush()

        started = time.perf_counter()
        try:
            run = ADAPTERS[adapter_id](opts)
            init_s = time.perf_counter() - started
            warm = out_dir / ".warmup.pdf"
            warm.write_bytes(minimal_pdf("Warm up page"))
            warm_error = ""
            try:
                run(str(warm))
            except Exception as exc:
                warm_error = f"{type(exc).__name__}: {str(exc)[:300]}"
            finally:
                warm.unlink(missing_ok=True)
        except Exception as exc:
            emit(event="startup_failed", error=f"{type(exc).__name__}: {str(exc)[:500]}")
            return 3
        emit(
            event="ready",
            startup_s=round(time.perf_counter() - started, 3),
            init_s=round(init_s, 3),
            warmup_error=warm_error,
            version=_dist_version(spec.dist if spec else adapter_id),
            python=sys.version.split()[0],
            **_install_info(spec),
        )
        for doc in docs:
            emit(event="start", doc=doc["id"])
            t0 = time.perf_counter()
            error = ""
            pages: list[str] = []
            try:
                # a form feed inside one page's text would split the page; it is not text either
                pages = [str(p).replace("\x0c", "�") for p in run(doc["pdf"])]
            except Exception as exc:
                error = f"{type(exc).__name__}: {str(exc)[:500]}"
            seconds = time.perf_counter() - t0
            text = "\x0c".join(pages)
            (out_dir / f"{doc['id']}.txt").write_text(text, encoding="utf-8")
            emit(event="done", doc=doc["id"], ok=not error, error=error, seconds=round(seconds, 4),
                 pages_out=len(pages), chars=len(text))
    return 0


# ============================================================================================
# runner (spawns workers; measures wall time and peak memory)
# ============================================================================================


def _maxrss_bytes(ru_maxrss: int) -> int:
    return ru_maxrss if sys.platform == "darwin" else ru_maxrss * 1024


def network_sandbox_prefix(*, allow_localhost: bool = False) -> list[str]:
    """Command prefix that denies all outbound IP traffic; [] if unsupported.

    Localhost is denied too unless ``allow_localhost``: a proxy on this computer (macOS system proxy
    at 127.0.0.1, which Python's urllib / requests pick up on their own) would otherwise forward the
    traffic. On Linux the new network namespace has a loopback of its own, so the host's proxy is
    out of reach either way."""
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        profile = "(version 1)(allow default)(deny network-outbound (remote ip))"
        if allow_localhost:
            profile += '(allow network-outbound (remote ip "localhost:*"))'
        return ["sandbox-exec", "-p", profile]
    if sys.platform.startswith("linux") and shutil.which("unshare"):
        return ["unshare", "-rn"]
    return []


def worker_env(extra: dict[str, str], *, offline: bool, no_network: bool = False) -> dict[str, str]:
    env = {key: os.environ[key] for key in _ENV_KEEP if key in os.environ}
    env.update(TELEMETRY_OFF)
    if offline:
        env.update(OFFLINE_ENV)
    if no_network:
        env.update(NO_PROXY="*", no_proxy="*")  # never use the system proxy (it may live on localhost)
    env.update(extra)
    return env


@dataclass
class ParserConfig:
    name: str
    python: str = ""  # interpreter for adapter workers
    command: str = ""  # external command template (``{pdf}``, ``{out}``)
    env: dict[str, str] = field(default_factory=dict)
    spec: ParserSpec | None = None


@dataclass
class Doc:
    id: str
    pdf: Path
    src: Path | None = None
    group: str = ""
    title: str = ""
    main: str = ""
    pages: int | None = None


def _read_events(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a line cut by a crash
    return events


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        proc.kill()


class _WorkerDeadline:
    """Kill time of a worker: ``startup_timeout`` until it is ready, then ``doc_timeout`` per document
    (the clock restarts at every ``ready`` / ``start`` event)."""

    def __init__(self, events_path: Path, startup_timeout: float, doc_timeout: float) -> None:
        self.events_path = events_path
        self.startup_timeout = startup_timeout
        self.doc_timeout = doc_timeout
        self.started = time.monotonic()
        self.marks = 0
        self.since = self.started

    def __call__(self) -> float:
        events = _read_events(self.events_path)
        marks = sum(1 for e in events if e.get("event") in ("ready", "start"))
        if not marks:
            return self.started + self.startup_timeout
        if marks != self.marks:
            self.marks, self.since = marks, time.monotonic()
        return self.since + self.doc_timeout


def _wait(proc: subprocess.Popen[bytes], deadline: Callable[[], float]) -> tuple[int, int, bool]:
    """Wait for ``proc`` via ``wait4``; kill it once ``time.monotonic() > deadline()``.

    Returns ``(exit_code, peak_rss_bytes, timed_out)``."""
    timed_out = False
    while True:
        pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
        if pid == proc.pid:
            code = os.waitstatus_to_exitcode(status)
            proc.returncode = code
            return code, _maxrss_bytes(usage.ru_maxrss), timed_out
        if not timed_out and time.monotonic() > deadline():
            timed_out = True
            _kill_tree(proc)
        time.sleep(0.1)


def run_worker_parser(
    cfg: ParserConfig, docs: list[Doc], run_dir: Path, *, doc_timeout: float, startup_timeout: float,
    offline: bool, no_network: bool, allow_localhost: bool = False,
) -> dict[str, Any]:
    """Run an adapter parser over ``docs`` (restarting after a crash); returns the run summary."""
    run_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict[str, Any]] = {}
    attempts: list[dict[str, Any]] = []
    ready: dict[str, Any] = {}
    remaining = list(docs)
    prefix = network_sandbox_prefix(allow_localhost=allow_localhost) if no_network else []
    if no_network and not prefix:
        raise SystemExit("--no-network: no network sandbox available on this system (sandbox-exec / unshare)")
    attempt = 0
    while remaining:
        attempt += 1
        listing = run_dir / f".docs-{attempt}.json"
        listing.write_text(json.dumps([{"id": d.id, "pdf": str(d.pdf)} for d in remaining]), encoding="utf-8")
        events_path = run_dir / f"events-{attempt}.jsonl"
        events_path.unlink(missing_ok=True)
        cmd = [*prefix, cfg.python, "-I", str(SCRIPT), "worker", "--parser", cfg.name,
               "--docs", str(listing), "--out-dir", str(run_dir), "--events", str(events_path)]
        if cfg.spec is not None:
            cmd += ["--adapter", cfg.spec.adapter, *(f"--option={k}={v}" for k, v in cfg.spec.options)]
        t_start = time.monotonic()
        with open(run_dir / "worker.log", "ab") as log:
            proc = subprocess.Popen(cmd, env=worker_env(cfg.env, offline=offline, no_network=no_network),
                                    stdout=log, stderr=log,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
            code, rss, timed_out = _wait(proc, _WorkerDeadline(events_path, startup_timeout, doc_timeout))
        wall = time.monotonic() - t_start
        events = _read_events(events_path)
        for event in events:
            if event.get("event") == "ready" and not ready:
                ready = {k: v for k, v in event.items() if k != "event"}
            if event.get("event") == "done":
                results[event["doc"]] = event
        attempts.append({"attempt": attempt, "exit_code": code, "timed_out": timed_out,
                         "wall_s": round(wall, 2), "peak_rss_bytes": rss})
        failed_startup = next((e for e in events if e.get("event") == "startup_failed"), None)
        if failed_startup or not any(e.get("event") == "ready" for e in events):
            reason = failed_startup["error"] if failed_startup else (
                "startup timeout" if timed_out else f"worker exited with {code} before it was ready")
            for doc in remaining:
                results.setdefault(doc.id, {"doc": doc.id, "ok": False, "error": f"startup: {reason}"})
            break
        in_progress = [e["doc"] for e in events if e.get("event") == "start" and e["doc"] not in results]
        for doc_id in in_progress:
            why = "timeout" if timed_out else f"worker crashed (exit {code})"
            results[doc_id] = {"doc": doc_id, "ok": False, "error": why}
        progressed = any(d.id in results for d in remaining)
        remaining = [d for d in remaining if d.id not in results]
        if remaining and not progressed:  # the worker died between documents: do not retry forever
            for doc in remaining:
                results[doc.id] = {"doc": doc.id, "ok": False, "error": f"worker exited with {code}"}
            break
    summary = {
        "parser": cfg.name, "python": cfg.python, "network_sandbox": bool(prefix),
        "localhost_allowed": bool(prefix) and allow_localhost, "offline": offline,
        "attempts": attempts, "peak_rss_bytes": max((a["peak_rss_bytes"] for a in attempts), default=0),
        "wall_s": round(sum(a["wall_s"] for a in attempts), 2), **ready,
    }
    (run_dir / "run.json").write_text(json.dumps({"summary": summary, "docs": results}, indent=1), encoding="utf-8")
    return {"summary": summary, "docs": results}


def run_command_parser(
    cfg: ParserConfig, docs: list[Doc], run_dir: Path, *, doc_timeout: float, offline: bool, no_network: bool,
    allow_localhost: bool = False,
) -> dict[str, Any]:
    """Run an external command once per document (``{pdf}`` / ``{out}`` placeholders, no shell)."""
    run_dir.mkdir(parents=True, exist_ok=True)
    prefix = network_sandbox_prefix(allow_localhost=allow_localhost) if no_network else []
    if no_network and not prefix:
        raise SystemExit("--no-network: no network sandbox available on this system (sandbox-exec / unshare)")
    results: dict[str, dict[str, Any]] = {}
    peak = 0
    wall_total = 0.0
    with open(run_dir / "worker.log", "ab") as log:
        for doc in docs:
            out = run_dir / f"{doc.id}.txt"
            out.unlink(missing_ok=True)
            argv = [part.replace("{pdf}", str(doc.pdf)).replace("{out}", str(out))
                    for part in shlex.split(cfg.command)]
            t0 = time.monotonic()
            proc = subprocess.Popen([*prefix, *argv], env=worker_env(cfg.env, offline=offline, no_network=no_network),
                                    stdout=log,
                                    stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
            code, rss, timed_out = _wait(proc, lambda t0=t0: t0 + doc_timeout)
            seconds = time.monotonic() - t0
            wall_total += seconds
            peak = max(peak, rss)
            text = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
            error = "timeout" if timed_out else (f"exit {code}" if code else ("" if out.exists() else "no output"))
            results[doc.id] = {"doc": doc.id, "ok": not error, "error": error, "seconds": round(seconds, 4),
                               "pages_out": text.count("\x0c") + 1 if text else 0, "chars": len(text)}
    summary = {"parser": cfg.name, "command": cfg.command, "network_sandbox": bool(prefix),
               "localhost_allowed": bool(prefix) and allow_localhost, "offline": offline,
               "peak_rss_bytes": peak, "wall_s": round(wall_total, 2), "startup_s": None,
               "note": "external command: time and memory of the local process only"}
    (run_dir / "run.json").write_text(json.dumps({"summary": summary, "docs": results}, indent=1), encoding="utf-8")
    return {"summary": summary, "docs": results}


def python_has_modules(python: str, modules: Sequence[str]) -> bool:
    code = "import importlib.util,sys;sys.exit(0 if all(importlib.util.find_spec(m) for m in sys.argv[1:]) else 1)"
    try:
        done = subprocess.run([python, "-I", "-c", code, *modules], capture_output=True, timeout=60,
                              env=worker_env({}, offline=True))
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


# ============================================================================================
# corpus
# ============================================================================================

_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_id(raw: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", raw).strip("._") or "doc"
    return cleaned[:120]


@dataclass
class Paper:
    id: str
    group: str = ""
    topic: str = ""
    title: str = ""
    main: str = ""


def load_papers(path: Path) -> list[Paper]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    papers = []
    for item in data.get("paper", []):
        papers.append(Paper(id=str(item["id"]), group=str(item.get("group", "")), topic=str(item.get("topic", "")),
                            title=str(item.get("title", "")), main=str(item.get("main", ""))))
    return papers


def discover_docs(input_dir: Path, papers: list[Paper] | None = None) -> list[Doc]:
    """``<input>/<name>/paper.pdf`` (+ optional ``src/``) and ``<input>/*.pdf``, sorted by id."""
    meta = {safe_id(p.id): p for p in papers or []}
    docs: list[Doc] = []
    seen: set[str] = set()
    for entry in sorted(input_dir.iterdir(), key=lambda p: p.name):
        if entry.is_dir() and (entry / "paper.pdf").is_file():
            pdf, src = entry / "paper.pdf", (entry / "src" if (entry / "src").is_dir() else None)
        elif entry.is_file() and entry.suffix.lower() == ".pdf":
            pdf, src = entry, None
        else:
            continue
        doc_id = safe_id(entry.name if entry.is_dir() else entry.stem)
        base, n = doc_id, 2
        while doc_id in seen:
            doc_id, n = f"{base}-{n}", n + 1
        seen.add(doc_id)
        paper = meta.get(doc_id)
        docs.append(Doc(id=doc_id, pdf=pdf, src=src, group=paper.group if paper else "",
                        title=paper.title if paper else "", main=paper.main if paper else ""))
    return docs


def count_pages(pdf: Path) -> int | None:
    try:
        from pypdf import PdfReader

        return len(PdfReader(str(pdf)).pages)
    except Exception:
        pass
    try:
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(str(pdf))
        try:
            return len(doc)
        finally:
            doc.close()
    except Exception:
        return None


# ============================================================================================
# LaTeX -> reference text
# ============================================================================================

_CS_RE = re.compile(r"\\([A-Za-z@]+\*?|.)", re.DOTALL)


def _match_brace(s: str, i: int) -> int:
    """Index just past the group opened by ``s[i] == '{'`` (``len(s)`` when unbalanced)."""
    depth, n, j = 0, len(s), i
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return n


def _match_bracket(s: str, i: int) -> int:
    """Index just past the optional argument opened by ``s[i] == '['``."""
    n, j = len(s), i + 1
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            j = _match_brace(s, j)
            continue
        if c == "]":
            return j + 1
        j += 1
    return n


def _skip_ws(s: str, i: int) -> int:
    n = len(s)
    while i < n and s[i] in " \t\n\r":
        i += 1
    return i


def _read_arg(s: str, i: int) -> tuple[str, int]:
    """One argument: a brace group's content, a control sequence or a single character."""
    j = _skip_ws(s, i)
    if j >= len(s):
        return "", j
    if s[j] == "{":
        end = _match_brace(s, j)
        return s[j + 1 : end - 1], end
    if s[j] == "\\":
        m = _CS_RE.match(s, j)
        assert m is not None
        return m.group(0), m.end()
    return s[j], j + 1


def _read_opt(s: str, i: int, *, spaces: bool = True) -> tuple[str | None, int]:
    j = _skip_ws(s, i) if spaces else i
    if j < len(s) and s[j] == "[":
        end = _match_bracket(s, j)
        return s[j + 1 : end - 1], end
    return None, i


def _skip_opts(s: str, i: int) -> int:
    while True:
        opt, j = _read_opt(s, i)
        if opt is None:
            return i
        i = j


def _comment_index(line: str) -> int | None:
    i = line.find("%")
    while i != -1:
        k, backslashes = i - 1, 0
        while k >= 0 and line[k] == "\\":
            backslashes += 1
            k -= 1
        if backslashes % 2 == 0:
            return i
        i = line.find("%", i + 1)
    return None


def strip_comments(tex: str) -> str:
    """Remove ``%`` comments (a comment also eats its line break and the next line's indentation,
    as in TeX)."""
    out = []
    joined = False
    for line in tex.split("\n"):
        if joined:
            line = line.lstrip(" \t")
        idx = _comment_index(line)
        joined = idx is not None
        out.append(line + "\n" if idx is None else line[:idx])
    text = "".join(out)
    text = re.sub(r"\\iffalse\b.*?\\fi\b", " ", text, flags=re.DOTALL)
    text = re.sub(r"\\begin\{comment\}.*?\\end\{comment\}", " ", text, flags=re.DOTALL)
    return text


def read_tex(path: Path) -> str:
    data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    cut = re.search(r"^[ \t]*\\endinput\b", text, flags=re.MULTILINE)
    return text[: cut.start()] if cut else text


_INPUT_RE = re.compile(
    r"\\(?:input|include|subfile)(?![A-Za-z@])\s*(?:\{([^{}]*)\}|([^\s{}\\]+))"
    r"|\\(?:sub)?import\*?\s*\{([^{}]*)\}\s*\{([^{}]*)\}"
)


def _contained(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _resolve_tex(root: Path, name: str) -> Path | None:
    name = name.strip().strip('"')
    if not name:
        return None
    for cand in (name, name + ".tex"):
        path = root / cand
        if path.is_file() and _contained(root, path):
            return path
    return None


def expand_inputs(text: str, root: Path, *, depth: int = 0, warnings: list[str] | None = None) -> str:
    """Inline ``\\input`` / ``\\include`` / ``\\subfile`` / ``\\import`` (files inside ``root`` only)."""
    if depth > 12:
        return text

    def repl(m: re.Match[str]) -> str:
        name = m.group(1) or m.group(2) or ((m.group(3) or "") + (m.group(4) or ""))
        path = _resolve_tex(root, name or "")
        if path is None:
            if warnings is not None and not (name or "").endswith((".pdf_tex", ".tikz", ".pgf", ".bbl")):
                warnings.append(f"missing input: {name}")
            return " "
        inner = strip_comments(read_tex(path))
        return " " + expand_inputs(inner, root, depth=depth + 1, warnings=warnings) + " "

    return _INPUT_RE.sub(repl, text)


def find_main_tex(src: Path, preferred: str = "") -> Path | None:
    """The main file: ``preferred`` if given, else the largest expanded file with ``\\documentclass``
    and ``\\begin{document}``."""
    if preferred:
        path = src / preferred
        return path if path.is_file() else None
    best: tuple[int, str, Path] | None = None
    for path in sorted(src.rglob("*.tex")):
        if not _contained(src, path):
            continue
        text = strip_comments(read_tex(path))
        if "\\documentclass" not in text or "\\begin{document}" not in text:
            continue
        size = len(expand_inputs(text, path.parent))
        key = (size, path.name, path)
        if best is None or key[:2] > best[:2]:
            best = key
    return best[2] if best else None


@dataclass
class Macro:
    nargs: int
    default: str | None
    body: str


_DEF_RE = re.compile(
    r"\\(newcommand|renewcommand|providecommand|DeclareRobustCommand|DeclareMathOperator|newtheorem|"
    r"newenvironment|renewenvironment|newcolumntype|def|gdef|edef|xdef|let)(?![A-Za-z@])\*?"
)


def collect_macros(text: str) -> tuple[str, dict[str, Macro], dict[str, str], dict[str, tuple[int, str, str]]]:
    """Remove macro / theorem / environment definitions; return the text and what they defined."""
    macros: dict[str, Macro] = {}
    theorems: dict[str, str] = {}
    envs: dict[str, tuple[int, str, str]] = {}
    out: list[str] = []
    pos = 0
    while True:
        m = _DEF_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        out.append(text[pos : m.start()])
        kind = m.group(1)
        j = m.end()
        try:
            if kind in ("newcommand", "renewcommand", "providecommand", "DeclareRobustCommand"):
                name, j = _read_arg(text, j)
                name = name.strip()
                n_opt, j = _read_opt(text, j)
                default, j = _read_opt(text, j) if n_opt is not None else (None, j)
                body, j = _read_arg(text, j)
                nargs = int(n_opt) if n_opt and n_opt.strip().isdigit() else 0
                if name.startswith("\\") and (kind != "providecommand" or name[1:] not in macros):
                    macros[name[1:]] = Macro(nargs, default, body)
            elif kind == "DeclareMathOperator":
                name, j = _read_arg(text, j)
                body, j = _read_arg(text, j)
                if name.strip().startswith("\\"):
                    macros[name.strip()[1:]] = Macro(0, None, "\\operatorname{" + body + "}")
            elif kind in ("def", "gdef", "edef", "xdef"):
                name, j = _read_arg(text, j)
                brace = text.find("{", j)
                if brace < 0:
                    raise ValueError
                params = text[j:brace]
                end = _match_brace(text, brace)
                body = text[brace + 1 : end - 1]
                j = end
                if name.startswith("\\") and re.fullmatch(r"\s*(?:#\d\s*)*", params):
                    macros[name[1:]] = Macro(params.count("#"), None, body)
            elif kind == "let":
                name, j = _read_arg(text, j)
                k = _skip_ws(text, j)
                if k < len(text) and text[k] == "=":
                    k += 1
                target, j = _read_arg(text, k)
                if name.startswith("\\") and target.startswith("\\") and target not in ("\\relax", "\\undefined"):
                    macros[name[1:]] = macros.get(target[1:], Macro(0, None, target))
            elif kind == "newtheorem":
                env, j = _read_arg(text, j)
                _, j = _read_opt(text, j)
                label, j = _read_arg(text, j)
                _, j = _read_opt(text, j)
                theorems[env.strip()] = label
            elif kind in ("newenvironment", "renewenvironment"):
                env, j = _read_arg(text, j)
                n_opt, j = _read_opt(text, j)
                if n_opt is not None:
                    _, j = _read_opt(text, j)
                begin, j = _read_arg(text, j)
                end_code, j = _read_arg(text, j)
                nargs = int(n_opt) if n_opt and n_opt.strip().isdigit() else 0
                envs[env.strip()] = (nargs, begin, end_code)
            elif kind == "newcolumntype":
                _, j = _read_arg(text, j)
                _, j = _read_opt(text, j)
                _, j = _read_arg(text, j)
        except (ValueError, AssertionError):
            j = m.end()
        pos = max(j, m.end())
    return "".join(out), macros, theorems, envs


def expand_macros(text: str, macros: dict[str, Macro], *, passes: int = 12, limit: int = 8_000_000) -> str:
    """Expand user macros (arguments ``#1``…``#9``, optional first argument)."""
    if not macros:
        return text
    names = sorted(macros, key=len, reverse=True)
    pattern = re.compile(r"\\(" + "|".join(re.escape(n) for n in names) + r")(?![A-Za-z@])")
    for _ in range(passes):
        out: list[str] = []
        i, changed = 0, False
        while True:
            m = pattern.search(text, i)
            if not m:
                out.append(text[i:])
                break
            out.append(text[i : m.start()])
            macro = macros[m.group(1)]
            j = m.end()
            args: list[str] = []
            if macro.nargs:
                first = 0
                if macro.default is not None:
                    opt, j2 = _read_opt(text, j, spaces=False)
                    args.append(opt if opt is not None else macro.default)
                    j, first = j2, 1
                for _ in range(macro.nargs - first):
                    arg, j = _read_arg(text, j)
                    args.append(arg)
            body = macro.body
            for index in range(len(args), 0, -1):
                body = body.replace(f"#{index}", args[index - 1])
            if body.startswith("\\") and re.fullmatch(r"\\[A-Za-z@]+", body) and j < len(text) and text[j].isalpha():
                body += " "  # keep "\alpha" from swallowing the following letters
            out.append(body)
            i, changed = j, True
        text = "".join(out)
        if not changed or len(text) > limit:
            break
    return text


# --- math ---------------------------------------------------------------------------------------

MATH_SYMBOLS: dict[str, str] = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ϵ", "varepsilon": "ε", "zeta": "ζ",
    "eta": "η", "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ", "varkappa": "ϰ", "lambda": "λ",
    "mu": "μ", "nu": "ν", "xi": "ξ", "omicron": "ο", "pi": "π", "varpi": "ϖ", "rho": "ρ", "varrho": "ϱ",
    "sigma": "σ", "varsigma": "ς", "tau": "τ", "upsilon": "υ", "phi": "ϕ", "varphi": "φ", "chi": "χ",
    "psi": "ψ", "omega": "ω", "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π",
    "Sigma": "Σ", "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω", "varGamma": "Γ", "varDelta": "Δ",
    "varTheta": "Θ", "varLambda": "Λ", "varSigma": "Σ", "varPhi": "Φ", "varPsi": "Ψ", "varOmega": "Ω",
    "sum": "∑", "prod": "∏", "coprod": "∐", "int": "∫", "iint": "∬", "iiint": "∭", "oint": "∮",
    "partial": "∂", "nabla": "∇", "infty": "∞", "pm": "±", "mp": "∓", "times": "×", "div": "÷",
    "cdot": "·", "cdotp": "·", "bullet": "•", "circ": "∘", "star": "⋆", "ast": "∗", "oplus": "⊕",
    "ominus": "⊖", "otimes": "⊗", "odot": "⊙", "oslash": "⊘", "cdots": "⋯", "ldots": "…", "dots": "…",
    "dotsc": "…", "dotsb": "⋯", "vdots": "⋮", "ddots": "⋱", "leq": "≤", "le": "≤", "leqslant": "≤",
    "geq": "≥", "ge": "≥", "geqslant": "≥", "neq": "≠", "ne": "≠", "approx": "≈", "sim": "∼",
    "simeq": "≃", "cong": "≅", "equiv": "≡", "propto": "∝", "ll": "≪", "gg": "≫", "prec": "≺",
    "succ": "≻", "preceq": "⪯", "succeq": "⪰", "lesssim": "≲", "gtrsim": "≳", "doteq": "≐",
    "triangleq": "≜", "coloneqq": "≔", "coloneq": "≔", "in": "∈", "notin": "∉", "ni": "∋",
    "subset": "⊂", "subseteq": "⊆", "supset": "⊃", "supseteq": "⊇", "cup": "∪", "cap": "∩",
    "bigcup": "⋃", "bigcap": "⋂", "setminus": "∖", "emptyset": "∅", "varnothing": "∅", "forall": "∀",
    "exists": "∃", "nexists": "∄", "neg": "¬", "lnot": "¬", "wedge": "∧", "land": "∧", "vee": "∨",
    "lor": "∨", "bigwedge": "⋀", "bigvee": "⋁", "to": "→", "rightarrow": "→", "longrightarrow": "→",
    "leftarrow": "←", "gets": "←", "longleftarrow": "←", "leftrightarrow": "↔", "Rightarrow": "⇒",
    "Longrightarrow": "⇒", "implies": "⇒", "Leftarrow": "⇐", "Leftrightarrow": "⇔", "iff": "⇔",
    "mapsto": "↦", "longmapsto": "↦", "uparrow": "↑", "downarrow": "↓", "hookrightarrow": "↪",
    "rightharpoonup": "⇀", "prime": "′", "langle": "⟨", "rangle": "⟩", "lfloor": "⌊", "rfloor": "⌋",
    "lceil": "⌈", "rceil": "⌉", "mid": "|", "vert": "|", "lvert": "|", "rvert": "|", "Vert": "‖",
    "lVert": "‖", "rVert": "‖", "parallel": "‖", "perp": "⊥", "top": "⊤", "bot": "⊥", "ell": "ℓ",
    "hbar": "ℏ", "Re": "ℜ", "Im": "ℑ", "aleph": "ℵ", "wp": "℘", "angle": "∠", "triangle": "△",
    "square": "□", "Box": "□", "diamond": "⋄", "dagger": "†", "ddagger": "‡", "S": "§", "degree": "°",
    "colon": ":", "backslash": "\\", "lbrace": "{", "rbrace": "}", "lbrack": "[", "rbrack": "]",
    "sqcup": "⊔", "uplus": "⊎", "bigoplus": "⊕", "bigotimes": "⊗", "smallsetminus": "∖", "checkmark": "✓",
    "intercal": "⊺", "dag": "†", "ddag": "‡", "textdegree": "°", "copyright": "©",
}
_MATH_FUNCTIONS = frozenset(
    "sin cos tan cot sec csc arcsin arccos arctan sinh cosh tanh coth log ln lg exp max min sup inf lim "
    "liminf limsup arg det dim ker deg gcd hom Pr mod bmod tr Tr diag sgn rank".split()
)
#: text-mode commands: their argument is set as text, spaces included
_MATH_TEXT_COMMANDS = frozenset("text textrm textit textbf textsf texttt textnormal textup mbox hbox".split())
#: operator names: a word set apart from its neighbours like ``\log``
_MATH_OPERATOR_COMMANDS = frozenset("operatorname operatornamewithlimits".split())
#: math-mode font / accent commands: their argument is ordinary math (spaces in it are ignored)
_MATH_FORMAT_COMMANDS = frozenset(
    "mathrm mathbf mathit mathsf mathtt mathcal mathbb mathfrak mathscr mathnormal boldsymbol bm pmb symbf "
    "symcal symbb symrm symit symsf mathbfit hat widehat tilde widetilde bar overline underline vec dot ddot "
    "dddot check breve acute grave mathring overrightarrow overleftarrow underbrace overbrace boxed "
    "ensuremath mathop mathbin mathrel mathord mathopen mathclose mathpunct displaystyle cancel bcancel "
    "xcancel smash".split()
)
_MATH_DROP_ARG = frozenset("label tag hspace vspace phantom hphantom vphantom color eqref ref".split())
#: explicit spaces (``\,``, ``\quad`` …): a visible gap between atoms
_MATH_SPACES = frozenset([",", ":", ";", ">", " ", "quad", "qquad", "enspace", "enskip", "thinspace", "medspace",
                          "thickspace", "hfill"])
#: commands that print nothing themselves (listed for the reader; any unknown command is treated so)
_MATH_IGNORE = frozenset(
    "left right big Big bigg Bigg bigl bigr Bigl Bigr biggl biggr Biggl Biggr middle textstyle scriptstyle "
    "scriptscriptstyle limits nolimits nonumber notag displaybreak allowbreak nobreak mathstrut "
    "strut relax nolinebreak medskip smallskip bigskip noalign hline cline protect".split()
)
_MATRIX_DELIMS = {"pmatrix": ("(", ")"), "bmatrix": ("[", "]"), "Bmatrix": ("{", "}"), "vmatrix": ("|", "|"),
                  "Vmatrix": ("‖", "‖"), "cases": ("{", ""), "dcases": ("{", "")}
_GAP = "\x00"  # internal: a visible gap between math atoms (becomes one space)
_GAPS_RE = re.compile(r"[\s\x00]+")


def _plain_text_arg(arg: str, *, strip: bool = True) -> str:
    """Text of a ``\\text{…}`` argument; math nested in it (``\\text{3$\\times$3}``) is linearised.
    ``strip=False`` keeps one leading / trailing space where the argument prints one (``\\quad``,
    ``\\,``, a space): that space separates the text from the math around it."""
    text = re.sub(r"\$([^$]*)\$", lambda m: " " + latex_math_to_text(m.group(1)) + " ", arg)
    text = re.sub(r"\\[,;:! ]", " ", text)  # spacing commands
    text = re.sub(r"\\([A-Za-z@]+)\*?", lambda m: MATH_SYMBOLS.get(m.group(1), " "), text)
    text = re.sub(r"[{}$^_]", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip() if strip else text


def latex_math_to_text(src: str) -> str:
    """Linearise LaTeX math the way its glyphs come out of a PDF text layer.

    Symbols become Unicode and structure (braces, ``^``, ``_``) is dropped. TeX ignores spaces in
    math, and atoms written next to each other print next to each other, so they are joined:
    ``p_\\theta(x_t)`` gives ``pθ(xt)`` and ``\\mathrm{l o g}`` gives ``log``, as a text extractor
    reads them. A gap separates function names (``\\log``, ``\\operatorname``), the two parts of a
    fraction, alignment cells, rows and explicit spaces (``\\,``, ``\\quad``); ``\\text`` keeps the
    spaces written inside it (``D_{\\text{KL}}`` -> ``DKL``, ``x \\text{ if } y`` -> ``x if y``)."""
    return _GAPS_RE.sub(" ", _math_run(src)).strip()


def _math_run(src: str) -> str:
    parts: list[str] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == "\\":
            m = _CS_RE.match(src, i)
            assert m is not None
            name = m.group(1)
            base = name.rstrip("*") if len(name) > 1 else name
            i = m.end()
            if base in MATH_SYMBOLS:
                parts.append(MATH_SYMBOLS[base])
            elif base in _MATH_FUNCTIONS:
                parts.append(_GAP + base + _GAP)
            elif base in _MATH_TEXT_COMMANDS:  # text mode: only the spaces it prints separate it
                arg, i = _read_arg(src, i)  # "\text{\quad where \quad}" -> " where " (a gap each side)
                parts.append(_plain_text_arg(arg, strip=False))
            elif base in _MATH_OPERATOR_COMMANDS:
                arg, i = _read_arg(src, i)
                parts.append(_GAP + _math_run(arg) + _GAP)
            elif base in _MATH_FORMAT_COMMANDS:
                arg, i = _read_arg(src, i)
                parts.append(_math_run(arg))
            elif base in _MATH_SPACES:
                parts.append(_GAP)
            elif base in _MATH_DROP_ARG:
                _, i = _read_arg(src, i)
            elif base in _DROP_ARGS:  # \addtocounter{equation}{1} and friends are not math either
                for _ in range(_DROP_ARGS[base]):
                    i = _skip_opts(src, i)
                    _, i = _read_arg(src, i)
            elif base == "sqrt":
                opt, i = _read_opt(src, i)
                parts.append("√" + (_math_run(opt) if opt else ""))
            elif base in ("frac", "dfrac", "tfrac", "cfrac", "binom", "dbinom", "tbinom", "stackrel", "overset",
                          "underset", "genfrac"):
                if base == "genfrac":
                    for _ in range(4):
                        _, i = _read_arg(src, i)
                first, i = _read_arg(src, i)
                second, i = _read_arg(src, i)
                parts.append(_GAP + _math_run(first) + _GAP + _math_run(second) + _GAP)
            elif base == "begin":
                env, i = _read_arg(src, i)
                env_base = env.strip().rstrip("*")
                if env_base in ("array", "subarray", "tabular", "alignat", "alignedat"):
                    i = _skip_opts(src, i)
                    _, i = _read_arg(src, i)
                elif env_base in ("aligned", "gathered", "split"):
                    i = _skip_opts(src, i)
                parts.append(_GAP + _MATRIX_DELIMS.get(env_base, ("", ""))[0])
            elif base == "end":
                env, i = _read_arg(src, i)
                parts.append(_MATRIX_DELIMS.get(env.strip().rstrip("*"), ("", ""))[1] + _GAP)
            elif base == "\\":  # row break; its optional spacing ("\\[2pt]") is not text
                if i < n and src[i] == "*":
                    i += 1
                _, i = _read_opt(src, i, spaces=False)
                parts.append(_GAP)
            elif base in ("{", "}", "%", "#", "&", "$", "_"):
                parts.append(base)
            elif base == "|":
                parts.append("‖")
            elif base == "not":
                parts.append("¬")
            # anything else (_MATH_IGNORE, unknown macros) prints nothing itself; its argument groups
            # are read as ordinary math
        elif c in "&~":  # alignment cell, non-breaking space
            parts.append(_GAP)
            i += 1
        elif c in "^_":  # a script prints right at its base, whatever it holds (x_{\\operatorname{KL}})
            arg, i = _read_arg(src, i + 1)
            parts.append(_math_run(arg).strip(_GAP + " "))
        elif c in "{}" or c.isspace():
            i += 1
        elif c == "'":
            parts.append("′")
            i += 1
        else:
            parts.append(c)
            i += 1
    return "".join(parts)


# --- text ---------------------------------------------------------------------------------------

_MATH_ENVS = frozenset(
    "equation align alignat gather multline eqnarray displaymath flalign dmath dgroup IEEEeqnarray xalignat "
    .split()
)
_TABLE_ENVS = frozenset("tabular tabularx tabulary longtable supertabular xtabular tabu tblr longtblr".split())
_DROP_ENVS = frozenset(
    "tikzpicture pgfpicture picture comment filecontents axis forest tikzcd circuitikz pspicture".split()
)
_VERBATIM_ENVS = frozenset("verbatim Verbatim lstlisting minted alltt BVerbatim".split())
_SECTION_CMDS = frozenset(
    "section subsection subsubsection paragraph subparagraph chapter part caption subcaption title author "
    "abstract keywords affil affiliation address institute icmltitle runningtitle subfloat".split()
)
_DROP_ARGS: dict[str, int] = {
    "label": 1, "includegraphics": 1, "vspace": 1, "hspace": 1, "setlength": 2, "addtolength": 2,
    "setcounter": 2, "addtocounter": 2, "stepcounter": 1, "refstepcounter": 1, "usepackage": 1, "RequirePackage": 1, "documentclass": 1,
    "pagestyle": 1, "thispagestyle": 1, "linespread": 1, "hypersetup": 1, "definecolor": 3, "color": 1,
    "graphicspath": 1, "captionsetup": 1, "crefname": 3, "Crefname": 3, "fontsize": 2, "bibliographystyle": 1,
    "bibliography": 1, "addbibresource": 1, "newcounter": 1, "setcitestyle": 1, "pgfplotsset": 1,
    "tikzset": 1, "usetikzlibrary": 1, "lstset": 1, "theoremstyle": 1, "numberwithin": 2,
    "counterwithin": 2, "setlist": 1, "pagenumbering": 1, "urlstyle": 1, "phantom": 1, "hphantom": 1,
    "vphantom": 1, "rowcolor": 1, "cellcolor": 1, "columncolor": 1, "arrayrulecolor": 1, "cline": 1,
    "cmidrule": 1, "specialrule": 3, "orcid": 1, "orcidlink": 1, "icmlsetsymbol": 2, "icmlkeywords": 1,
    "icmltitlerunning": 1, "markboth": 2, "markright": 1, "fancyhead": 1, "fancyfoot": 1, "lhead": 1,
    "chead": 1, "rhead": 1, "lfoot": 1, "cfoot": 1, "rfoot": 1, "setcopyright": 1, "journal": 1,
    "tnoteref": 1, "fnref": 1, "corref": 1, "input": 1, "include": 1, "nocite": 1, "bibpunct": 1,
    "DeclareGraphicsExtensions": 1, "rule": 2, "newlength": 1, "settowidth": 2, "pdfbookmark": 2, "hyphenation": 1,
    "acmConference": 1, "acmYear": 1, "acmDOI": 1, "acmISBN": 1, "acmPrice": 1, "copyrightyear": 1,
    "affiliationmark": 1, "inst": 1, "footnotemark": 0, "IEEEoverridecommandlockouts": 0, "vskip": 0,
    "ccsdesc": 1, "received": 1, "accepted": 1, "editor": 1, "jmlrheading": 7, "ShortHeadings": 2,
    "firstpageno": 1, "jmlrvolume": 1, "jmlryear": 1, "jmlrworkshop": 1, "Crefformat": 2, "crefformat": 2,
}
#: name -> (number of arguments, index of the argument whose text is kept)
_KEEP_NTH: dict[str, tuple[int, int]] = {
    "textcolor": (2, 1), "colorbox": (2, 1), "fcolorbox": (3, 2), "href": (2, 1), "multicolumn": (3, 2),
    "multirow": (3, 2), "resizebox": (3, 2), "scalebox": (2, 1), "raisebox": (2, 1), "rotatebox": (2, 1),
    "parbox": (2, 1), "hyperlink": (2, 1), "hypertarget": (2, 1), "texorpdfstring": (2, 0),
    "adjustbox": (2, 1), "icmlaffiliation": (2, 1), "stackunder": (2, 0), "makecell": (1, 0),
    "shortstack": (1, 0), "thead": (1, 0),
}
_CHAR_CMDS: dict[str, str] = {
    "ss": "ß", "o": "ø", "O": "Ø", "ae": "æ", "AE": "Æ", "oe": "œ", "OE": "Œ", "aa": "å", "AA": "Å",
    "l": "ł", "L": "Ł", "i": "i", "j": "j", "S": "§", "P": "¶", "dag": "†", "ddag": "‡", "copyright": "©",
    "pounds": "£", "textbackslash": "\\", "textasciitilde": "~", "textasciicircum": "^", "textbar": "|",
    "textless": "<", "textgreater": ">", "textendash": "–", "textemdash": "—", "textquoteleft": "‘",
    "textquoteright": "’", "textquotedblleft": "“", "textquotedblright": "”", "ldots": "…", "dots": "…",
    "textellipsis": "…", "LaTeX": "LaTeX", "TeX": "TeX", "BibTeX": "BibTeX", "LaTeXe": "LaTeX2e",
    "textregistered": "®", "texttrademark": "™", "textdegree": "°", "textmu": "μ", "euro": "€",
    "checkmark": "✓", "cmark": "✓", "xmark": "✗", "textbullet": "•", "textperiodcentered": "·",
    "textsection": "§", "today": "", "and": " ", "AND": " ", "And": " ", "quad": " ", "qquad": " ",
}
_PAR_CMDS = frozenset(
    "par newline linebreak newpage clearpage cleardoublepage pagebreak bigskip medskip smallskip item "
    "tabularnewline State Statex Require Ensure Return For EndFor If EndIf Else ElsIf While EndWhile "
    "Procedure EndProcedure Function EndFunction Repeat Until Loop EndLoop STATE REQUIRE ENSURE FOR ENDFOR "
    "IF ENDIF ELSE WHILE ENDWHILE RETURN".split()
)
_ACCENTS = frozenset("'`\"^~=.uvHcdbrkt")
_DIMENSION_RE = re.compile(
    r"\s*(?:-?\s*[\d.]+\s*(?:pt|em|ex|cm|mm|in|bp|pc|sp|mu|dd|cc)?|\\[A-Za-z@]+)"
    r"(?:\s*(?:plus|minus)\s*-?[\d.]+\s*(?:pt|em|ex|cm|mm|in|fil+|mu)?)*"
)
_RULES_RE = re.compile(
    r"\\(?:hline|toprule|midrule|bottomrule|addlinespace|endhead|endfirsthead|endfoot|endlastfoot|hdashline|"
    r"morecmidrules|Xhline\{[^{}]*\}|cline\{[^{}]*\}|cmidrule(?:\([^)]*\))?(?:\[[^\]]*\])?\{[^{}]*\}|"
    r"specialrule\{[^{}]*\}\{[^{}]*\}\{[^{}]*\}|rowcolor(?:\[[^\]]*\])?\{[^{}]*\}|"
    r"arrayrulecolor\{[^{}]*\}|noalign\{[^{}]*\}|rule(?:\[[^\]]*\])?\{[^{}]*\}\{[^{}]*\})(?![A-Za-z])"
)
_PLAIN_RE = re.compile(r"[^\\${}~&`'\-#\n]+")


def _find_env_end(s: str, env: str, start: int) -> tuple[int, int]:
    """``(start_of_end_tag, index_after_end_tag)`` of the environment body starting at ``start``."""
    pattern = re.compile(r"\\(begin|end)\s*\{" + re.escape(env) + r"\}")
    depth = 1
    for m in pattern.finditer(s, start):
        depth += 1 if m.group(1) == "begin" else -1
        if depth == 0:
            return m.start(), m.end()
    return len(s), len(s)


def split_top(s: str, sep: str) -> list[str]:
    """Split at ``sep`` (``"\\\\"`` row break or ``"&"``) outside braces and nested environments."""
    parts: list[str] = []
    depth, start, i, n = 0, 0, 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            if s.startswith("\\begin", i) and not s[i + 6 : i + 7].isalpha():
                depth += 1
            elif s.startswith("\\end", i) and not s[i + 4 : i + 5].isalpha():
                depth -= 1
            elif sep == "\\\\" and depth == 0 and i + 1 < n and s[i + 1] == "\\":
                parts.append(s[start:i])
                i += 2
                start = i
                continue
            elif sep == "\\\\" and depth == 0 and s.startswith("\\tabularnewline", i):
                parts.append(s[start:i])
                i += len("\\tabularnewline")
                start = i
                continue
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth = max(0, depth - 1)
        elif sep == "&" and c == "&" and depth == 0:
            parts.append(s[start:i])
            start = i + 1
        i += 1
    parts.append(s[start:])
    return parts


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


class TexToText:
    """LaTeX body -> plain text; collects display-equation lines and tables on the side."""

    def __init__(self, theorems: dict[str, str] | None = None,
                 envs: dict[str, tuple[int, str, str]] | None = None, *, math_text: bool = True) -> None:
        self.theorems = theorems or {}
        self.envs = envs or {}
        self.math_text = math_text  # False: formulas contribute no text (the "prose" reference)
        self.display_math: list[str] = []
        self.tables: list[list[list[str]]] = []
        self._depth = 0

    def convert(self, s: str) -> str:
        self._depth += 1
        if self._depth > 150:
            self._depth -= 1
            return " "
        out: list[str] = []
        i, n = 0, len(s)
        while i < n:
            m = _PLAIN_RE.match(s, i)
            if m:
                out.append(m.group(0))
                i = m.end()
                continue
            c = s[i]
            if c == "\\":
                i = self._command(s, i, out)
            elif c == "$":
                if s.startswith("$$", i):
                    end = s.find("$$", i + 2)
                    end = n if end < 0 else end
                    self._math(s[i + 2 : end], out, display=True)
                    i = end + 2
                else:
                    end = i + 1
                    while end < n and not (s[end] == "$" and s[end - 1] != "\\"):
                        end += 1
                    self._math(s[i + 1 : end], out, display=False)
                    i = end + 1
            elif c == "{":
                end = _match_brace(s, i)
                out.append(self.convert(s[i + 1 : end - 1]))
                i = end
            elif c == "}" or c == "#":
                i += 1
            elif c in "~&":
                out.append(" ")
                i += 1
            elif c == "\n":
                out.append("\n")
                i += 1
            elif c == "`":
                if s.startswith("``", i):
                    out.append("“")
                    i += 2
                else:
                    out.append("‘")
                    i += 1
            elif c == "'":
                if s.startswith("''", i):
                    out.append("”")
                    i += 2
                else:
                    out.append("’")
                    i += 1
            elif c == "-":
                if s.startswith("---", i):
                    out.append("—")
                    i += 3
                elif s.startswith("--", i):
                    out.append("–")
                    i += 2
                else:
                    out.append("-")
                    i += 1
            else:  # pragma: no cover - every other character is matched by _PLAIN_RE
                out.append(c)
                i += 1
        self._depth -= 1
        return "".join(out)

    # -- pieces ----------------------------------------------------------------------------------

    def _math(self, src: str, out: list[str], *, display: bool) -> None:
        out.append(" " + (latex_math_to_text(src) if self.math_text else "") + " ")
        if display:
            for line in split_top(src, "\\\\"):
                linear = latex_math_to_text(line)
                if linear.strip():
                    self.display_math.append(linear)

    def _command(self, s: str, i: int, out: list[str]) -> int:
        m = _CS_RE.match(s, i)
        assert m is not None
        name = m.group(1)
        j = m.end()
        base = name.rstrip("*") if len(name) > 1 else name
        if base == "(":
            end = s.find("\\)", j)
            end = len(s) if end < 0 else end
            self._math(s[j:end], out, display=False)
            return end + 2
        if base == "[":
            end = s.find("\\]", j)
            end = len(s) if end < 0 else end
            self._math(s[j:end], out, display=True)
            return end + 2
        if base == "begin":
            env, j = _read_arg(s, j)
            return self._environment(env.strip(), s, j, out)
        if base == "end":
            _, j = _read_arg(s, j)
            out.append("\n")
            return j
        if base == "\\":
            out.append("\n")
            if j < len(s) and s[j] == "*":
                j += 1
            _, j = _read_opt(s, j, spaces=False)
            return j
        if len(base) == 1 and base in _ACCENTS and (base in "'`\"^~=." or (j < len(s) and not s[j].isalpha())
                                                    or (j < len(s) and s[j] == "{")):
            arg, j = _read_arg(s, j)
            out.append(self.convert(arg))
            return j
        if len(base) == 1 and not base.isalpha():
            out.append({"&": "&", "%": "%", "$": "$", "#": "#", "_": "_", "{": "{", "}": "}", " ": " ",
                        ",": " ", ";": " ", ":": " ", ">": " ", "!": "", "-": "", "/": "", "@": "",
                        "|": "‖"}.get(base, ""))
            return j
        if base in _CHAR_CMDS:
            out.append(_CHAR_CMDS[base])
            return j
        if base in _SECTION_CMDS:
            _, j = _read_opt(s, j)
            arg, j = _read_arg(s, j)
            out.append("\n\n" + self.convert(arg) + "\n\n")
            return j
        if base in ("cite", "nocite") or base.startswith(("cite", "Cite", "parencite", "textcite", "autocite",
                                                           "footcite", "smartcite")):
            j = _skip_opts(s, j)
            _, j = _read_arg(s, j)
            return j
        if base.endswith("ref") and base not in ("href",):
            j = _skip_opts(s, j)
            _, j = _read_arg(s, j)
            return j
        if base in _KEEP_NTH:
            count, keep = _KEEP_NTH[base]
            for index in range(count):
                j = _skip_opts(s, j)
                arg, j = _read_arg(s, j)
                if index == keep:
                    out.append(self.convert(arg))
            return j
        if base in _DROP_ARGS:
            for _ in range(_DROP_ARGS[base]):
                j = _skip_opts(s, j)
                _, j = _read_arg(s, j)
            if base == "vskip":
                dm = _DIMENSION_RE.match(s, j)
                j = dm.end() if dm else j
            return j
        if base in ("hskip", "kern", "mskip", "hglue", "vglue"):
            dm = _DIMENSION_RE.match(s, j)
            return dm.end() if dm else j
        if base == "item":
            label, j = _read_opt(s, j)
            out.append("\n" + (self.convert(label) + " " if label else ""))
            return j
        if base == "bibitem":
            j = _skip_opts(s, j)
            _, j = _read_arg(s, j)
            out.append("\n")
            return j
        if base in ("newblock",):
            out.append(" ")
            return j
        if base in _PAR_CMDS:
            out.append("\n")
            return j
        if base in ("url", "nolinkurl", "path", "email", "ead"):
            j = _skip_opts(s, j)
            arg, j = _read_arg(s, j)
            out.append(" " + arg + " ")
            return j
        if base == "verb" and j < len(s):
            delim = s[j]
            end = s.find(delim, j + 1)
            end = len(s) if end < 0 else end
            out.append(s[j + 1 : end])
            return end + 1
        if base in ("footnote", "thanks", "footnotetext", "marginpar", "tnotetext", "fntext", "cortext"):
            j = _skip_opts(s, j)
            arg, j = _read_arg(s, j)
            out.append(" " + self.convert(arg) + " ")
            return j
        if base == "ensuremath":
            arg, j = _read_arg(s, j)
            self._math(arg, out, display=False)
            return j
        if base in MATH_SYMBOLS:  # a math symbol used in text mode (\textalpha-style macros)
            out.append(MATH_SYMBOLS[base])
            return j
        if base in ("csname",):
            end = s.find("\\endcsname", j)
            return len(s) if end < 0 else end + len("\\endcsname")
        # unknown command: drop it and an optional argument written right after it; its brace groups
        # are kept as ordinary text by convert()
        _, j = _read_opt(s, j, spaces=False)
        return j

    def _environment(self, env: str, s: str, j: int, out: list[str]) -> int:
        end_start, after = _find_env_end(s, env, j)
        body = s[j:end_start]
        base = env.rstrip("*")
        if base in _MATH_ENVS:
            if base in ("alignat", "xalignat", "IEEEeqnarray"):
                _, k = _read_arg(body, 0)
                body = body[k:]
            self._math(body, out, display=True)
        elif base == "math":
            self._math(body, out, display=False)
        elif base in _TABLE_ENVS:
            self._table(base, env, body, out)
        elif base in _DROP_ENVS:
            out.append("\n")
        elif base in _VERBATIM_ENVS:
            k = 0
            if base in ("lstlisting", "Verbatim", "BVerbatim"):
                _, k = _read_opt(body, 0, spaces=False)
            elif base == "minted":
                k = _skip_opts(body, 0)
                _, k = _read_arg(body, k)
            out.append("\n" + body[k:] + "\n")
        elif base == "thebibliography":
            _, k = _read_arg(body, 0)
            out.append("\n\nReferences\n\n" + self.convert(body[k:]) + "\n\n")
        elif base == "abstract":
            out.append("\n\nAbstract\n\n" + self.convert(body) + "\n\n")
        elif base in self.theorems or base == "proof":
            label = self.theorems.get(base, "Proof")
            opt, k = _read_opt(body, 0)
            title = (label + " " + self.convert(opt)) if (opt and base != "proof") else (self.convert(opt) if opt
                                                                                        else label)
            out.append("\n\n" + title + " " + self.convert(body[k:]) + "\n\n")
        elif base in self.envs:
            nargs, begin, end_code = self.envs[base]
            k = _skip_opts(body, 0)
            for _ in range(nargs):
                _, k = _read_arg(body, k)
            out.append("\n" + self.convert(begin + " " + body[k:] + " " + end_code) + "\n")
        else:
            k = _skip_opts(body, 0)
            if base in ("minipage", "subfigure", "subtable", "wrapfigure", "wraptable", "adjustbox", "multicols",
                        "spacing", "tcolorbox", "overpic"):
                if base in ("wrapfigure", "wraptable"):
                    _, k = _read_arg(body, k)
                _, k = _read_arg(body, k)
            out.append("\n" + self.convert(body[k:]) + "\n")
        return after

    def _table(self, base: str, env: str, body: str, out: list[str]) -> None:
        k = _skip_opts(body, 0)
        spec_args = 2 if env in ("tabular*", "tabularx", "tabulary", "xtabular*") else 1
        for _ in range(spec_args):
            _, k = _read_arg(body, k)
            k = _skip_opts(body, k)
        rows: list[list[str]] = []
        for raw_row in split_top(body[k:], "\\\\"):
            raw_row = re.sub(r"^\s*\*?\s*\[[^\]]*\]", " ", raw_row)
            raw_row = _RULES_RE.sub(" ", raw_row)
            cells = [_collapse(self.convert(cell)) for cell in split_top(raw_row, "&")]
            if any(cells):
                rows.append(cells)
        if rows:
            self.tables.append(rows)
        out.append("\n" + "\n".join(" ".join(c for c in row if c) for row in rows) + "\n")


def _biblatex_to_text(bbl: str) -> str:
    """Rough text of a biblatex ``.bbl`` (names, titles, venues, years per entry)."""
    entries = []
    for chunk in re.split(r"\\entry\{", bbl)[1:]:
        parts: list[str] = []
        parts += [f"{g} {f}" for f, g in re.findall(r"family=\{([^{}]*)\}[^{}]*?given=\{([^{}]*)\}", chunk)]
        for key in ("title", "journaltitle", "booktitle", "subtitle", "volume", "number", "year", "pages",
                    "eprint", "note"):
            parts += re.findall(r"\\field\{" + key + r"\}\{(.*?)\}\s*$", chunk, flags=re.MULTILINE)
        parts += re.findall(r"\\list\{(?:publisher|location|institution|organization)\}\{\d+\}\{\{(.*?)\}\}", chunk)
        entries.append("\\bibitem{x} " + ", ".join(parts))
    return "\\begin{thebibliography}{99}\n" + "\n".join(entries) + "\n\\end{thebibliography}"


def _find_bbl(main: Path, src: Path) -> Path | None:
    same = main.with_suffix(".bbl")
    if same.is_file():
        return same
    bbls = sorted((p for p in src.rglob("*.bbl") if _contained(src, p)), key=lambda p: p.stat().st_size)
    return bbls[-1] if bbls else None


@dataclass
class Reference:
    text: str
    display_math: list[str]
    tables: list[list[list[str]]]
    main: str
    warnings: list[str]
    prose: str = ""  # the text without formulas (for text_recall_prose)


_FRONT_CMDS = ("title", "author", "affil", "affiliation", "address", "institute", "icmltitle")
#: LaTeX kernel helpers that .bbl files build on: REVTeX defines ``\bibinfo`` and ``\bibfield`` as
#: ``\@secondoftwo``, so ``\bibinfo{author}{J. Behler}`` prints "J. Behler", not "author J. Behler".
_KERNEL_MACROS = {
    "@firstofone": Macro(1, None, "#1"), "@firstoftwo": Macro(2, None, "#1"), "@secondoftwo": Macro(2, None, "#2"),
    "@gobble": Macro(1, None, ""), "@gobbletwo": Macro(2, None, ""),
}


def latex_reference(src: Path, main_name: str = "") -> Reference:
    """Plain-text reference of a LaTeX source folder (see the module docstring)."""
    warnings: list[str] = []
    main = find_main_tex(src, main_name)
    if main is None:
        raise ValueError("no main .tex file (\\documentclass + \\begin{document}) in the source")
    text = expand_inputs(strip_comments(read_tex(main)), main.parent, warnings=warnings)
    bbl = _find_bbl(main, src)
    if bbl is not None:
        bbl_text = strip_comments(read_tex(bbl))
        if "\\entry{" in bbl_text and "\\bibitem" not in bbl_text:
            bbl_text = _biblatex_to_text(bbl_text)
        text = re.sub(r"\\(?:bibliography\s*\{[^{}]*\}|printbibliography(?:\[[^\]]*\])?)",
                      lambda _m: bbl_text, text, count=1)
    elif "\\bibliography" in text:
        warnings.append("no .bbl file: the bibliography is missing from the reference")
    text, macros, theorems, envs = collect_macros(text)
    begin = text.find("\\begin{document}")
    end = text.rfind("\\end{document}")
    preamble = text[:begin] if begin >= 0 else ""
    body = text[begin + len("\\begin{document}") : end if end > begin else len(text)] if begin >= 0 else text
    front = []
    for cmd in _FRONT_CMDS:
        for m in re.finditer(r"\\" + cmd + r"(?![A-Za-z@])\*?", preamble):
            j = _skip_opts(preamble, m.end())
            arg, _ = _read_arg(preamble, j)
            front.append(arg)
    body = expand_macros("\n\n".join(front) + "\n\n" + body, {**_KERNEL_MACROS, **macros})
    converter = TexToText(theorems, envs)
    plain = converter.convert(body)
    plain = re.sub(r"[ \t]+", " ", plain)
    plain = re.sub(r"\n\s*\n\s*(?:\n\s*)+", "\n\n", plain).strip()
    if "\\includepdf" in body and len(plain) < 2000:
        raise ValueError("the source only wraps a PDF (\\includepdf): no LaTeX text to compare with")
    prose = re.sub(r"\s+", " ", TexToText(theorems, envs, math_text=False).convert(body)).strip()
    return Reference(text=plain, display_math=converter.display_math, tables=converter.tables,
                     main=str(main.relative_to(src)), warnings=warnings, prose=prose)


# ============================================================================================
# normalisation and metrics
# ============================================================================================

_CJK = "\u2e80-\u2fdf\u3040-\u30ff\u3100-\u312f\u3130-\u318f\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff"
_TOKEN_RE = re.compile(rf"[{_CJK}]|(?:(?![{_CJK}])[^\W\d_]){{2,}}")
# a hyphen + line break, or PDFium's U+0002 (it marks a line-end hyphen and drops the line break)
_HYPHEN_RE = re.compile(r"([^\W\d_]+)(?:[-\u2010\u00ad][ \t]*\r?\n[ \t]*|\u0002\s*)([^\W\d_]+)")
_CID_RE = re.compile(r"\(cid:\d+\)")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\((?:[^()\s]|\([^()]*\))*\)")
# HTML elements parsers emit (MinerU: tables, spans, sub / sup). Only these are markup: a bare
# "a < b … c > d" in extracted text is text.
_HTML_TAGS = (
    "a|abbr|article|b|big|blockquote|body|br|caption|center|cite|code|col|colgroup|dd|del|details|div|dl|dt|em|"
    "figcaption|figure|font|footer|h[1-6]|head|header|hr|html|i|img|ins|kbd|li|main|mark|math|nav|ol|p|pre|q|s|"
    "section|small|span|strike|strong|sub|summary|sup|table|tbody|td|tfoot|th|thead|title|tr|tt|u|ul|var"
)
_HTML_TAG_RE = re.compile(rf"</?(?:{_HTML_TAGS})(?:\s[^<>]{{0,400}})?/?>", re.IGNORECASE)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_MD_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-*:?\s*$", re.MULTILINE)
_MATH_OPEN_RE = re.compile(r"\$\$|\$|\\\(|\\\[")
_MATH_CLOSERS = {"$$": "$$", "$": "$", "\\(": "\\)", "\\[": "\\]"}
_INLINE_MATH_MAX, _DISPLAY_MATH_MAX = 4000, 20000
_BLANK_LINE_RE = re.compile(r"\n[ \t]*\n")


#: Spacing accents a PDF text layer gives as glyphs of their own: ``na¨ıve``, ``Poincar´e``, ``ˆx``
#: for ``\\hat{x}``. Removed before NFKC, which turns most of them into a space (U+00A8 -> " ̈"),
#: and that space would split the word.
_SPACING_ACCENTS_RE = re.compile("[\u00a8\u00af\u00b4\u00b8\u02b9-\u02ff]")
#: dotless i / j: the base of an accented i / j in TeX fonts; U+2206 INCREMENT: what a text layer gives
#: for ``\\Delta`` (the glyph name "Delta" maps to it), while the source means U+0394
_GLYPH_VARIANTS = str.maketrans({"ı": "i", "ȷ": "j", "∆": "Δ"})


def fold_text(text: str) -> str:
    """NFKC, case folding and accents stripped, spacing accent glyphs included (see above)."""
    text = _SPACING_ACCENTS_RE.sub("", text).translate(_GLYPH_VARIANTS)
    text = unicodedata.normalize("NFKC", text).casefold()
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def dehyphenate(text: str) -> str:
    """Join words broken at a line end (see the module docstring for the rule)."""
    vocab = Counter(m.group(0).casefold() for m in re.finditer(r"[^\W\d_]+", _HYPHEN_RE.sub(" ", text)))

    def repl(m: re.Match[str]) -> str:
        a, b = m.group(1), m.group(2)
        joined = (a + b).casefold()
        if vocab.get(joined):
            return a + b
        if b[:1].islower() and not (vocab.get(a.casefold()) and vocab.get(b.casefold())):
            return a + b
        return f"{a}-{b}"

    return _HYPHEN_RE.sub(repl, text)


def _html_tables_to_lines(text: str) -> str:
    text = re.sub(r"</t[dh]\s*>", " | ", text, flags=re.IGNORECASE)
    text = re.sub(r"</tr\s*>", "\n", text, flags=re.IGNORECASE)
    return text


def visible_text(raw: str) -> str:
    """What a reader sees of a parser output: Markdown images (data URIs), HTML comments and tags
    removed, entities decoded, line breaks normalised."""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = _MD_IMAGE_RE.sub(" ", text)
    text = _HTML_COMMENT_RE.sub(" ", text)
    text = _html_tables_to_lines(text)
    text = _HTML_TAG_RE.sub(" ", text)
    return html.unescape(text)


def _escaped(text: str, index: int) -> bool:
    """Whether ``text[index]`` is escaped by an odd number of backslashes (``\\$`` but not ``\\\\$``)."""
    count = 0
    while index - count - 1 >= 0 and text[index - count - 1] == "\\":
        count += 1
    return count % 2 == 1


def latex_segments(text: str) -> list[tuple[int, int, str]]:
    """``(start, end, body)`` of the LaTeX math in a Markdown output: ``$$…$$``, ``\\[…\\]``, ``$…$``,
    ``\\(…\\)``. Delimiters pair from left to right, as a Markdown math renderer pairs them; inline
    math does not span a blank line or a page; an opener without a closer is a literal character;
    an empty formula is a segment (its closer must not open the next formula)."""
    segments: list[tuple[int, int, str]] = []
    i = 0
    while (m := _MATH_OPEN_RE.search(text, i)) is not None:
        opener, start, body_start = m.group(0), m.start(), m.end()
        if opener.startswith("$") and _escaped(text, start):  # \$ is a dollar sign
            i = body_start
            continue
        closer = _MATH_CLOSERS[opener]
        inline = opener in ("$", "\\(")
        limit = _INLINE_MATH_MAX if inline else _DISPLAY_MATH_MAX
        k = body_start
        while (k := text.find(closer, k)) != -1 and closer.startswith("$") and _escaped(text, k):
            k += 1
        body = text[body_start:k] if k != -1 else ""
        if k == -1 or k - body_start > limit or "\x0c" in body or (inline and _BLANK_LINE_RE.search(body)):
            i = body_start  # not math: the opener is a literal character
            continue
        # an empty formula ("$$$$", Docling) is a segment too: its closer must not open the next one
        segments.append((start, k + len(closer), body))
        i = k + len(closer)
    return segments


def _linearise_latex_segments(text: str) -> str:
    """LaTeX math in a Markdown output -> its text (see :func:`latex_segments`)."""
    out: list[str] = []
    pos = 0
    for start, end, body in latex_segments(text):
        out += [text[pos:start], " ", latex_math_to_text(body), " "]
        pos = end
    out.append(text[pos:])
    return "".join(out)


def rendered_text(raw: str, *, latex: bool = True) -> str:
    """:func:`visible_text`, with LaTeX math linearised page by page when the parser emits LaTeX
    (``latex``): what the reader of a rendered Markdown output sees. Garbage and boilerplate are
    measured on it, so that the source of a formula (``\\mathrm { A t t e n t i o n }``) does not count
    as letter-spaced text."""
    shown = visible_text(raw)
    if not latex:
        return shown
    return "\x0c".join(_linearise_latex_segments(page) for page in shown.split("\x0c"))


def prepare_output(raw: str, *, latex: bool = True) -> str:
    """Parser output -> plain text comparable with the reference (markup removed, math linearised).

    ``latex``: the parser emits Markdown with LaTeX math. A text extractor does not; a ``$`` in its
    output is a glyph of the PDF and is left alone."""
    text = _CID_RE.sub(" ", visible_text(raw))
    text = _MD_LINK_RE.sub(r"\1", text)
    if latex:
        text = _linearise_latex_segments(text)
    text = _MD_SEP_RE.sub(" ", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = text.replace("**", " ").replace("__", " ")
    text = dehyphenate(text)
    return text


def text_tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(fold_text(text))


def bag_scores(ref: Sequence[str], out: Sequence[str]) -> tuple[float, float, float]:
    """(recall, precision, F1) of the token multisets."""
    if not ref or not out:
        return 0.0, 0.0, 0.0
    common = sum((Counter(ref) & Counter(out)).values())
    recall, precision = common / len(ref), common / len(out)
    f1 = 2 * recall * precision / (recall + precision) if common else 0.0
    return recall, precision, f1


def longest_increasing_subsequence(values: Sequence[int]) -> int:
    tails: list[int] = []
    for v in values:
        k = bisect.bisect_left(tails, v)
        if k == len(tails):
            tails.append(v)
        else:
            tails[k] = v
    return len(tails)


def reading_order(ref: Sequence[str], out: Sequence[str], *, n: int = 3, min_anchors: int = 30) -> float | None:
    """Order agreement of the word n-grams that are unique in both texts (LIS / anchors)."""
    def grams(tokens: Sequence[str]) -> list[tuple[str, ...]]:
        return [tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)]

    ref_grams, out_grams = grams(ref), grams(out)
    ref_count, out_count = Counter(ref_grams), Counter(out_grams)
    out_pos = {g: i for i, g in enumerate(out_grams) if out_count[g] == 1}
    sequence = [out_pos[g] for g in ref_grams if ref_count[g] == 1 and g in out_pos]
    if len(sequence) < min_anchors:
        return None
    return longest_increasing_subsequence(sequence) / len(sequence)


_SYMBOL_SYNONYMS = str.maketrans({
    "−": "-", "–": "-", "—": "-", "‐": "-", "∗": "*", "⋅": "·", "•": "·", "∣": "|", "∥": "‖", "′": "'", "’": "'",
    "‘": "'", "“": '"', "”": '"', "⩽": "≤", "⩾": "≥", "≦": "≤", "≧": "≥", "〈": "⟨", "〉": "⟩", "⟶": "→",
    "⟹": "⇒", "⟺": "⇔", "ε": "ϵ", "ϕ": "φ", "ϑ": "θ", "ϱ": "ρ", "ϖ": "π", "ς": "σ", "∼": "~", "∶": ":",
    "⊤": "T", "ℓ": "l", "ı": "i", "ȷ": "j", "∆": "Δ",
})
_MATH_DROP_CHARS = re.compile(r"[\s{}^_&$\\ˆ˜¯˙¨´`˘ˇ˚]")


def canon_math(text: str) -> str:
    """Canonical symbol stream for equation matching (whitespace and structure removed)."""
    text = unicodedata.normalize("NFKC", text).translate(_SYMBOL_SYNONYMS)
    text = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))
    return _MATH_DROP_CHARS.sub("", text)


def math_scores(display_math: Sequence[str], stream: str, *, threshold: float = 80.0, min_len: int = 8,
                chunk: int = 48) -> dict[str, Any]:
    """Recovery of the reference display equations in a canonical output ``stream``."""
    from rapidfuzz import fuzz

    scores = []
    for eq in display_math:
        canon = canon_math(eq)
        if len(canon) < min_len:
            continue
        pieces = [canon[k : k + chunk] for k in range(0, len(canon), chunk)]
        pieces = [p for p in pieces if len(p) >= min_len] or [canon[:chunk]]
        scores.append(sum(fuzz.partial_ratio(p, stream) for p in pieces) / len(pieces))
    if not scores:
        return {"math_total": 0, "math_found": None, "math_score": None}
    return {"math_total": len(scores), "math_found": sum(s >= threshold for s in scores) / len(scores),
            "math_score": sum(scores) / len(scores)}


_SEP = "␟"  # stands for "some whitespace was here" in table haystacks


def _cell_key(cell: str) -> str:
    """A table cell's visible characters: folded, symbol synonyms unified, no whitespace, no ``_``
    (``\\_`` is drawn as a rule, not a glyph, in classic LaTeX fonts)."""
    return re.sub(r"\s+", "", fold_text(cell)).translate(_SYMBOL_SYNONYMS).replace("_", "")


def cell_haystack(text: str) -> str:
    """Output text in the cell-key form, whitespace runs kept as one separator character."""
    folded = fold_text(text).translate(_SYMBOL_SYNONYMS).replace("_", "")
    return re.sub(r"\s+", _SEP, folded)


_CELL_PATTERNS: dict[str, re.Pattern[str]] = {}


def _cell_pattern(key: str) -> re.Pattern[str]:
    """Pattern of a cell key in a haystack: whitespace may occur between any two characters; a
    number must not be part of a longer number."""
    pattern = _CELL_PATTERNS.get(key)
    if pattern is None:
        body = f"{_SEP}?".join(re.escape(ch) for ch in key)
        if re.search(r"[0-9]", key) and not re.search(r"[^\W\d_]", key):
            body = r"(?<![0-9.])" + body + r"(?![0-9])"
        pattern = _CELL_PATTERNS[key] = re.compile(body)
    return pattern


def cell_found(key: str, haystack: str, start: int = 0) -> int:
    """End index of the first match of ``key`` in ``haystack`` at or after ``start``, -1 if none."""
    m = _cell_pattern(key).search(haystack, start)
    return m.end() if m else -1


def count_structured_tables(raw: str) -> int:
    html_tables = len(re.findall(r"<table\b", raw, flags=re.IGNORECASE))
    md_tables = len(re.findall(r"(?:^\s*\|.*\|\s*\n)\s*\|?(?:\s*:?-{3,}:?\s*\|)+", raw, flags=re.MULTILINE))
    return html_tables + md_tables


def table_scores(tables: Sequence[Sequence[Sequence[str]]], prepared: str, raw: str) -> dict[str, Any]:
    cells = [_cell_key(c) for t in tables for row in t for c in row]
    cells = [c for c in cells if len(c) >= 2]
    rows = []
    for t in tables:
        for row in t:
            keys = [_cell_key(c) for c in row]
            keys = [k for k in keys if re.search(r"\w", k)]
            if len(keys) >= 2:
                rows.append(keys)
    result: dict[str, Any] = {"tables_ref": len(tables), "tables_structured": count_structured_tables(raw),
                              "table_cells": None, "table_rows": None}
    if not cells:
        return result
    haystack = cell_haystack(prepared)
    result["table_cells"] = sum(cell_found(c, haystack) >= 0 for c in cells) / len(cells)
    lines = [cell_haystack(line) for line in prepared.split("\n")]
    lines = [line for line in lines if line.strip(_SEP)]

    def row_found(keys: list[str]) -> bool:
        first = _cell_pattern(keys[0])
        for line in lines:
            if not first.search(line):
                continue
            pos = 0
            for key in keys:
                pos = cell_found(key, line, pos)
                if pos < 0:
                    break
            else:
                return True
        return False

    if rows:
        result["table_rows"] = sum(row_found(r) for r in rows) / len(rows)
    return result


_PAGE_NUMBER_RE = re.compile(r"^(?:page\s*)?[-–—\s]*#+(?:\s*(?:/|of)\s*#+)?[-–—\s]*$")
_ARXIV_STAMP_RE = re.compile(r"arxiv:\s*\d{4}\.\d{4,5}(?:v\d+)?\s*\[[^\]]{1,20}\]", re.IGNORECASE)


def _visible(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def boilerplate_ratio(pages: Sequence[str]) -> float:
    """Share of visible characters in repeated headers / footers, page numbers and the arXiv stamp."""
    total = sum(_visible(p) for p in pages)
    if not total:
        return 0.0
    edges: list[list[str]] = []
    for page in pages:
        lines = [ln.strip() for ln in page.split("\n") if ln.strip()]
        edges.append(lines[:3] + lines[3:][-3:])

    def key(line: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"\d+", "#", fold_text(line))).strip()

    page_count = Counter()
    for lines in edges:
        page_count.update({key(ln) for ln in lines})
    needed = max(3, math.ceil(0.3 * len(pages)))
    junk = 0
    for lines in edges:
        for ln in lines:
            k = key(ln)
            if (len(pages) >= 3 and page_count[k] >= needed and len(k) <= 160) or _PAGE_NUMBER_RE.match(k):
                junk += _visible(ln)
    for page in pages:
        for m in _ARXIV_STAMP_RE.finditer(page):
            junk += _visible(m.group(0))
    return min(1.0, junk / total)


# letters outside CJK: Chinese / Japanese / Korean text has no spaces between words by design
_NON_CJK_LETTER = rf"(?:(?![{_CJK}])[^\W\d_])"
_GLUED_RE = re.compile(rf"{_NON_CJK_LETTER}{{25,}}")
_SPACED_RE = re.compile(rf"(?<!\S)(?:{_NON_CJK_LETTER} ){{5,}}{_NON_CJK_LETTER}(?!\S)")


def garbage_ratio(text: str) -> float:
    """Share of visible characters that are unreadable (see the module docstring)."""
    total = _visible(text)
    if not total:
        return 0.0
    junk = sum(len(m.group(0)) for m in _CID_RE.finditer(text))
    cleaned = _CID_RE.sub(" ", text)
    for ch in cleaned:
        if ch == "\ufffd":
            junk += 1
            continue
        if ch in "\n\t\r\x0c\x02" or ch.isspace():  # U+0002: PDFium's line-end hyphen marker
            continue
        cat = unicodedata.category(ch)
        if cat in ("Co", "Cc", "Cs", "Cn"):
            junk += 1
    junk += sum(len(m.group(0)) for m in _GLUED_RE.finditer(cleaned))
    junk += sum(_visible(m.group(0)) for m in _SPACED_RE.finditer(cleaned))
    return min(1.0, junk / total)


def score_document(raw: str, reference: Reference | None, control_stream: str | None = None, *,
                   latex: bool = True) -> dict[str, Any]:
    """All metrics of one parser output (raw text, pages separated by form feeds; ``latex``: the
    parser emits Markdown with LaTeX math)."""
    shown = rendered_text(raw, latex=latex)
    pages = shown.split("\x0c") if raw else []
    prepared = prepare_output(raw, latex=latex)
    metrics: dict[str, Any] = {
        "chars": _visible(shown), "pages_out": len(pages), "empty_pages": sum(1 for p in pages if _visible(p) < 20),
        "garbage": garbage_ratio(shown), "boilerplate": boilerplate_ratio(pages),
    }
    if reference is None:
        return metrics
    ref_tokens, out_tokens = text_tokens(reference.text), text_tokens(prepared)
    recall, precision, f1 = bag_scores(ref_tokens, out_tokens)
    metrics.update(text_recall=recall, text_precision=precision, text_f1=f1,
                   reading_order=reading_order(ref_tokens, out_tokens))
    if reference.prose:  # recall of the words outside formulas: text recovery apart from math handling
        metrics["text_recall_prose"] = bag_scores(text_tokens(reference.prose), out_tokens)[0]
    stream = canon_math(prepared)
    metrics.update(math_scores(reference.display_math, stream))
    if control_stream is not None:
        control = math_scores(reference.display_math, control_stream)
        metrics.update(math_control=control["math_found"], math_control_score=control["math_score"])
    metrics.update(table_scores(reference.tables, prepared, raw))
    return metrics


# ============================================================================================
# scoring, aggregation and reports
# ============================================================================================

SUMMARY_KEYS = ("text_recall", "text_recall_prose", "text_precision", "text_f1", "reading_order", "math_found", "math_score",
                "math_control", "math_control_score", "table_cells", "table_rows", "boilerplate", "garbage")
NOT_RUN = "not run"  # a document a parser was not asked to read (e.g. run with --limit)
NOT_RUN_KEY = "not_run"


def _mean(values: Sequence[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def load_reference(doc: Doc, cache_dir: Path) -> Reference | None:
    if doc.src is None:
        return None
    cache = cache_dir / f"{doc.id}.json"
    if cache.exists() and cache.stat().st_mtime >= max((p.stat().st_mtime for p in doc.src.rglob("*")), default=0) \
            and cache.stat().st_mtime >= SCRIPT.stat().st_mtime:
        data = json.loads(cache.read_text(encoding="utf-8"))
        return Reference(**data)
    try:
        ref = latex_reference(doc.src, doc.main)
    except (ValueError, OSError) as exc:
        print(f"  ! {doc.id}: no reference ({exc})", file=sys.stderr)
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(asdict(ref), ensure_ascii=False), encoding="utf-8")
    return ref


def score_all(out_dir: Path, docs: list[Doc]) -> dict[str, Any]:
    runs_dir = out_dir / "runs"
    run_data: dict[str, dict[str, Any]] = {}
    for run_file in sorted(runs_dir.glob("*/run.json")):
        run_data[run_file.parent.name] = json.loads(run_file.read_text(encoding="utf-8"))
    references = {d.id: load_reference(d, out_dir / "reference") for d in docs}
    for d in docs:
        if d.pages is None:
            d.pages = count_pages(d.pdf)
    results: dict[str, dict[str, Any]] = {}
    for parser, data in run_data.items():
        per_doc: dict[str, Any] = {}
        texts = {}
        for d in docs:
            path = runs_dir / parser / f"{d.id}.txt"
            texts[d.id] = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        # the control for a paper is this parser's output of the next paper it read successfully
        ok_ids = [d.id for d in docs if data["docs"].get(d.id, {}).get("ok")]
        spec = PARSERS.get(parser)
        latex = spec is None or spec.output == "markdown"  # an external command may well emit LaTeX
        for d in docs:
            info = data["docs"].get(d.id, {"ok": False, "error": NOT_RUN})
            row: dict[str, Any] = {"ok": bool(info.get("ok")), "error": info.get("error", ""),
                                   "seconds": info.get("seconds"), "pages": d.pages}
            if row["ok"]:
                k = ok_ids.index(d.id)
                other = ok_ids[(k + 1) % len(ok_ids)] if len(ok_ids) > 1 else None
                control = (canon_math(prepare_output(texts[other], latex=latex))
                           if other and references.get(d.id) else None)
                row.update(score_document(texts[d.id], references.get(d.id), control, latex=latex))
                if d.pages and row["seconds"] is not None:
                    row["s_per_page"] = row["seconds"] / d.pages
            per_doc[d.id] = row
        results[parser] = per_doc
    summary = {}
    for parser, per_doc in results.items():
        ok_rows = [r for r in per_doc.values() if r["ok"]]
        secs = sum(r["seconds"] or 0 for r in ok_rows)
        pages = sum(r["pages"] or 0 for r in ok_rows)
        run_summary = run_data[parser]["summary"]
        spec = PARSERS.get(parser)
        entry: dict[str, Any] = {
            "tier": spec.tier if spec else None, "license": spec.license if spec else "",
            "library": spec.dist if spec else "", "version": run_summary.get("version", ""),
            "docs_ok": len(ok_rows), "docs": sum(1 for r in per_doc.values() if r["error"] != NOT_RUN),
            NOT_RUN_KEY: sum(1 for r in per_doc.values() if r["error"] == NOT_RUN), "pages": pages,
            "s_per_page": secs / pages if pages else None, "startup_s": run_summary.get("startup_s"),
            "peak_rss_mb": run_summary.get("peak_rss_bytes", 0) / 2**20,
            "install_mb": (run_summary.get("install_bytes") or 0) / 2**20 or None,
            "install_scope": run_summary.get("install_scope", ""),
            "models_mb": (run_summary.get("models_bytes") or 0) / 2**20 or None,
            "network_sandbox": run_summary.get("network_sandbox", False),
            "errors": sorted({r["error"] for r in per_doc.values() if r.get("error") and r["error"] != NOT_RUN}),
        }
        for key in SUMMARY_KEYS:
            entry[key] = _mean([r.get(key) for r in ok_rows])
        for group in sorted({d.group for d in docs if d.group}):
            gids = {d.id for d in docs if d.group == group}
            grows = [r for k, r in per_doc.items() if k in gids and r["ok"]]
            entry[f"text_f1[{group}]"] = _mean([r.get("text_f1") for r in grows])
            entry[f"math_found[{group}]"] = _mean([r.get("math_found") for r in grows])
        summary[parser] = entry
    corpus = []
    for d in docs:
        ref = references.get(d.id)
        corpus.append({"id": d.id, "group": d.group, "title": d.title, "pages": d.pages,
                       "reference": None if ref is None else {
                           "main": ref.main, "tokens": len(text_tokens(ref.text)),
                           "display_math": sum(len(canon_math(e)) >= 8 for e in ref.display_math),
                           "tables": len(ref.tables), "table_rows": sum(len(t) for t in ref.tables),
                           "warnings": ref.warnings}})
    return {
        "schema_version": RESULTS_SCHEMA_VERSION,
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "machine": {"platform": platform.platform(), "machine": platform.machine(), "processor": _cpu_name(),
                    "memory_gb": _memory_gb(), "python": sys.version.split()[0]},
        "corpus": corpus, "summary": summary, "results": results,
        "runs": {p: _shareable_run_summary(d["summary"]) for p, d in run_data.items()},
    }


def _shareable_run_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """A run summary for results.json: local model folders shortened to their last two path parts
    (the results file may be shared, and absolute local paths say nothing about the parser)."""
    out = dict(summary)
    if out.get("model_dirs"):
        out["model_dirs"] = ["/".join(Path(d).parts[-2:]) for d in out["model_dirs"]]
    # "python" is the interpreter's version once the worker was ready, its path if it never was
    if isinstance(out.get("python"), str) and ("/" in out["python"] or "\\" in out["python"]):
        out["python"] = "/".join(Path(out["python"]).parts[-3:])
    return out


def _cpu_name() -> str:
    if sys.platform == "darwin":
        with contextlib.suppress(Exception):
            return subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True,
                                  timeout=5).stdout.strip()
    return platform.processor()


def _memory_gb() -> float | None:
    with contextlib.suppress(Exception):
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5).stdout
            return round(int(out) / 2**30, 1)
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    return None


def _fmt(value: Any, kind: str = "pct") -> str:
    if value is None:
        return "–"
    if kind == "pct":
        return f"{100 * value:.1f}"
    if kind == "pct2":
        return f"{100 * value:.2f}"
    if kind == "f3":
        return f"{value:.3f}"
    if kind == "f2":
        return f"{value:.2f}"
    if kind == "int":
        return f"{value:.0f}"
    return str(value)


def results_markdown(data: dict[str, Any]) -> str:
    summary = data["summary"]
    order = sorted(summary, key=lambda p: (summary[p]["tier"] if summary[p]["tier"] is not None else 9, p))
    has_ref = any(c["reference"] for c in data["corpus"])
    lines = [f"Generated {data['generated']} on {data['machine']['processor']} "
             f"({data['machine']['memory_gb']} GB, {data['machine']['platform']}).", ""]
    if has_ref:
        lines += [
            "| Parser | Tier | Text F1 | Recall | Prose recall | Precision | Reading order | Math ≥80 | Math score | "
            "Control ≥80 | Control score | Table cells | Table rows | Boilerplate % | Garbage % |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for p in order:
            s = summary[p]
            lines.append(
                f"| {p} | {s['tier'] if s['tier'] is not None else 'ext'} | {_fmt(s['text_f1'])} | "
                f"{_fmt(s['text_recall'])} | {_fmt(s['text_recall_prose'])} | {_fmt(s['text_precision'])} | "
                f"{_fmt(s['reading_order'])} | "
                f"{_fmt(s['math_found'])} | {_fmt(s['math_score'], 'f2')} | {_fmt(s['math_control'])} | "
                f"{_fmt(s['math_control_score'], 'f2')} | "
                f"{_fmt(s['table_cells'])} | {_fmt(s['table_rows'])} | {_fmt(s['boilerplate'], 'pct2')} | "
                f"{_fmt(s['garbage'], 'pct2')} |"
            )
    else:
        lines += ["| Parser | Tier | Boilerplate % | Garbage % |", "|---|---|---|---|"]
        for p in order:
            s = summary[p]
            lines.append(f"| {p} | {s['tier'] if s['tier'] is not None else 'ext'} | "
                         f"{_fmt(s['boilerplate'], 'pct2')} | {_fmt(s['garbage'], 'pct2')} |")
    lines += ["", "| Parser | Version | Docs OK | s/page | Start-up s | Peak RSS MB | Install MB | Models MB | "
              "No-network sandbox | License |", "|---|---|---|---|---|---|---|---|---|---|"]
    for p in order:
        s = summary[p]
        lines.append(
            f"| {p} | {s['version'] or '–'} | {s['docs_ok']}/{s['docs']}"
            f"{f' ({s[NOT_RUN_KEY]} not run)' if s.get(NOT_RUN_KEY) else ''} | {_fmt(s['s_per_page'], 'f3')} | "
            f"{_fmt(s['startup_s'], 'f2')} | {_fmt(s['peak_rss_mb'], 'int')} | {_fmt(s['install_mb'], 'f2')} | "
            f"{_fmt(s['models_mb'], 'int')} | {'yes' if s['network_sandbox'] else 'no'} | {s['license'] or '–'} |"
        )
    if has_ref:
        docs = [c for c in data["corpus"] if c["reference"]]
        lines += ["", "Text F1 per paper (%):", "",
                  "| Paper | Group | Pages | " + " | ".join(order) + " |",
                  "|---|---|---|" + "---|" * len(order)]
        for c in docs:
            cells = []
            for p in order:
                row = data["results"][p].get(c["id"], {})
                if row.get("ok"):
                    cells.append(_fmt(row.get("text_f1")))
                else:
                    cells.append("–" if row.get("error") == NOT_RUN else "fail")
            lines.append(f"| {c['id']} | {c['group']} | {c['pages']} | " + " | ".join(cells) + " |")
    errors = [(p, summary[p]["errors"]) for p in order if summary[p]["errors"]]
    if errors:
        lines += ["", "Failures:", ""] + [f"* {p}: {'; '.join(e)}" for p, e in errors]
    return "\n".join(lines) + "\n"


_GARBAGE_SPAN_RE = re.compile(r"\(cid:\d+\)|\ufffd|[\ue000-\uf8ff]+")


def _html_text(text: str) -> str:
    out, pos = [], 0
    for m in _GARBAGE_SPAN_RE.finditer(text):
        out.append(html.escape(text[pos : m.start()]))
        out.append(f"<mark>{html.escape(m.group(0))}</mark>")
        pos = m.end()
    out.append(html.escape(text[pos:]))
    return "".join(out)


_HTML_HEAD = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{title}</title>
<style>body{{font:13px/1.4 system-ui,sans-serif;margin:16px}}table{{border-collapse:collapse}}
td,th{{border:1px solid #ccc;padding:4px 6px;vertical-align:top}}th{{background:#f4f4f4;position:sticky;top:0}}
pre{{white-space:pre-wrap;margin:0;font:12px/1.35 ui-monospace,monospace;max-height:70vh;overflow:auto}}
td.page{{min-width:{width}px;max-width:{width}px}}mark{{background:#fbb}}.num{{text-align:right}}</style></head><body>
"""


def write_html(out_dir: Path, data: dict[str, Any], docs: list[Doc]) -> Path:
    """Side-by-side view: one row per PDF page, one column per parser (local files only)."""
    html_dir = out_dir / "html"
    html_dir.mkdir(parents=True, exist_ok=True)
    parsers = sorted(data["summary"], key=lambda p: (data["summary"][p]["tier"] or 0, p))
    keys = ("text_f1", "reading_order", "math_found", "table_rows", "boilerplate", "garbage", "s_per_page")
    index = [_HTML_HEAD.format(title="Orange PDF parser comparison", width=300),
             "<h1>PDF parser comparison</h1><p>Local file with extracted paper text: do not share or commit.</p>",
             "<table><tr><th>Document</th><th>Pages</th>" + "".join(f"<th>{html.escape(p)}<br>F1 / garbage %</th>"
                                                                    for p in parsers) + "</tr>"]
    for d in docs:
        texts = {}
        for p in parsers:
            path = out_dir / "runs" / p / f"{d.id}.txt"
            raw = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
            texts[p] = visible_text(raw).split("\x0c") if raw else []
        n_pages = max([len(t) for t in texts.values()] + [d.pages or 0])
        page = [_HTML_HEAD.format(title=html.escape(d.id), width=360),
                f"<h1>{html.escape(d.id)}</h1><p><a href='index.html'>index</a> · {html.escape(d.title)}</p>",
                "<table><tr><th>Metric</th>" + "".join(f"<th>{html.escape(p)}</th>" for p in parsers) + "</tr>"]
        for key in keys:
            cells = []
            for p in parsers:
                row = data["results"][p].get(d.id, {})
                kind = "f3" if key == "s_per_page" else "pct"
                cells.append(f"<td class='num'>{_fmt(row.get(key), kind) if row.get('ok') else 'fail'}</td>")
            page.append(f"<tr><td>{key}</td>{''.join(cells)}</tr>")
        page.append("</table><h2>Pages</h2><table><tr><th>#</th>" + "".join(f"<th>{html.escape(p)}</th>"
                                                                               for p in parsers) + "</tr>")
        for number in range(n_pages):
            cells = "".join(
                f"<td class='page'><pre>{_html_text(texts[p][number]) if number < len(texts[p]) else ''}</pre></td>"
                for p in parsers)
            page.append(f"<tr><td>{number + 1}</td>{cells}</tr>")
        page.append("</table></body></html>")
        (html_dir / f"{d.id}.html").write_text("".join(page), encoding="utf-8")
        row_cells = []
        for p in parsers:
            row = data["results"][p].get(d.id, {})
            row_cells.append(f"<td class='num'>{_fmt(row.get('text_f1'))} / {_fmt(row.get('garbage'), 'pct2')}</td>"
                             if row.get("ok") else "<td>fail</td>")
        index.append(f"<tr><td><a href='{html.escape(d.id)}.html'>{html.escape(d.id)}</a></td>"
                     f"<td class='num'>{d.pages or ''}</td>{''.join(row_cells)}</tr>")
    index.append("</table></body></html>")
    (html_dir / "index.html").write_text("".join(index), encoding="utf-8")
    return html_dir / "index.html"


# ============================================================================================
# arXiv fetch
# ============================================================================================


class _Fetcher:
    def __init__(self, delay: float = ARXIV_DELAY_S) -> None:
        self.delay = delay
        self._last = 0.0

    def get(self, url: str, *, attempts: int = 3) -> bytes:
        for attempt in range(attempts):
            wait = self._last + self.delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(request, timeout=180) as response:
                    return response.read(300 * 2**20)
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 500, 502, 503, 504) and attempt + 1 < attempts:
                    retry = exc.headers.get("Retry-After", "")
                    time.sleep(min(60.0, float(retry)) if retry.isdigit() else 10.0 * (attempt + 1))
                    continue
                raise
            finally:
                self._last = time.monotonic()
        raise RuntimeError(f"giving up on {url}")  # pragma: no cover


def unpack_source(data: bytes, dest: Path) -> str:
    """Unpack an arXiv e-print (gzip'd tar or gzip'd single file) into ``dest``; returns the kind."""
    if data[:2] == b"\x1f\x8b":
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
            data = gz.read(500 * 2**20)
    if data[:5] == b"%PDF-":
        raise ValueError("no LaTeX source (PDF-only submission)")
    dest.mkdir(parents=True, exist_ok=True)
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data))
    except tarfile.TarError:
        (dest / "main.tex").write_bytes(data)
        return "single file"
    with archive:
        members = []
        for member in archive.getmembers():
            if not member.isfile() or member.size > 100 * 2**20:
                continue
            target = (dest / member.name).resolve()
            if not _contained(dest, target):
                continue
            members.append(member)
        archive.extractall(dest, members=members, filter="data")
    return "tar"


def fetch_papers(papers: list[Paper], dest: Path, *, force: bool = False, delay: float = ARXIV_DELAY_S) -> int:
    fetcher = _Fetcher(delay)
    failures = 0
    for paper in papers:
        folder = dest / safe_id(paper.id)
        folder.mkdir(parents=True, exist_ok=True)
        pdf, src = folder / "paper.pdf", folder / "src"
        try:
            if force or not pdf.is_file():
                data = fetcher.get(f"{ARXIV_BASE}/pdf/{paper.id}")
                if not data.startswith(b"%PDF-"):
                    raise ValueError("the PDF endpoint did not return a PDF")
                pdf.write_bytes(data)
            if force or not src.is_dir():
                if src.exists():
                    shutil.rmtree(src)
                kind = unpack_source(fetcher.get(f"{ARXIV_BASE}/e-print/{paper.id}"), src)
                print(f"  {paper.id}: source {kind}")
            print(f"✓ {paper.id}  {paper.title[:70]}")
        except (OSError, ValueError, urllib.error.URLError, tarfile.TarError) as exc:
            failures += 1
            print(f"✗ {paper.id}: {exc}", file=sys.stderr)
    return failures


# ============================================================================================
# setup of the optional parser environments
# ============================================================================================


def workspace_exclude_newer() -> str:
    try:
        data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        return str(data["tool"]["uv"]["exclude-newer"])
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return ""


def component_env(root: Path, name: str) -> dict[str, str]:
    """Environment variables that keep a component's models inside ``<root>/<name>``."""
    base = root / name
    env = {"HF_HOME": str(base / "hf")}
    if name == "mineru":
        env["MINERU_HOME"] = str(base / "home")
    if name == "docling":
        env["DOCLING_ARTIFACTS_PATH"] = str(base / "models")
    return env


def setup_components(root: Path, names: list[str], *, python: str = "3.12", models: bool = True) -> int:
    uv = shutil.which("uv")
    if not uv:
        print("setup needs uv (https://docs.astral.sh/uv/)", file=sys.stderr)
        return 2
    cutoff = workspace_exclude_newer()
    failures = 0
    for name in names:
        component = SETUP_COMPONENTS[name]
        base = root / name
        venv = base / ".venv"
        env = {**os.environ, **TELEMETRY_OFF, **component_env(root, name)}
        if cutoff:
            env["UV_EXCLUDE_NEWER"] = cutoff  # the same 7-day supply-chain rule as the workspace lock
        print(f"== {name}: {venv}")
        steps = [[uv, "venv", "--python", python, str(venv)],
                 [uv, "pip", "install", "--python", str(venv / "bin" / "python"), *component["requirements"]]]
        if models:
            steps += [[str(venv / "bin" / cmd[0]), *[a.replace("{root}", str(base)) for a in cmd[1:]]]
                      for cmd in component["models"]]
        for step in steps:
            if step[0] == uv and step[1] == "venv" and venv.exists():
                continue
            print("  $ " + " ".join(shlex.quote(a) for a in step))
            if subprocess.run(step, env=env).returncode != 0:
                failures += 1
                print(f"  ✗ {name} failed", file=sys.stderr)
                break
        size = _tree_bytes(base) / 2**30 if base.exists() else 0
        print(f"  {name}: {size:.2f} GB in {base}")
    return 1 if failures else 0


# ============================================================================================
# CLI
# ============================================================================================


def _parse_pairs(items: Sequence[str] | None, what: str) -> dict[str, str]:
    pairs = {}
    for item in items or ():
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise SystemExit(f"{what} expects NAME=VALUE, got {item!r}")
        pairs[key] = value
    return pairs


def build_configs(args: argparse.Namespace) -> list[ParserConfig]:
    pythons = _parse_pairs(args.python, "--python")
    commands = _parse_pairs(args.command, "--command")
    extra_env: dict[str, dict[str, str]] = {}
    for item in args.env or ():
        scope, sep, assignment = item.partition(":")
        key, sep2, value = assignment.partition("=")
        if not sep or not sep2:
            raise SystemExit(f"--env expects NAME:KEY=VALUE (NAME '*' for every parser), got {item!r}")
        extra_env.setdefault(scope, {})[key] = value
    names = [n.strip() for n in (args.parsers.split(",") if args.parsers else []) if n.strip()]
    tier1_root = Path(args.tier1_root).expanduser().resolve() if args.tier1_root else None
    if not names:
        names = list(TIER0_DEFAULT)
        if tier1_root:  # the slow variants only when named (docling-formula: over a minute per page)
            names += [s.name for s in PARSERS.values() if s.tier == 1 and not s.slow
                      and (tier1_root / s.env_dir / ".venv").is_dir()]
    names += [n for n in commands if n not in names]
    configs = []
    for name in names:
        env = {**extra_env.get("*", {}), **extra_env.get(name, {})}
        if name in commands:
            configs.append(ParserConfig(name=name, command=commands[name], env=env))
            continue
        spec = PARSERS.get(name)
        if spec is None:
            raise SystemExit(f"unknown parser {name!r}; known: {', '.join(PARSERS)} (or --command {name}=...)")
        python = pythons.get(name, "")
        if not python and spec.tier == 1 and tier1_root:
            python = str(tier1_root / spec.env_dir / ".venv" / "bin" / "python")
            env = {**component_env(tier1_root, spec.env_dir), **env}
        if not python and spec.tier == 0 and tier1_root and name != "orange" \
                and (tier1_root / "tier0" / ".venv").is_dir():
            python = str(tier1_root / "tier0" / ".venv" / "bin" / "python")
        configs.append(ParserConfig(name=name, python=python or sys.executable, env=env, spec=spec))
    return configs


def cmd_run(args: argparse.Namespace) -> int:
    input_dir = Path(args.input).expanduser().resolve()
    out_dir = Path(args.out).expanduser().resolve()
    if _contained(REPO_ROOT, out_dir):
        print("warning: --out is inside the repository; extracted paper text must never be committed",
              file=sys.stderr)
    papers = load_papers(Path(args.papers)) if args.papers and Path(args.papers).is_file() else []
    docs = discover_docs(input_dir, papers)
    if args.limit:
        docs = docs[: args.limit]
    if not docs:
        print(f"no PDFs in {input_dir}", file=sys.stderr)
        return 2
    print(f"{len(docs)} document(s); output in {out_dir}")
    for cfg in build_configs(args):
        run_dir = out_dir / "runs" / cfg.name
        if run_dir.exists():
            shutil.rmtree(run_dir)
        if cfg.command:
            print(f"-> {cfg.name} (external command)")
            data = run_command_parser(cfg, docs, run_dir, doc_timeout=args.timeout, offline=args.offline,
                                      no_network=args.no_network, allow_localhost=args.allow_localhost)
        else:
            assert cfg.spec is not None
            if not python_has_modules(cfg.python, cfg.spec.modules):
                print(f"-> {cfg.name}: skipped, {'/'.join(cfg.spec.modules)} not importable by {cfg.python}"
                      + (" (try: uv run --with pypdfium2 --with pdfminer.six ...)" if cfg.spec.tier == 0 else
                         " (see: setup --root DIR, then --tier1-root DIR)"))
                continue
            print(f"-> {cfg.name} ({cfg.python})")
            data = run_worker_parser(cfg, docs, run_dir, doc_timeout=args.timeout,
                                     startup_timeout=args.startup_timeout, offline=args.offline,
                                     no_network=args.no_network, allow_localhost=args.allow_localhost)
        ok = sum(1 for r in data["docs"].values() if r.get("ok"))
        s = data["summary"]
        print(f"   {ok}/{len(docs)} ok, {s['wall_s']} s wall, peak RSS {s['peak_rss_bytes'] / 2**20:.0f} MB"
              + (f", start-up {s['startup_s']} s" if s.get("startup_s") is not None else ""))
    return 0


def redact_home(text: str) -> str:
    """Replace the user's home directory with ``~`` (results files may be shared)."""
    home = str(Path.home())
    return text.replace(home, "~") if len(home) > 1 else text


def cmd_score(args: argparse.Namespace) -> int:
    input_dir = Path(args.input).expanduser().resolve()
    out_dir = Path(args.out).expanduser().resolve()
    papers = load_papers(Path(args.papers)) if args.papers and Path(args.papers).is_file() else []
    docs = discover_docs(input_dir, papers)
    if args.limit:
        docs = docs[: args.limit]
    data = score_all(out_dir, docs)
    text = redact_home(json.dumps(data, indent=1, ensure_ascii=False))
    (out_dir / "results.json").write_text(text, encoding="utf-8")
    md = results_markdown(data)
    (out_dir / "results.md").write_text(md, encoding="utf-8")
    index = write_html(out_dir, data, docs)
    print(md)
    print(f"results: {out_dir / 'results.json'}\nside-by-side: {index}")
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    code = cmd_run(args)
    return code or cmd_score(args)


def cmd_fetch(args: argparse.Namespace) -> int:
    papers = load_papers(Path(args.papers))
    if args.ids:
        wanted = set(args.ids.split(","))
        papers = [p for p in papers if p.id in wanted]
    dest = Path(args.dest).expanduser().resolve()
    if _contained(REPO_ROOT, dest):
        print("refusing to download papers into the repository; choose a folder outside it", file=sys.stderr)
        return 2
    return 1 if fetch_papers(papers, dest, force=args.force) else 0


def cmd_parsers(args: argparse.Namespace) -> int:
    for spec in PARSERS.values():
        print(f"{spec.name:16} tier {spec.tier}{'  (slow: only with --parsers)' if spec.slow else ''}  {spec.license}"
              f"\n{'':16} {spec.note}")
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser().resolve()
    if _contained(REPO_ROOT, root):
        print("refusing to install parser environments inside the repository", file=sys.stderr)
        return 2
    return setup_components(root, args.components, python=args.python_version, models=not args.no_models)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else "",
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="download arXiv PDFs + LaTeX sources (export.arxiv.org, 3 s apart)")
    f.add_argument("--papers", default=str(DEFAULT_PAPERS))
    f.add_argument("--dest", required=True)
    f.add_argument("--ids", help="comma-separated subset of the paper ids")
    f.add_argument("--force", action="store_true")
    f.set_defaults(func=cmd_fetch)

    s = sub.add_parser("setup", help="create the optional parser environments (uv) outside the repository")
    s.add_argument("--root", required=True)
    s.add_argument("components", nargs="+", choices=sorted(SETUP_COMPONENTS))
    s.add_argument("--python-version", default="3.12")
    s.add_argument("--no-models", action="store_true", help="install packages only, no model downloads")
    s.set_defaults(func=cmd_setup)

    for name, func, help_text in (("run", cmd_run, "run parsers over the PDFs"),
                                  ("score", cmd_score, "score earlier runs, write results + HTML"),
                                  ("bench", cmd_bench, "run + score")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--input", required=True, help="folder of PDFs or of <name>/paper.pdf (+ src/)")
        p.add_argument("--out", required=True, help="output folder (contains paper text: keep it private)")
        p.add_argument("--papers", default=str(DEFAULT_PAPERS), help="paper metadata (group / title / main)")
        p.add_argument("--limit", type=int, default=0, help="only the first N documents")
        if name != "score":
            p.add_argument("--parsers", help=f"comma-separated, default: {','.join(TIER0_DEFAULT)} + the tier-1 "
                           "parsers found under --tier1-root, except the slow ones (mineru-standard, docling-formula)")
            p.add_argument("--python", action="append", metavar="NAME=PYTHON", help="interpreter for a parser")
            p.add_argument("--command", action="append", metavar="NAME=TEMPLATE",
                           help="external parser command with {pdf} and {out}; it may run anywhere, even a server")
            p.add_argument("--env", action="append", metavar="NAME:KEY=VALUE", help="extra env for a parser ('*': all)")
            p.add_argument("--tier1-root", help="folder made by `setup` (MinerU / Docling / tier-0 environments)")
            p.add_argument("--timeout", type=float, default=900.0, help="seconds per document")
            p.add_argument("--startup-timeout", type=float, default=900.0, help="seconds for import + models")
            p.add_argument("--offline", action="store_true", help="HF_HUB_OFFLINE / local models only")
            p.add_argument("--no-network", action="store_true",
                           help="run parsers in an OS sandbox without outbound network (localhost included)")
            p.add_argument("--allow-localhost", action="store_true",
                           help="with --no-network: still allow connections to this computer, e.g. to a model "
                                "server reached through an SSH tunnel (a proxy on this computer could forward them)")
        p.set_defaults(func=func)

    pl = sub.add_parser("parsers", help="list the known parsers")
    pl.set_defaults(func=cmd_parsers)

    w = sub.add_parser("worker", help=argparse.SUPPRESS)
    w.add_argument("--parser", required=True)
    w.add_argument("--adapter")
    w.add_argument("--docs", required=True)
    w.add_argument("--out-dir", required=True)
    w.add_argument("--events", required=True)
    w.add_argument("--option", action="append")
    w.set_defaults(func=worker_main)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdout.reconfigure(line_buffering=True)  # progress shows up in redirected logs
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
