"""Local, one-way Word export through an external pandoc (``docs/dev/WRITING.md``)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree

from pydantic import BaseModel, Field

from orange_core.i18n import t
from orange_core.literature.bibtex import escape_latex
from orange_core.literature.library import LibraryEntry
from orange_core.papers import engine
from orange_core.papers.build import BuildIssue, Prepared, Stage
from orange_core.papers.errors import PandocNotFound, WordOptionInvalid
from orange_core.papers.worddoc import (
    build_reference_docx,
    check_reference_docx,
    docx_pictures,
    docx_text,
    missing_passages,
    strip_reference_media,
)
from orange_core.papers.wordfinish import finish
from orange_core.papers.wordlook import LABEL_MARK, TABLE_MARK
from orange_core.papers.wordscan import calls
from orange_core.papers.wordtex import WordFigure, WordSource, flatten
from orange_core.resources import content_root

__all__ = [
    "MIN_PANDOC",
    "CslResolved",
    "PandocInfo",
    "PandocRun",
    "WordResult",
    "csl_items",
    "export",
    "figure_converter",
    "find_pandoc",
    "pandoc_report",
    "prepare_figures",
    "read_log",
    "read_reference_doc",
    "resolve_csl",
    "run_pandoc",
]

MIN_PANDOC = (3, 1)
MIN_PANDOC_TEXT = "3.1"
_MAX_CSL_BYTES = 1024 * 1024
_TOKEN_LENGTH = 200  # of a skipped command in the report
_FILTER = Path(__file__).with_name("word_filter.lua")
_CSL_NS = "http://purl.org/net/xbiblio/csl"
_BUNDLED_CSL = frozenset({"gb7714-2015-numeric", "gb7714-2015-author-date"})
_HAN = re.compile(r"[\u3400-\u9fff]")
_KANA = re.compile(r"[\u3040-\u30ff]")
_XML_DECLARATION = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


@dataclass(frozen=True)
class PandocInfo:
    path: str
    version: tuple[int, ...]
    version_text: str
    lua: bool


@dataclass(frozen=True)
class FigureConverter:
    name: str
    path: str


@dataclass(frozen=True)
class CslResolved:
    id: str
    path: Path | None = None
    data: bytes | None = None


@dataclass
class PandocRun:
    returncode: int
    timed_out: bool
    duration_s: float
    stderr: str


class WordResult(BaseModel):
    ok: bool
    stage: Stage
    paper: str
    file: str | None = None
    sha256: str | None = None
    bytes: int = 0
    pandoc_version: str | None = None
    csl: str | None = None
    reference_doc: Literal["default", "custom"] = "default"
    figure_converter: str | None = None
    sources_sha256: str | None = None
    equations: int = 0
    figures: int = 0
    tables: int = 0
    cited: list[str] = Field(default_factory=list)
    layout_ignored: int = 0
    timed_out: bool = False
    duration_ms: int | None = None
    errors: list[BuildIssue] = Field(default_factory=list)
    warnings: list[BuildIssue] = Field(default_factory=list)

    def as_json(self) -> dict[str, object]:
        return self.model_dump(mode="json")


def _version_info(path: str) -> PandocInfo | None:
    result = engine._run_quiet([path, "--version"], timeout=15)
    if result is None or result.returncode != 0:
        return None
    text = result.stdout.decode("utf-8", "replace")
    first = text.splitlines()[0] if text.splitlines() else ""
    match = re.search(r"\bpandoc\s+(\d+(?:\.\d+)+)", first, re.IGNORECASE)
    if match is None:
        return None
    version_text = match.group(1)
    version = tuple(int(part) for part in version_text.split("."))
    features = next((line for line in text.splitlines() if line.startswith("Features:")), "")
    lua = bool(re.search(r"(?:^|\s)\+lua(?:\s|$)", features))
    return PandocInfo(path=path, version=version, version_text=version_text, lua=lua)


def _pandoc_error(reason: str, info: PandocInfo | None = None) -> PandocNotFound:
    return PandocNotFound(
        f"pandoc is not usable for Word export ({reason})",
        details={
            "reason": reason,
            "version": info.version_text if info else "",
            "minimum": MIN_PANDOC_TEXT,
            "path": info.path if info else "",
        },
    )


def find_pandoc(which: Callable[[str], str | None] = shutil.which) -> PandocInfo:
    """Find pandoc on PATH or in the usual per-user folders and require 3.1+ with Lua."""
    path = which("pandoc")
    if not path:
        for folder in (Path("/usr/local/bin"), Path("/opt/homebrew/bin"), Path.home() / ".local" / "bin"):
            candidate = folder / "pandoc"
            if candidate.is_file() and os.access(candidate, os.X_OK):
                path = str(candidate)
                break
    if not path:
        raise _pandoc_error("missing")
    info = _version_info(path)
    if info is None:
        raise _pandoc_error("missing")
    if info.version < MIN_PANDOC:
        raise _pandoc_error("too_old", info)
    if not info.lua:
        raise _pandoc_error("no_lua", info)
    return info


def pandoc_report() -> dict[str, object]:
    """Doctor-friendly discovery report; never raises."""
    try:
        info = find_pandoc()
    except PandocNotFound as exc:
        return {
            "available": False,
            "reason": exc.details.get("reason", "missing"),
            "version": exc.details.get("version") or None,
            "minimum": MIN_PANDOC_TEXT,
            "path": exc.details.get("path") or None,
            "figure_converter": None,
        }
    converter = figure_converter()
    return {
        "available": True,
        "reason": None,
        "version": info.version_text,
        "minimum": MIN_PANDOC_TEXT,
        "path": info.path,
        "lua": info.lua,
        "figure_converter": converter.name if converter else None,
    }


def figure_converter(which: Callable[[str], str | None] = shutil.which) -> FigureConverter | None:
    """The first available PDF-to-PNG converter in the export's deterministic order."""
    for name in ("pdftocairo", "pdftoppm", "gs", "sips"):
        path = which(name)
        if path:
            return FigureConverter(name, path)
    return None


def _image_command(text: str, file: str, replacement: str, *, whole_command: bool) -> str:
    for call in calls(text, {"includegraphics": "om"}):
        if call.args[1].text.startswith(file + "."):
            start, end = (call.start, call.end) if whole_command else (call.args[1].start + 1, call.args[1].end - 1)
            return text[:start] + replacement + text[end:]
    return text


def prepare_figures(
    source: WordSource,
    prepared: Prepared,
    folder: Path,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> str | None:
    """Materialize checked image bytes and convert PDF figures; return the converter used."""
    converter = figure_converter(which)
    used: str | None = None
    for figure in source.figures:
        data = prepared.figure_data.get(figure.path, b"")
        kind = "png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "jpg" if data.startswith(b"\xff\xd8\xff") else "pdf" if data.startswith(b"%PDF-") else "unknown"
        failure: str | None = None
        low_resolution = False
        if kind in ("png", "jpg"):
            (folder / f"{figure.file}.{kind}").write_bytes(data)
            source.tex = _image_command(source.tex, figure.file, f"{figure.file}.{kind}", whole_command=False)
            continue
        if kind == "pdf" and converter is None:
            failure = "pdftocairo, pdftoppm, gs, sips"
        elif kind == "pdf":
            assert converter is not None
            pdf = folder / f"{figure.file}.pdf"
            pdf.write_bytes(data)
            output = folder / f"{figure.file}.png"
            if converter.name in ("pdftocairo", "pdftoppm"):
                argv = [converter.path, "-png", "-r", "300", "-singlefile", "-cropbox", pdf.name, figure.file]
            elif converter.name == "gs":
                argv = [converter.path, "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dFirstPage=1", "-dLastPage=1", "-dUseCropBox", "-sDEVICE=png16m", "-r300", f"-sOutputFile={output.name}", pdf.name]
            else:
                argv = [converter.path, "-s", "format", "png", pdf.name, "--out", str(output)]
                low_resolution = True
            try:
                result = run(argv, cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False, env=engine._base_env())
                if result.returncode != 0 or not output.is_file():
                    failure = f"{converter.name}: exit {result.returncode}"
                else:
                    used = converter.name
            except (OSError, subprocess.SubprocessError) as exc:
                failure = f"{converter.name}: {type(exc).__name__}"
        else:
            failure = "not a PNG, JPEG or PDF"
        if failure is None:
            if low_resolution:
                source.issues.append(_figure_issue(figure, "figure_low_resolution", "sips"))
            continue
        placeholder = t("papers.word.figure_placeholder", prepared.toml.paper_language, path=escape_latex(figure.path))
        source.tex = _image_command(source.tex, figure.file, placeholder, whole_command=True)
        source.issues.append(_figure_issue(figure, "figure_not_converted", failure))
    return used


def _figure_issue(figure: WordFigure, code: str, detail: str | None) -> BuildIssue:
    return BuildIssue(
        severity="warning", stage="word", code=code, file=figure.source_file, line=figure.source_line,
        token=figure.path, detail=detail,
    )


def csl_items(entries: Iterable[LibraryEntry], keys: Iterable[str]) -> list[dict[str, object]]:
    """CSL-JSON for exactly the cited, citable entries, without Orange-internal fields."""
    wanted = list(dict.fromkeys(keys))
    by_key = {entry.citekey: entry for entry in entries}
    out: list[dict[str, object]] = []
    for key in wanted:
        entry = by_key.get(key)
        if entry is None or not entry.citable:
            continue
        item = dict(entry.csl)
        item["id"] = entry.citekey
        for field in ("abstract", "note", "custom"):
            item.pop(field, None)
        if not item.get("language"):
            title = str(item.get("title") or "")
            item["language"] = "zh-CN" if _HAN.search(title) else "ja" if _KANA.search(title) else "en-US"
        out.append(item)
    return out


def _option_error(field: str, reason: str, **details: object) -> WordOptionInvalid:
    return WordOptionInvalid(
        f"invalid Word export option {field}: {reason}", details={"field": field, "reason": reason, **details}
    )


def _read_user_file(value: str, field: str, max_bytes: int, suffix: str) -> bytes:
    raw = value.strip()
    if not raw:
        raise _option_error(field, "empty")
    if not raw.startswith("~") and not Path(raw).is_absolute():
        raise _option_error(field, "not_absolute")
    if not raw.lower().endswith(suffix):
        raise _option_error(field, "extension")
    path = Path(raw).expanduser()
    if path.is_symlink():
        raise _option_error(field, "link")
    try:
        # O_NONBLOCK: opening a FIFO would otherwise wait for a writer, before the check below
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        fd = os.open(path, flags | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        if exc.errno in (getattr(os, "ELOOP", 40),):
            raise _option_error(field, "link") from exc
        raise _option_error(field, "missing" if exc.errno == 2 else "unreadable") from exc
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise _option_error(field, "not_a_file")
        if info.st_size > max_bytes:
            raise _option_error(field, "too_large")
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise _option_error(field, "too_large")
    return data


def resolve_csl(value: str | None, language: str) -> CslResolved:
    """Resolve a bundled style id or validate a custom local CSL file."""
    default = "gb7714-2015-numeric" if language.startswith("zh") else "chicago-author-date"
    style = (value or "").strip() or default
    if style in _BUNDLED_CSL:
        return CslResolved(style, content_root() / "csl" / f"{style}.csl")
    if style == "chicago-author-date":
        return CslResolved(style)
    data = _read_user_file(style, "csl", _MAX_CSL_BYTES, ".csl")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _option_error("csl", "not_utf8") from exc
    if _XML_DECLARATION.search(text):
        raise _option_error("csl", "doctype")
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise _option_error("csl", "invalid_xml") from exc
    if root.tag != f"{{{_CSL_NS}}}style":
        raise _option_error("csl", "not_csl")
    for link in root.iter(f"{{{_CSL_NS}}}link"):
        if link.attrib.get("rel") == "independent-parent":
            parent = link.attrib.get("href", "")[:500]
            raise _option_error("csl", "dependent_style", parent=parent)
    return CslResolved("custom", data=data)


def read_reference_doc(value: str | None) -> bytes | None:
    """Validate and read a custom reference DOCX; ``None`` selects pandoc's patched default."""
    if value is None or not value.strip():
        return None
    data = _read_user_file(value, "reference_doc", 20 * 1024 * 1024, ".docx")
    reason = check_reference_docx(data)
    if reason is not None:
        raise _option_error("reference_doc", reason)
    try:
        return strip_reference_media(data)
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError, RuntimeError) as exc:
        raise _option_error("reference_doc", "not_docx") from exc


# what pandoc skips and Word needs not say: sizes and fonts, rules, and what only sets the page
_LAYOUT = re.compile(
    r"\\(?:tiny|scriptsize|footnotesize|small|normalsize|[lL]arge|LARGE|[hH]uge|normalfont|selectfont|mdseries|upshape|(?:rm|sf|tt)family|s[cf]|normalcolor|"
    r"boldmath|unboldmath|(?:top|mid|bottom)rule|hline|vrule|maketitle|sloppy|fussy|(?:flush|ragged)bottom|frenchspacing|(?:single|onehalf|double)spacing|"
    r"allowbreak|nobreak|leavevmode|null|protect|hfil|hss|vss|balance|FloatBarrier|onecolumn|twocolumn|justifying|"
    r"(?:this)?pagestyle\s*\{[^{}]*\}|linespread\s*\{[^{}]*\}|fontsize\s*\{[^{}]*\}\s*\{[^{}]*\}|(?:begin|end)\s*\{(?:flush(?:left|right)|orangecaption|orangebelow|orangenote)\})|\\[,;:!\\]"
)


_MARKS = re.compile(rf"\\hypertarget\s*\{{(?:{TABLE_MARK}|{LABEL_MARK})\d+\}}\s*\{{\}}")


def _unmarked(value: object) -> str:
    """What pandoc says about the text, without the link targets that only ``wordfinish`` needs."""
    return _MARKS.sub("", str(value or ""))


def _find_contents(tex: str, contents: str, after: int) -> int:
    """Offset of ``contents`` in ``tex`` at or after ``after``, white space apart: pandoc re-breaks
    the formulas it logs."""
    kept = [(i, ch) for i, ch in enumerate(tex) if not ch.isspace()]
    dense = "".join(ch for _, ch in kept)
    wanted = "".join(contents.split())
    first = next((n for n, (i, _) in enumerate(kept) if i >= after), len(kept))
    n = dense.find(wanted, first) if wanted else -1
    if n < 0 and len(wanted) > 40:
        n = dense.find(wanted[:40], first)
    return kept[n][0] if n >= 0 else -1


def _log_place(
    item: dict[str, object], source: WordSource | None, seen_at: dict[str, int] | None = None
) -> tuple[str | None, int | None]:
    line = item.get("line")
    if isinstance(line, int) and source is not None and 1 <= line <= len(source.line_map):
        return source.line_map[line - 1]
    contents = item.get("contents")
    if source is not None and isinstance(contents, str) and contents:
        seen_at = {} if seen_at is None else seen_at
        # equal formulas are logged once each, in the order they stand
        offset = _find_contents(source.tex, contents, seen_at.get(contents, 0))
        if offset >= 0:
            seen_at[contents] = offset + 1
            index = source.tex.count("\n", 0, offset)
            return source.line_map[index]
    source_name = item.get("source")
    return (str(source_name), line if isinstance(line, int) else None) if source is None and source_name else (None, line if isinstance(line, int) else None)


def read_log(text: str, source: WordSource | None = None) -> tuple[list[BuildIssue], int]:
    """Translate pandoc's JSON messages into deterministic Word warnings and a layout-skip count."""
    try:
        raw = json.loads(text) if text.strip() else []
    except ValueError:
        return [], 0
    if not isinstance(raw, list):
        return [], 0
    issues: list[BuildIssue] = []
    layout = 0
    seen: set[tuple[object, object, object, object]] = set()
    seen_at: dict[str, int] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or "")
        contents = item.get("contents")
        key = (kind, item.get("line"), item.get("column"), contents if isinstance(contents, str) else item.get("message"))
        if key in seen and kind != "CouldNotConvertTeXMath":
            continue
        seen.add(key)
        verbosity = str(item.get("verbosity") or "WARNING")
        if kind == "SkippedContent":
            shown = str(contents or "")
            if _LAYOUT.fullmatch(shown.strip()):
                layout += 1
                continue
        elif kind not in ("CouldNotConvertTeXMath", "CouldNotFetchResource") and verbosity != "WARNING":
            continue
        if kind not in ("SkippedContent", "CouldNotConvertTeXMath", "CouldNotFetchResource") and verbosity != "WARNING":
            continue
        file, line = _log_place(item, source, seen_at)
        base = {"severity": "warning", "stage": "word", "file": file, "line": line}
        if kind == "CouldNotConvertTeXMath":
            issues.append(BuildIssue(**base, code="math_as_tex", detail=_unmarked(contents)[:120]))
        elif kind == "SkippedContent":
            issues.append(BuildIssue(**base, code="command_skipped", token=_unmarked(contents)[:_TOKEN_LENGTH]))
        elif kind == "CouldNotFetchResource":
            issues.append(BuildIssue(**base, code="figure_not_converted", token=str(item.get("path") or contents or "")[:300], detail=str(item.get("message") or "")[:300]))
        elif kind:
            message = _unmarked(item.get("pretty") or item.get("message") or contents or kind)[:500]
            issues.append(BuildIssue(**base, code="pandoc_message", message=message))
    return issues, layout


def _named_in_log(text: str) -> list[tuple[int, str]]:
    """The skipped commands of pandoc's log as far as the report shows them: ``(line, what was skipped)``."""
    try:
        items = [item for item in json.loads(text or "[]") if isinstance(item, dict) and item.get("type") == "SkippedContent"]
    except (TypeError, ValueError):
        return []
    return [(item["line"], _unmarked(item.get("contents"))[:_TOKEN_LENGTH]) for item in items if isinstance(item.get("line"), int)]


def _kill_process(process: subprocess.Popen[bytes]) -> None:
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:  # pragma: no cover - Windows
            process.kill()
    except (ProcessLookupError, PermissionError):
        pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:  # pragma: no cover
        pass


def run_pandoc(
    info: PandocInfo,
    folder: Path,
    *,
    timeout_s: float,
    source_date_epoch: int,
    cited: bool,
    csl: bool,
    bundled_csl: bool,
    language: str,
) -> PandocRun:
    """Run one sandboxed pandoc process in an already prepared private folder."""
    argv = [info.path, "--sandbox", "-f", "latex-auto_identifiers", "-t", "docx"]
    if cited:
        argv.append("--citeproc")
    argv += ["-L", "word.lua", "--number-sections"]
    if cited:
        argv += ["--bibliography", "references.json"]
    if csl:
        argv += ["--csl", "style.csl"]
    argv += [
        "--reference-doc", "reference.docx", "--data-dir", str(folder / "data"), "--log", "pandoc-log.json",
        "-M", "lang=" + ("zh-Hans" if language.startswith("zh") else "en-US"), "-M", "link-citations=true",
    ]
    if bundled_csl:
        argv += ["-M", "orange-etal=true"]
    argv += ["main.tex", "-o", "out.docx"]
    env = engine._base_env()
    env["SOURCE_DATE_EPOCH"] = str(source_date_epoch)
    started = time.monotonic()
    out_path, err_path = folder / "pandoc.out", folder / "pandoc.err"
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        try:
            process = subprocess.Popen(
                engine._limited(argv), cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                start_new_session=True,
            )
        except OSError as exc:
            return PandocRun(127, False, time.monotonic() - started, str(exc))
        timed_out = False
        try:
            returncode = process.wait(timeout=max(0.1, timeout_s))
        except subprocess.TimeoutExpired:
            timed_out = True
            returncode = -1
            _kill_process(process)
    stderr = ""
    try:
        with open(err_path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 64 * 1024))
            stderr = handle.read().decode("utf-8", "replace")
    except OSError:
        pass
    return PandocRun(returncode, timed_out, time.monotonic() - started, stderr)


def _default_reference(info: PandocInfo, folder: Path, language: str) -> bytes:
    # the result takes over the file times of this one: a fixed time (the first a zip can hold), not the clock
    env = engine._base_env() | {"SOURCE_DATE_EPOCH": "315532800"}
    result = subprocess.run(
        [info.path, "--print-default-data-file", "reference.docx"], cwd=folder, env=env,
        stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False,
    )
    if result.returncode != 0 or not result.stdout:
        raise ValueError("pandoc did not print its default reference.docx")
    return build_reference_docx(result.stdout, language)


def _result(prepared: Prepared, info: PandocInfo, csl: CslResolved, custom_reference: bool) -> WordResult:
    return WordResult(
        ok=False, stage="word", paper=prepared.paper_id, pandoc_version=info.version_text, csl=csl.id,
        reference_doc="custom" if custom_reference else "default", sources_sha256=prepared.sources_sha256,
        cited=list(prepared.cite.bib_keys), warnings=[i for i in prepared.issues if i.severity == "warning"],
    )


def export(
    prepared: Prepared,
    *,
    csl: CslResolved | str | None = None,
    reference_doc: bytes | None = None,
    timeout_s: float = 120,
    pandoc: PandocInfo | None = None,
) -> tuple[WordResult, bytes | None]:
    """Run the complete conversion in a private temporary folder; always remove that folder."""
    info = pandoc or find_pandoc()
    style = csl if isinstance(csl, CslResolved) else resolve_csl(csl, prepared.toml.paper_language)
    result = _result(prepared, info, style, reference_doc is not None)
    started = time.monotonic()
    folder = Path(tempfile.mkdtemp(prefix="orange-word-"))
    os.chmod(folder, 0o700)
    try:
        source = flatten(prepared, marked=True)
        converter = prepare_figures(source, prepared, folder)
        result.figure_converter = converter
        result.equations = source.counts["equations"]
        result.figures = source.counts["figures"]
        result.tables = source.counts["tables"]
        result.warnings += source.issues
        (folder / "main.tex").write_text(source.tex, encoding="utf-8")
        (folder / "word.lua").write_bytes(_FILTER.read_bytes())
        (folder / "data").mkdir()
        cited = bool(prepared.cite.bib_keys)
        if cited:
            items = csl_items(prepared.library, prepared.cite.bib_keys)
            (folder / "references.json").write_text(json.dumps(items, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        if style.data is not None:
            (folder / "style.csl").write_bytes(style.data)
        elif style.path is not None:
            shutil.copyfile(style.path, folder / "style.csl")
        try:
            reference = reference_doc if reference_doc is not None else _default_reference(info, folder, prepared.toml.paper_language)
            (folder / "reference.docx").write_bytes(reference)
        except (OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
            result.errors.append(BuildIssue(severity="error", stage="word", code="output_invalid", detail=str(exc)[:200]))
            return result, None
        outcome = run_pandoc(
            info, folder, timeout_s=timeout_s, source_date_epoch=prepared.source_date_epoch, cited=cited,
            csl=style.id != "chicago-author-date", bundled_csl=style.id in _BUNDLED_CSL,
            language=prepared.toml.paper_language,
        )
        result.duration_ms = int((time.monotonic() - started) * 1000)
        log_text = ""
        try:
            log_text = (folder / "pandoc-log.json").read_text(encoding="utf-8").replace(str(folder), "")
        except OSError:
            pass
        log_issues, layout = read_log(log_text, source)
        result.layout_ignored = source.counts["layout_ignored"] + layout
        result.warnings += log_issues
        if outcome.timed_out:
            result.timed_out = True
            result.errors.append(BuildIssue(severity="error", stage="word", code="timeout", detail=str(int(timeout_s))))
            return result, None
        if outcome.returncode != 0:
            message = _unmarked(outcome.stderr.replace(str(folder), ""))[-500:]
            place = re.search(r"\(line (\d+), column \d+\)", message)
            file, line = (None, None)
            if place is not None and 1 <= int(place[1]) <= len(source.line_map):
                file, line = source.line_map[int(place[1]) - 1]
            result.errors.append(BuildIssue(severity="error", stage="word", code="pandoc_failed", file=file, line=line, message=message, detail=str(outcome.returncode)))
            return result, None
        try:
            data = (folder / "out.docx").read_bytes()
            reason = check_reference_docx(data)
            if reason is not None:
                raise ValueError(reason)
            data = finish(data, source)
            paragraphs = docx_text(data)
        except (OSError, ValueError, zipfile.BadZipFile, ElementTree.ParseError) as exc:
            result.errors.append(BuildIssue(severity="error", stage="word", code="output_invalid", detail=str(exc)[:200]))
            return result, None
        pictures = docx_pictures(data)
        for figure in source.figures:
            # a figure that could not be converted has its own warning and no picture to look for
            name = next((n for n in (f"{figure.file}.png", f"{figure.file}.jpg") if "{" + n + "}" in source.tex), None)
            if name is not None and name not in pictures:
                result.warnings.append(_figure_issue(figure, "figure_missing", None))
        missing = missing_passages(source, paragraphs, _named_in_log(log_text))
        for flat_line, passage in missing[:50]:
            file, line = source.line_map[flat_line] if flat_line < len(source.line_map) else (None, None)
            result.warnings.append(BuildIssue(severity="warning", stage="word", code="text_missing", file=file, line=line, detail=passage[:120]))
        if len(missing) > 50:
            result.warnings.append(BuildIssue(severity="warning", stage="word", code="text_missing_more", detail=str(len(missing) - 50)))
        result.ok = True
        result.stage = "done"
        result.file = f"{prepared.rel_dir}/export/{prepared.paper_id}.docx"
        result.sha256 = hashlib.sha256(data).hexdigest()
        result.bytes = len(data)
        return result, data
    finally:
        result.warnings.sort(key=lambda issue: issue.stage != "word")  # lists of warnings are cut: what Word lost comes first
        shutil.rmtree(folder, ignore_errors=True)
