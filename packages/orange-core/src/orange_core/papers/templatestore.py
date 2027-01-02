"""Official templates in the user's own folder ``~/.orange/templates/``: add, try, replace, remove
(``docs/dev/WRITING.md`` §5a).

:func:`add` takes what the publisher offers (:mod:`~orange_core.papers.templatefiles`), turns the sample paper into
the marker text (:mod:`~orange_core.papers.templatemap`), and builds a fixed trial paper with it, through the same
:func:`~orange_core.papers.build.prepare` and :func:`~orange_core.papers.build.compile_build` as every paper: the same
recorder, no shell escape, a clean environment. A template whose trial does not hold is kept, for repair by hand, and
no paper can use it (:attr:`~orange_core.papers.templates.Template.state`).

Everything happens in ``.incoming/<random>/`` (mode 0700); the lock of the folder is held only while a finished
template takes its place. A replaced template waits as ``.incoming/<id>.<random>.old`` until the new one is there: when
Orange stops in between, :func:`recover` puts it back. The files belong to their publisher: they stay in this folder,
outside every project, and no export takes them.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from functools import partial
from itertools import takewhile
from pathlib import Path, PurePosixPath
from posixpath import relpath
from typing import TYPE_CHECKING, Any

import filelock
import tomli_w

from orange_core.i18n import get_locale, t
from orange_core.literature.library import LibraryEntry
from orange_core.papers import files as paper_files
from orange_core.papers import templatemap
from orange_core.papers.build import (
    MAIN_FILE,
    BuildIssue,
    BuildResult,
    compile_build,
    materialize,
    prepare,
)
from orange_core.papers.engine import TexEngine, discover_engine
from orange_core.papers.errors import (
    TemplateBusy,
    TemplateChooseSample,
    TemplateClassMissing,
    TemplateExists,
    TemplateNoSample,
    TemplateSampleUnusable,
)
from orange_core.papers.figures import FigureInputs
from orange_core.papers.model import PaperAuthor, PaperToml
from orange_core.papers.review import QuoteIndex
from orange_core.papers.sanitize import check_relative_path, sanitize_template_files
from orange_core.papers.templatefiles import PICTURES, STYLES, Source, mentioned
from orange_core.papers.templates import (
    INCOMING,
    REPORT_FILE,
    SAMPLE_PDF,
    TEMPLATE_FILE,
    TEX_EXTENSIONS,
    BibConfig,
    Template,
    TemplateSpec,
    get_template,
    list_templates,
    not_yours,
)
from orange_core.papers.texscan import strip_comments
from orange_core.papers.values import ValuesResult
from orange_core.papers.visible import extract_visible_text
from orange_core.paths import ensure_private_dir, home_paths

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = ["add", "describe", "recover", "remove", "samples", "template_id", "try_again"]

log = logging.getLogger(__name__)

TRIAL_TIMEOUT_S = 180.0
_LOCK = ".lock"
_LOCK_TIMEOUT_S = 20.0
_STALE_S = 24 * 3600
_LISTED = 20
#: pdfLaTeX's CJK package prints a bold Chinese character three times, one a little beside the other.
_THRICE = re.compile(r"([\u3400-\u9fff])\1\1")
#: Never taken from an archive: the names of Orange's own files in ``build/``, and settings that can name a program.
_RESERVED = re.compile(r"(?i)(?:main|library)\.[^/]*|orange-.*|sections/.*|(?:.*/)?(?:dvipdfmx?\.cfg|texmf\.cnf|latexmkrc)")
_YEAR = re.compile(r"(?i)([a-z]{2,})[-_ ]?((?:19|20)\d\d)(?!\d)")
_LICENCE = re.compile(r"(?i)\blicen[sc]ed?\b|\blppl\b|copyright (?:\(c\)|©|\d)")
_GENERAL_CLASSES = frozenset({"article", "report", "book", "ctexart", "ctexrep"})
#: Classes that need a file or a program Orange does not run: no change of ``main.tex`` helps.
UNSUPPORTED = ("revtex", "achemso", "quantumarticle")


def templates_folder(*, create: bool = False) -> Path:
    return home_paths(create=create).root / "templates"


# ---------------------------------------------------------------------------------------------------------- the folder


@contextmanager
def _locked(root: Path) -> Iterator[None]:
    ensure_private_dir(root)
    path = root / _LOCK
    if path.is_symlink():  # taking the lock would open (and truncate) the link's target
        raise TemplateBusy("the lock file is a link", details={"file": str(path)})
    lock = filelock.FileLock(str(path), timeout=_LOCK_TIMEOUT_S)
    try:
        lock.acquire()
    except filelock.Timeout as exc:
        raise TemplateBusy("another Orange process is changing the templates", details={"file": str(path)}) from exc
    try:
        yield
    finally:
        lock.release()


def _delete(path: Path) -> None:
    if path.is_symlink():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path, ignore_errors=True)


def recover(root: Path) -> None:
    """After a stop in the middle of a replacement: the old template comes back when the new one never came. Nothing
    is done while another process changes the folder."""
    incoming = root / INCOMING
    try:
        left = [p for p in incoming.iterdir() if p.suffix in (".old", ".gone") or time.time() - p.lstat().st_mtime > _STALE_S]
    except OSError:
        return
    if not left:
        return
    lock = filelock.FileLock(str(root / _LOCK), timeout=0)
    try:
        lock.acquire()
    except (filelock.Timeout, OSError):
        return
    try:
        for path in left:
            target = root / path.name.partition(".")[0]
            if path.suffix == ".old" and path.exists() and not os.path.lexists(target):
                os.rename(path, target)
            else:
                _delete(path)
        _tidy(root)
    except OSError as exc:
        log.warning("cannot tidy %s: %s", incoming, exc)
    finally:
        lock.release()


@contextmanager
def _staging(root: Path) -> Iterator[Path]:
    ensure_private_dir(root / INCOMING)
    folder = ensure_private_dir(root / INCOMING / secrets.token_hex(8))
    try:
        yield folder
    finally:
        _delete(folder)
        _tidy(root)


def _tidy(root: Path) -> None:
    with suppress(OSError):  # not empty: another import, or a template on its way
        (root / INCOMING).rmdir()


def _place(root: Path, staged: Path, tid: str, *, replace: bool, used_by: Callable[[str], list[str]]) -> None:
    target = root / tid
    with _locked(root):
        if not os.path.lexists(target):
            os.rename(staged, target)
            return
        if not replace:
            raise _exists(get_template(None, tid), used_by)
        old = root / INCOMING / f"{tid}.{secrets.token_hex(4)}.old"
        os.rename(target, old)
        try:
            os.rename(staged, target)
        except OSError:
            os.rename(old, target)
            raise
    _delete(old)
    _tidy(root)


def remove(tid: str, ws: Workspace | None = None) -> None:
    """Delete a template of the user's own folder (``ws``: whose own templates the refusal names as such)."""
    root = templates_folder()
    recover(root)
    folder = root / tid
    if template_id(tid) != tid or not os.path.lexists(folder):
        raise not_yours(ws, tid)
    with _locked(root):
        gone = ensure_private_dir(root / INCOMING) / f"{tid}.{secrets.token_hex(4)}.gone"
        try:
            os.rename(folder, gone)
        except FileNotFoundError as exc:  # deleted by another command meanwhile
            raise not_yours(ws, tid) from exc
    _delete(gone)
    _tidy(root)


def _exists(there: Template, used_by: Callable[[str], list[str]]) -> TemplateExists:
    """``name``: of the template that is there; the user may never have seen its id."""
    return TemplateExists(
        f"there is a template {there.id} already",
        details={
            "template": there.id, "name": there.spec.display_name(get_locale()), "layer": there.layer,
            "papers": ", ".join(used_by(there.id)) or "none",
        },
    )  # fmt: skip


# ------------------------------------------------------------------------------------------------- reading the sample


def _chinese(source: Source, paths: list[str]) -> bool:
    return any(re.search(rb"ctex|xeCJK|\{CJK", source.read(p)) for p in paths)


def _decoded(data: bytes, chinese: bool) -> tuple[str, bool]:
    """The text, and whether it was not UTF-8. GB 18030 only for a kit with Chinese support: the Latin-1 bytes of
    “Jörg Müller” are valid GB 18030 too, and mean something else there."""
    try:
        return data.decode("utf-8-sig"), False
    except UnicodeDecodeError:
        pass
    if chinese:
        try:
            return data.decode("gb18030"), True
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1"), True


def samples(source: Source) -> list[dict[str, Any]]:
    """The sample papers among the files (``details.candidates`` of :class:`TemplateChooseSample`), first those that
    Orange can build, that look like the paper itself, that lie highest. ``proposed``: the only one of that kind; between
    equals (the reference styles of Elsevier, the conferences and journals of IEEE) the user has to choose."""
    found = []
    for path in source.files:
        if not path.lower().endswith(".tex"):
            continue
        text, _ = _decoded(source.read(path), False)
        sample = templatemap.read_sample(text)
        if sample is None:
            continue
        other = re.search(r"(?i)suppl|rebuttal|response|letter|guide|instruction|howto|manual|doc", PurePosixPath(path).stem)
        found.append(
            (
                (sample.reason is not None, other is not None, not re.search(r"abstract\s*[{}]", text), path.count("/"), path),
                {
                    "file": path, "class": sample.document_class, "options": sample.options, "bibliography": sample.bibliography,
                    "anonymous": sample.anonymous, "usable": sample.reason is None, "reason": sample.reason or "",
                },
            )
        )  # fmt: skip
    found.sort(key=lambda x: x[0])
    ranks = [rank[:-1] for rank, _ in found]
    return [item | {"proposed": n == 0 and ranks[0] not in ranks[1:]} for n, (_, item) in enumerate(found)]


def _choose(source: Source, wanted: str | None) -> str:
    found = samples(source)
    if not found:
        raise TemplateNoSample(f"{source.name} has no sample paper", details={"file": source.name})
    usable = [s for s in found if s["usable"]]
    if wanted is not None:
        # a name as the user types it: the path in the archive, or its end when only one has it
        matching = [s for s in found if s["file"] == wanted] or [s for s in found if ("/" + s["file"]).endswith("/" + wanted)]
        if len(matching) == 1 and matching[0]["usable"]:
            return str(matching[0]["file"])
        usable = usable if not matching else [s for s in matching if s["usable"]]
    if not usable:
        first = next((s for s in found if s["reason"]), found[0])
        raise TemplateSampleUnusable(
            f"Orange cannot build {first['file']}: {first['reason']}",
            details={"file": first["file"], "reason": first["reason"], "candidates": found},
        )
    if wanted is None and len(usable) == 1:
        return str(usable[0]["file"])
    raise TemplateChooseSample("the template has several sample papers", details={"candidates": found})


class _Kit:
    """The files of the template, chosen from what the publisher offers for one of its samples."""

    def __init__(self, source: Source, sample: str) -> None:
        self.source, self.sample = source, sample
        self.folder = str(PurePosixPath(sample).parent)
        self.inputs: dict[str, str] = {}
        """What an ``\\input`` of the sample may name → path in the source."""
        for path in source.files:
            if path.lower().endswith((".tex", *STYLES)):
                self.inputs.setdefault(self.relative(path), path)
        self.files: dict[str, str] = {}
        """Name in the template → path in the source."""
        self.unused = dict(source.unused)
        self.differing: list[str] = []
        styles = [p for p in source.files if p.lower().endswith(STYLES)]
        self.chinese = _chinese(source, [sample, *(p for p in styles if p.lower().endswith((".cls", ".sty")))])
        self.texts: dict[str, str] = {}
        self.converted: list[str] = []
        text = self.text(sample)
        named = {
            target.strip().removeprefix("./")
            for m in re.finditer(r"\\(?:usepackage|RequirePackage|documentclass|bibliographystyle)\s*(?:\[[^\[\]]*\]\s*)?\{([^{}]*)\}", templatemap.view(text))
            for target in m[1].split(",")
            if "/" in target
        }  # fmt: skip
        for path in sorted(styles, key=self._distance):
            rel = self.relative(path)
            by_path = rel in named or rel.rpartition(".")[0] in named
            self.take(rel if by_path else PurePosixPath(path).name, path)

    def _distance(self, path: str) -> tuple[int, str]:
        return relpath(path, self.folder).count("/"), path

    def relative(self, path: str) -> str:
        """As the sample names it: from its own folder."""
        return relpath(path, self.folder)

    def text(self, path: str) -> str:
        if path not in self.texts:
            self.texts[path], converted = _decoded(self.source.read(path), self.chinese)
            if converted:
                self.converted.append(path)
        return self.texts[path]

    def take(self, name: str, path: str) -> None:
        if name.startswith("../"):
            name = PurePosixPath(path).name
        if _RESERVED.fullmatch(name):
            self.unused[path] = "reserved"
        elif check_relative_path(name) is not None:
            self.unused[path] = "name"
        else:
            other = next((p for n, p in self.files.items() if n.casefold() == name.casefold()), None)
            if other is None:
                self.files[name] = path
            elif other != path and self.source.read(other) != self.source.read(path):
                self.differing += [other, path]

    def read(self, name: str) -> str | None:
        """A file that the sample inputs."""
        path = self._input(name)
        return self.text(path) if path is not None else None

    def _input(self, name: str) -> str | None:
        name = name.strip().removeprefix("./")
        return self.inputs.get(name) or self.inputs.get(name + ".tex")

    def leave_out_refused(self, texts: Iterable[str]) -> None:
        """A style file with a command that no template may have keeps the whole template from being used. It is left
        out when neither the sample nor the style files it loads (``texts``) name it, nor a part of a paper (a .tex file
        that is none itself): Elsevier's ``pdfwidgets.sty`` belongs to the manual."""
        parts = [self.text(path) for path in self.inputs.values() if path.lower().endswith(".tex")]
        parts = [text for text in parts if "\\documentclass" not in text]
        named = "\n".join(strip_comments(text) for text in (*texts, *parts))
        for name, path in list(self.files.items()):
            if name.lower().endswith(TEX_EXTENSIONS) and not mentioned(name, named) and sanitize_template_files({name: self.text(path).encode("utf-8")}):
                del self.files[name]
                self.unused[path] = "refused"

    def complete(self, main: str) -> None:
        """Add what the finished ``main.tex`` and the style files still name: TeX files, then pictures."""
        todo = [main, *(self.text(p) for n, p in self.files.items() if not n.lower().endswith(".bst"))]
        texts = list(todo)
        while todo:
            for m in re.finditer(r"\\(?:input|include|InputIfFileExists)\b\s*(?:\{([^{}]+)\}|([\w./-]+))", templatemap.view(todo.pop())):
                path = self._input(m[1] or m[2])
                if path is not None and path not in self.files.values():
                    before = len(self.files)
                    self.take(self.relative(path), path)
                    if len(self.files) > before:
                        todo.append(self.text(path))
                        texts.append(self.text(path))
        everything = "\n".join(strip_comments(text) for text in texts)
        for path in self.source.files:
            if path.lower().endswith(PICTURES) and mentioned(path, everything):
                self.take(self.relative(path), path)
        self.eps = [p for p, why in self.unused.items() if why == "eps" and mentioned(p, everything)]

    def stems(self, suffixes: tuple[str, ...]) -> dict[str, str]:
        return {PurePosixPath(n).stem: self.text(p) for n, p in self.files.items() if n.lower().endswith(suffixes)}

    def write(self, folder: Path) -> None:
        for name, path in self.files.items():
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            data = self.source.read(path) if name.lower().endswith(PICTURES) else self.text(path).encode("utf-8")
            target.write_bytes(data)


def template_id(name: str) -> str:
    """``ICLR 2027`` → ``iclr-2027``. Each word in other letters becomes eight characters of its hash, so that two
    journals with Chinese names never share an id, and the one with the later year still comes last (``力学学报 2026`` →
    ``6f1c27a0-2026``). Of a very long name the middle is hashed: its end may be the year. ``""``: no letter and no digit."""
    bare = "".join(c for c in unicodedata.normalize("NFKD", name.casefold()) if unicodedata.category(c) != "Mn")
    words = re.sub(r"[^\x00-\x7f\W]+", lambda m: f"-{_hash8(m[0])}-", bare)
    tid = re.sub(r"[^a-z0-9]+", "-", words).strip("-")
    return tid if len(tid) <= 64 else f"{tid[:31].strip('-')}-{_hash8(tid[31:-23])}-{tid[-23:].strip('-')}"


def _hash8(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def _suggested_name(source: Source, used: list[str]) -> str:
    """With the year or version the publisher gives its files, so that next year's become a second template."""
    for stem in [*used, source.name]:
        if found := _YEAR.search(stem):
            word = found[1]
            return f"{word.upper() if len(word) <= 5 else word if word != word.lower() else word.capitalize()} {found[2]}"
    return re.sub(r"(?i)\.zip$", "", source.name).strip() or "template"


def _licence(text: str) -> str:
    """What the head of the class file says of its licence, to the end of that paragraph."""
    lines = [line.strip("% \t*-") for line in text.splitlines()[:80] if line.lstrip().startswith("%")]
    first = next((n for n, line in enumerate(lines) if _LICENCE.search(line)), len(lines))
    words = " ".join(" ".join(takewhile(bool, lines[first:])).split())
    return words if len(words) <= 300 else words[:300].rpartition(" ")[0] + " …"


# --------------------------------------------------------------------------------------------------------------- add


def add(
    source: Source,
    *,
    name: str | None = None,
    venue: str | None = None,
    sample: str | None = None,
    replace: bool = False,
    used_by: Callable[[str], list[str]] = lambda tid: [],
) -> Template:
    """Add a template and try it (synchronous; some seconds of TeX). ``venue``: whose official template it is; one that
    takes the place of another keeps the venues of that one. ``used_by``: the papers of a template, for the
    refusal of a taken id. Nothing is kept of a template that cannot be used at all: no sample, its class missing, a
    command the template check does not allow."""
    chosen = _choose(source, sample)
    engine = discover_engine("auto", program="pdflatex", bib_backend=None)
    kit = _Kit(source, chosen)
    text = kit.text(chosen)
    head = templatemap.read_sample(text)
    assert head is not None  # _choose
    styles = kit.stems((".cls", ".sty"))
    used = templatemap.in_use(text, styles)
    kit.leave_out_refused([text, *used.values()])
    title = " ".join((name or _suggested_name(source, [head.document_class, *used])).split())[:80]
    tid = template_id(title) or "template-" + _hash8(title)
    there = next((t for t in list_templates(None) if t.id == tid), None)
    if there is not None and (there.layer != "user" or not replace):
        raise _exists(there, used_by)
    document_class = head.document_class.rpartition("/")[2]
    from_tex_live = document_class not in styles
    if from_tex_live and not engine.has_tex_file(document_class + ".cls"):
        raise _class_missing(kit, document_class)
    mapped = templatemap.convert(text, kit.read, styles, sorted(kit.stems((".bst",))), partial(_installed, engine))
    kit.complete(mapped.main)
    notes = mapped.notes
    for code, items in (
        ("class_from_tex_live", [document_class] if from_tex_live and document_class not in _GENERAL_CLASSES else []),
        ("files_converted", kit.converted), ("files_differ", kit.differing), ("eps_not_usable", kit.eps),
    ):  # fmt: skip
        if items:
            notes.append({"code": code, "items": items[:_LISTED]})
    licence = _licence(styles.get(document_class) or next(iter(used.values()), ""))
    report: dict[str, Any] = {
        "imported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "source": {"name": source.name, "sha256": source.sha256},
        "sample": chosen,
        "licence": licence,
        "notes": notes,
        "unused": _grouped(kit.unused),
        "supported": not document_class.startswith(UNSUPPORTED),
        "sample_text": mapped.sample_text,
    }
    root = templates_folder(create=True)
    recover(root)
    with _staging(root) as folder:
        staged = folder / tid
        staged.mkdir(mode=0o700)
        kit.write(staged)
        paper_files.write_text(staged, staged / "main.tex", mapped.main)
        spec = TemplateSpec(
            id=tid,
            version="sha256",
            license=licence or "as its publisher says",
            name={"en": title, "zh": title},
            engine=mapped.engine,  # type: ignore[arg-type]
            languages=mapped.languages,
            files=sorted(kit.files),
            environments=mapped.environments,
            venues=list(dict.fromkeys([*(there.spec.venues if there is not None else []), *([venue] if venue else [])])),
            front=mapped.front,
            bibliography=BibConfig(backend="bibtex", package="class", style=mapped.style, cite_command="\\orangecite"),
        )
        spec = spec.model_copy(update={"version": "sha256-" + Template(spec, staged, "user").sha256[:12]})
        paper_files.write_text(staged, staged / TEMPLATE_FILE, tomli_w.dumps(spec.model_dump(mode="json", exclude_none=True)))
        template = Template(spec, staged, "user").check_files()
        _try(template, report, folder / "paper", staged)
        _place(root, staged, tid, replace=replace, used_by=used_by)
    return get_template(None, tid)


def _installed(engine: TexEngine, name: str) -> str | None:
    """The text of a file of TeX Live (empty when the build runs elsewhere)."""
    if not engine.has_tex_file(name):
        return None
    path = engine.find_tex_file(name)
    try:
        return _decoded(path.read_bytes(), False)[0] if path is not None else ""
    except OSError:
        return ""


def _class_missing(kit: _Kit, name: str) -> TemplateClassMissing:
    stems = {PurePosixPath(p).stem.casefold(): why for p, why in kit.unused.items()}
    why = stems.get(name.casefold(), "")
    reason = "name" if why == "name" else "installer" if "installer" in kit.unused.values() else "missing"
    return TemplateClassMissing(f"no class {name}", details={"class": name, "reason": reason})


def _grouped(unused: dict[str, str]) -> list[dict[str, Any]]:
    groups: dict[str, list[str]] = {}
    for path, why in unused.items():
        groups.setdefault(why, []).append(path)
    return [{"why": why, "count": len(paths), "files": sorted(paths)[:_LISTED]} for why, paths in sorted(groups.items())]


def try_again(template: Template) -> Template:
    """Build the sample paper once more: after a repair by hand, or after an update of TeX. The result is dropped when
    the template is no longer the one that was tried: deleted (:class:`TemplateNotFound`), replaced or edited meanwhile."""
    if template.layer != "user" or template.report is None:
        raise not_yours(None, template.id)
    template.check_files()
    root = templates_folder()
    report = dict(template.report)
    with _staging(root) as folder:
        _try(template, report, folder / "paper", folder)
        with _locked(root):
            now = get_template(None, template.id)
            if (now.layer, now.sha256, now.report) != (template.layer, template.sha256, template.report):
                return now
            paper_files.write_bytes(template.root, template.root / REPORT_FILE, paper_files.read_bytes(folder, folder / REPORT_FILE))
            pdf = folder / SAMPLE_PDF
            if pdf.is_file():
                paper_files.write_bytes(template.root, template.root / SAMPLE_PDF, pdf.read_bytes())
            else:
                paper_files.remove_file(template.root, template.root / SAMPLE_PDF)
    return get_template(None, template.id)


def describe(template: Template) -> dict[str, Any] | None:
    """The report of an import as the clients show it; ``None`` for a template made by hand. ``notes``: what to look
    at, worded as ``papers.template.note.<code>``; ``main``: the file to correct when the sample does not build."""
    report = template.report
    if report is None:
        return None
    trial = report.get("trial")
    trial = trial if isinstance(trial, dict) else {}
    notes = template.notes
    if "authors" in (trial.get("missing") or []) and template.spec.front is not None and template.spec.front.authors != "none":
        notes.insert(0, {"code": "names_hidden", "items": []})
    return {
        **{key: report.get(key) for key in ("imported_at", "source", "sample", "licence", "unused")},
        "supported": report.get("supported") is not False,
        "main": str(template.root / template.spec.main),
        "pdf": (template.root / SAMPLE_PDF).is_file(),
        "notes": notes,
        "trial": trial,
    }


# --------------------------------------------------------------------------------------------------------- the trial

_TRIAL = {
    "en": {
        "title": "A Trial Paper That Shows Where This Template Puts Title, Authors, Figures and References",
        "abstract": "This trial abstract says nothing about any work. Orange builds it to see how the template prints a paper.",
        "keywords": ["trial keyword", "second keyword"],
        "one": "Trial Opening", "two": "Trial Method", "proofs": "Trial Appendix",
        "text": "This sentence only fills the page, so that the columns and the margins of the template can be seen. ",
        "see": "See Figure~\\ref{fig:trial}, Table~\\ref{tab:trial} and Equation~\\ref{eq:trial}.",
        "figure": "A trial figure.", "table": "A trial table.",
    },
    "zh-CN": {
        "title": "试编译论文：用来查看这份模板如何排印标题、作者、摘要、图表和参考文献",
        "abstract": "这是试编译用的摘要，不涉及任何研究工作，只用来查看模板的排版效果。",
        "keywords": ["试编译关键词", "第二个关键词"],
        "one": "试编译论文的引言", "two": "试编译论文的方法", "proofs": "试编译论文的附录",
        "text": "这句话只用来填满版面，以便看清这份模板的栏宽和页边距。",
        "see": "见图~\\ref{fig:trial}、表~\\ref{tab:trial} 和式~\\ref{eq:trial}。",
        "figure": "试编译插图。", "table": "试编译表格。",
    },
}  # fmt: skip
_TRIAL_AUTHORS = [
    PaperAuthor(name="Ada Sample", affiliation="Trial University", email="ada@trial.example", corresponding=True),
    PaperAuthor(name="Li Sample", affiliation="Trial Institute", email="li@trial.example"),
]
_REFERENCE = "Refnamer"


def _trial_figure() -> bytes:
    """A PDF with two lines, 360 by 200 points."""
    drawing = b"2 w 20 20 m 20 180 l S 20 20 m 340 20 l S 0.2 0.4 0.7 RG 20 30 m 120 90 l 220 110 l 330 170 l S\n"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 360 200] /Resources << >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n%sendstream" % (len(drawing), drawing),
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 5\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % at for at in offsets)
    return out + b"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % start


def _trial_paper(folder: Path, template: Template) -> PaperToml:
    words: dict[str, Any] = _TRIAL[template.spec.languages[0] if template.spec.languages[0] in _TRIAL else "en"]
    text = words["text"]
    sections = {
        "abstract": words["abstract"],
        "one": f"\\section{{{words['one']}}}\n{text * 6}[@refnamer2020; @refnamer2021]\n\n"
        "\\begin{figure}[t]\n\\centering\n\\includegraphics[width=\\linewidth]{figures/trial.pdf}\n"
        f"\\caption{{{words['figure']}}}\\label{{fig:trial}}\n\\end{{figure}}\n"
        f"\\begin{{table}}[t]\n\\centering\n\\caption{{{words['table']}}}\\label{{tab:trial}}\n"
        "\\begin{tabular}{ll}\n\\toprule\na & b\\\\\n\\midrule\nc & d\\\\\n\\bottomrule\n\\end{tabular}\n\\end{table}\n"
        f"{text * 12}",
        "two": f"\\section{{{words['two']}}}\n{text * 15}\n\\begin{{equation}}\na = b + c\\label{{eq:trial}}\n\\end{{equation}}\n"
        f"{words['see']}\n\n{text * 20}",
        "proofs": f"\\section{{{words['proofs']}}}\n{text * 6}",
    }
    (folder / "sections").mkdir(parents=True)
    (folder / "figures").mkdir()
    for name, body in sections.items():
        (folder / "sections" / f"{name}.tex").write_text(body + "\n", encoding="utf-8")
    figure = _trial_figure()
    (folder / "figures" / "trial.pdf").write_bytes(figure)
    provenance = {"generator": "author", "sha256": hashlib.sha256(figure).hexdigest()}
    (folder / "figures" / "trial.pdf.provenance.json").write_text(json.dumps(provenance), encoding="utf-8")
    return PaperToml(
        id="W0001",
        title=words["title"],
        paper_language="zh-CN" if words is _TRIAL["zh-CN"] else "en",
        template=template.id,
        authors=_TRIAL_AUTHORS,
        keywords=words["keywords"],
        sections=["abstract", "one", "two"],
        appendix=["proofs"],
    )


def _trial_library() -> list[LibraryEntry]:
    return [
        LibraryEntry(
            citekey=f"refnamer{year}",
            title=f"Trial reference {n}, not a real work",
            year=year,
            verified=True,
            csl={
                "id": f"refnamer{year}", "type": "article-journal", "title": f"Trial reference {n}, not a real work",
                "author": [{"family": _REFERENCE, "given": given}], "container-title": "No Journal", "volume": "1",
                "page": "1-2", "issued": {"date-parts": [[year]]},
            },
        )
        for n, year, given in (("one", 2020, "Anna"), ("two", 2021, "Bob"))
    ]  # fmt: skip


def _try(template: Template, report: dict[str, Any], paper: Path, into: Path) -> None:
    """Build the trial paper in ``paper`` and write report and PDF to ``into``."""
    toml = _trial_paper(paper, template)
    words: dict[str, Any] = _TRIAL[toml.paper_language]

    def prepared(engine: TexEngine | None) -> Any:
        return prepare(
            paper_id=toml.id, paper_dir=paper, rel_dir="paper", toml=toml, template=template, values=ValuesResult(),
            library=_trial_library(), ai_entries=[], ai_policy=None, ideation_models=[], figures_dir=None,
            figure_inputs=FigureInputs(), engine=engine, source_date_epoch=int(time.time()),
        )  # fmt: skip

    engine = discover_engine("auto", program=template.spec.engine, bib_backend=None)
    ready = prepared(engine)
    result: BuildResult | None = None
    if ready.ok:
        result = compile_build(ready, engine, materialize(ready), timeout_s=TRIAL_TIMEOUT_S)
    issues = result.errors if result is not None else [i for i in ready.issues if i.severity == "error"]
    built = ready.generated.get(MAIN_FILE, "")
    found: dict[str, bool] = {}
    left: list[str] = []
    lines: list[str] = []
    values: list[str] = []
    main = template.main_text()
    pages = result.format.pages if result is not None and result.format is not None else None
    pdf = paper / "build" / "main.pdf"
    if result is not None and result.ok:
        page = [_THRICE.sub(r"\1", line) for _, line in extract_visible_text(pdf).lines()]
        shown, everywhere = QuoteIndex(page), QuoteIndex([*page, *_properties(pdf)])
        found = {
            "title": shown.find(words["title"][:24]) is not None,
            "authors": all(shown.find(a.name) is not None for a in _TRIAL_AUTHORS),
            "abstract": shown.find(words["abstract"][:16]) is not None,
            "keywords": shown.find(words["keywords"][0]) is not None,
            "section": shown.find(words["two"]) is not None,
            "reference": shown.find(_REFERENCE) is not None,
            "email": shown.find("ada@trial.example") is not None,
            "appendix": shown.find(words["proofs"]) is not None,
        }
        own = " ".join([
            *map(str, words.values()), *(f"{a.name} {a.affiliation} {a.email}" for a in _TRIAL_AUTHORS),
            t("papers.tex.corresponding", toml.paper_language),
        ]).casefold()  # fmt: skip

        pieces = report.get("sample_text")
        left = [p for p in pieces if isinstance(p, str) and p.casefold() not in own and shown.find(p) is not None] if isinstance(pieces, list) else []
        tex = {name: text for name, text in template.tex_files().items() if name.lower().endswith(".tex")}
        lines = templatemap.sample_lines({"main.tex": main, **tex}, lambda p: p.casefold() not in own and everywhere.find(p) is not None)
        values = templatemap.class_values(main, _classes(template, main, engine), lambda p: shown.find(p) is not None)
    ok = (
        result is not None
        and result.ok
        and result.undefined_citations == 0
        and pages is not None
        and pages.text_end is not None
        and all(found[part] for part in ("title", "abstract", "section", "reference"))
        and not left
    )
    report["trial"] = {
        "ok": ok,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "template_sha256": template.sha256,
        "engine": f"{engine.kind} {engine.version or ''}".strip(),
        "pages": result.pages if result is not None else None,
        "columns": pages.columns if pages is not None else None,
        "found": [part for part, there in found.items() if there],
        "missing": [part for part, there in found.items() if not there],
        "sample_text": left[:5],
        "undefined_citations": result.undefined_citations if result is not None else 0,
        "no_end": bool(found) and (pages is None or pages.text_end is None),
        "errors": [_error(issue, built, template) for issue in issues[:5]],
    }
    # what main.tex says now: the user may have edited it since the import
    fresh = {
        "class_values": values, "sample_lines": lines, "switches": templatemap.switches(main, _styles(template)),
        "title_suppressed": [i.code for i in result.format.issues if i.code == "title_suppressed"] if result and result.format else [],
    }  # fmt: skip
    notes = [n for n in report.get("notes") or [] if n.get("code") not in fresh]
    report["notes"] = [{"code": code, "items": items} for code, items in fresh.items() if items] + notes
    paper_files.write_text(into, into / REPORT_FILE, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if result is not None and result.ok:
        paper_files.write_bytes(into, into / SAMPLE_PDF, pdf.read_bytes())


def _styles(template: Template) -> dict[str, str]:
    return {PurePosixPath(n).stem: text for n, text in template.tex_files().items() if n.lower().endswith((".cls", ".sty"))}


def _classes(template: Template, main: str, engine: TexEngine) -> list[str]:
    """The text of the class and style files in use: those of the template, and a class of TeX Live."""
    used = templatemap.in_use(main, _styles(template))
    sample = templatemap.read_sample(main)
    of_tex_live = sample.document_class + ".cls" if sample is not None and sample.document_class not in used else None
    return [*used.values(), *([_installed(engine, of_tex_live) or ""] if of_tex_live else [])]


def _properties(pdf: Path) -> list[str]:
    """Title, authors and the like in the properties of the PDF, which ``\\hypersetup`` of a sample can set."""
    import pypdf

    try:
        return [str(value) for value in (pypdf.PdfReader(pdf).metadata or {}).values()]
    except Exception as exc:  # pypdf raises many kinds; the text of the pages is what counts
        log.info("the properties of the sample PDF were not read: %s", type(exc).__name__)
        return []


def _error(issue: BuildIssue, built: str, template: Template) -> dict[str, Any]:
    """An error of the trial, with the line of the template's own ``main.tex`` (TeX names that of the finished one)."""
    file = (issue.file or "").removeprefix("paper/").removeprefix("build/")
    line = issue.line
    written = ""
    if file == "main.tex" and line is not None:
        written = built.splitlines()[line - 1].strip() if 0 < line <= len(built.splitlines()) else ""
        same = [n for n, text in enumerate(template.main_text().splitlines(), 1) if text.strip() == written] if written else []
        line = same[0] if len(same) == 1 else None
    details = {k: v[:300] for k in ("key", "token", "detail", "message") if (v := getattr(issue, k))}
    return {"stage": issue.stage, "code": issue.code, "file": file or None, "line": line, "text": written[:120], **details}
