"""Paper templates (plan D10 LaTeX first, §5.13 ``paper_language``; ``docs/dev/WRITING.md`` §5).

A template is a folder with ``template.toml`` and a ``main.tex`` containing Orange's markers::

    id = "article-en"                     # [a-z0-9][a-z0-9-]*
    version = "1"
    license = "Apache-2.0"
    name = { en = "Generic article (English)", zh = "通用论文（英文）" }
    engine = "pdflatex"                   # pdflatex | xelatex | lualatex
    languages = ["en"]                    # paper languages it supports
    main = "main.tex"
    files = []                            # extra files copied into the build (.sty, .cls, .bst, logos …)
    environments = []                     # body environments the template defines (e.g. "acks",
                                          # "lstlisting"), allowed in section text besides the usual ones
    venues = []                           # it is the official template of these venues ("venue/iclr"): only
                                          # then are the pages of a paper compared with a venue's limit

    [front]                               # how the class writes the title block; without it as \\author{…},
                                          # the abstract environment and a line of keywords
    authors = "ieee"                      # article | names | rows | ieee | elsarticle | cas | acm | llncs | aaai | icml | none
    abstract = ["\\\\begin{abstract}", "\\\\end{abstract}"]
    keywords = ["\\\\begin{IEEEkeywords}", "comma", "\\\\end{IEEEkeywords}"]   # comma | semicolon | sep | and; without
                                          # the marker @@ORANGE_KEYWORDS@@ they end the abstract
    short_title = "\\\\titlerunning{"      # written by @@ORANGE_RUNNING@@
    short_authors = "\\\\authorrunning{"    # author_option = true (names): they stand in \\\\author[…]{…}

    [bibliography]                        # preferred bibliography setup
    backend = "bibtex"                    # bibtex | biber
    package = "natbib"                    # natbib | gbt7714 | biblatex | class (the class or the preamble
                                          # handles citations; Orange loads only what its own text needs)
    style = "plainnat"                    # "-": a style file of the template sets it
    options = "round"
    cite_command = "\\\\citep"              # what [@key] becomes
    requires = []                         # TeX files that must exist (kpsewhich), else the next fallback

    [[fallbacks]]                         # tried in order when a ``requires`` file is missing
    ...

Markers in ``main.tex`` (each on its own): ``@@ORANGE_HEADER@@``, ``@@ORANGE_PREAMBLE@@`` (values,
disclosure, ``\\todo``, bibliography package — before ``hyperref``), ``@@ORANGE_TITLE@@``,
``@@ORANGE_AUTHORS@@``, ``@@ORANGE_ABSTRACT@@``, ``@@ORANGE_KEYWORDS@@`` (optional), ``@@ORANGE_BODY@@``,
``@@ORANGE_BACKMATTER@@`` (acknowledgements, AI-use statement, references, appendix); optional too:
``@@ORANGE_RUNNING@@`` (short title and authors for the page head) and ``@@ORANGE_TITLE_OPTION@@`` (the short title
as the option of ``\\title``). In a template with ``[front]`` ``@@ORANGE_AUTHORS@@`` writes whole commands, except in
the style ``article``, where it stands inside ``\\author{…}``.

An official template that Orange imported (:mod:`~orange_core.papers.templatestore`) also has ``import.json``, the
report of the import and of the last trial build, and ``orange-sample.pdf``. It can be used once its sample builds
(:attr:`Template.state`); a template without a report was made by hand and counts as ready.

Layers: the project's ``.orange/templates/<id>/`` wins over the user's ``~/.orange/templates/<id>/``,
which wins over the built-in ``content/templates/<id>/`` (written for Orange, Apache-2.0; no
third-party conference style files are bundled — a venue's official class goes into a user or
project template). A venue profile's ``template`` field may name a template id, which is then its official
template as well (:func:`venue_templates`); a URL there (where to get the official style files) is only shown.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from orange_core.papers import files as paper_files
from orange_core.papers.errors import (
    TemplateInvalid,
    TemplateLanguageMismatch,
    TemplateNotFound,
    TemplateNotReady,
)
from orange_core.papers.sanitize import (
    SourceFinding,
    check_environment_name,
    check_relative_path,
    sanitize_template_files,
)
from orange_core.papers.tomledit import set_value

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = [
    "DEFAULT_TEMPLATES",
    "MARKERS",
    "OPEN_PLACES",
    "BibConfig",
    "Front",
    "Template",
    "TemplateSpec",
    "choose_bibliography",
    "default_template_id",
    "get_template",
    "list_templates",
    "not_yours",
    "set_venues",
    "template_roots",
    "venue_templates",
]

TEMPLATE_FILE = "template.toml"
INCOMING = ".incoming"
REPORT_FILE = "import.json"
#: Of the trial. A file of the publisher never has this name (``templatestore._RESERVED``).
SAMPLE_PDF = "orange-sample.pdf"
#: Notes of an import that stay true for every paper with the template: places that Orange does not fill, and words of
#: the sample or the class that it prints.
OPEN_PLACES = frozenset(
    {"class_values", "sample_lines", "authors_not_mapped", "second_abstract_empty", "english_title_abstract", "after_first_heading", "ccs_concepts"}
)
DEFAULT_TEMPLATES = {"en": "article-en", "zh-CN": "article-zh-cn"}
MARKERS = (
    "@@ORANGE_HEADER@@",
    "@@ORANGE_PREAMBLE@@",
    "@@ORANGE_TITLE@@",
    "@@ORANGE_AUTHORS@@",
    "@@ORANGE_ABSTRACT@@",
    "@@ORANGE_BODY@@",
    "@@ORANGE_BACKMATTER@@",
)
OPTIONAL_MARKERS = ("@@ORANGE_KEYWORDS@@", "@@ORANGE_RUNNING@@", "@@ORANGE_TITLE_OPTION@@")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_VENUE_RE = re.compile(r"^(?:tier|venue)/[a-z0-9-]{1,80}$")
_FILE_EXTENSIONS = (
    ".tex",
    ".sty",
    ".cls",
    ".bst",
    ".bbx",
    ".cbx",
    ".def",
    ".cfg",
    ".clo",
    ".fd",
    ".ldf",
    ".lbx",
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
)
TEX_EXTENSIONS = (".tex", ".sty", ".cls", ".def", ".cfg", ".clo", ".bbx", ".cbx", ".fd", ".ldf", ".lbx")
_OPENING_RE = re.compile(r"\\begin\{[A-Za-z]+\*?\}|(?:\\renewcommand\{\\[A-Za-z@]+\}|\\[A-Za-z@]+)\{")


class BibConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["bibtex", "biber"]
    package: Literal["natbib", "gbt7714", "biblatex", "class"]
    style: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    options: str = Field(default="", pattern=r"^[A-Za-z0-9_=,&.-]{0,200}$")
    cite_command: str = Field(pattern=r"^\\[A-Za-z]{1,30}$")
    requires: list[str] = Field(default_factory=list)
    note: str | None = None

    @field_validator("requires")
    @classmethod
    def _files(cls, value: list[str]) -> list[str]:
        for name in value:
            if not re.match(r"^[A-Za-z0-9_.-]{1,64}$", name):
                raise ValueError(f"not a TeX file name: {name!r}")
        return value

    @property
    def label(self) -> str:
        return f"{self.package}/{self.style} ({self.backend})"


def _closes(opening: str, closing: str) -> bool:
    if not _OPENING_RE.fullmatch(opening):
        return False
    return closing == ("}" if opening.endswith("{") else opening.replace("\\begin", "\\end", 1))


class Front(BaseModel):
    """How a class writes the title block: pieces of LaTeX of a fixed form, nothing else gets into ``main.tex``."""

    model_config = ConfigDict(extra="forbid")

    authors: Literal["article", "rows", "names", "ieee", "elsarticle", "cas", "acm", "llncs", "aaai", "icml", "none"] = "article"
    """``none``: Orange cannot write the author block of this class."""
    abstract: list[str] = Field(default=["\\begin{abstract}", "\\end{abstract}"], min_length=2, max_length=2)
    keywords: list[str] | None = Field(default=None, min_length=3, max_length=3)
    """Opening, separator, closing."""
    short_title: str | None = None
    short_authors: str | None = None
    author_option: bool = False
    """Of ``names``: the page head prints the option of ``\\author[…]{…}``, and without one the whole author block (MNRAS)."""

    @field_validator("abstract", "keywords")
    @classmethod
    def _pair(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and not _closes(value[0], value[-1]):
            raise ValueError(f"not \\begin{{…}} and \\end{{…}}, or a command and }}: {value!r}")
        if value is not None and len(value) == 3 and value[1] not in ("comma", "semicolon", "sep", "and"):
            raise ValueError(f"the separator is comma, semicolon, sep or and: {value[1]!r}")
        return value

    @field_validator("short_title", "short_authors")
    @classmethod
    def _command(cls, value: str | None) -> str | None:
        if value is not None and not (value.endswith("{") and _OPENING_RE.fullmatch(value)):
            raise ValueError(f"not a command: {value!r}")
        return value


class TemplateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    version: str = "1"
    license: str | None = None
    name: dict[str, str] = Field(default_factory=dict)
    engine: Literal["pdflatex", "xelatex", "lualatex"]
    languages: list[str] = Field(min_length=1)
    main: str = "main.tex"
    files: list[str] = Field(default_factory=list)
    environments: list[str] = Field(default_factory=list, max_length=200)
    """Environments the template (its class or packages) defines for the body, allowed in section
    text in addition to :data:`~orange_core.papers.sanitize.BODY_ENVIRONMENTS`."""
    venues: list[str] = Field(default_factory=list, max_length=50)
    """The venues (profile ids) whose official template it is."""
    front: Front | None = None
    bibliography: BibConfig
    fallbacks: list[BibConfig] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not _ID_RE.match(value):
            raise ValueError(f"template ids use a-z, 0-9 and '-': {value!r}")
        return value

    @field_validator("languages")
    @classmethod
    def _languages(cls, value: list[str]) -> list[str]:
        from orange_core.papers.model import normalize_paper_language

        return [normalize_paper_language(v) for v in value]

    @field_validator("main")
    @classmethod
    def _main(cls, value: str) -> str:
        if check_relative_path(value) or not value.endswith(".tex"):
            raise ValueError(f"main must be a relative .tex path: {value!r}")
        return value

    @field_validator("files")
    @classmethod
    def _extra(cls, value: list[str]) -> list[str]:
        for rel in value:
            if check_relative_path(rel) or not rel.lower().endswith(_FILE_EXTENSIONS):
                raise ValueError(
                    f"template file must be a relative path with a TeX or image extension: {rel!r}"
                )
        return value

    @field_validator("environments")
    @classmethod
    def _environments(cls, value: list[str]) -> list[str]:
        for name in value:
            reason = check_environment_name(name)
            if reason is not None:
                raise ValueError(f"not an environment section text may use ({reason}): {name!r}")
        return value

    @field_validator("venues")
    @classmethod
    def _venues(cls, value: list[str]) -> list[str]:
        for venue in value:
            if not _VENUE_RE.match(venue):
                raise ValueError(f"venues are profile ids, for example venue/iclr: {venue!r}")
        return list(dict.fromkeys(value))

    def display_name(self, locale: str) -> str:
        if locale.startswith("zh") and self.name.get("zh"):
            return self.name["zh"]
        return self.name.get("en") or self.id


def _text(data: bytes) -> str:
    """UTF-8 text with universal newlines (as :meth:`Path.read_text`)."""
    return io.TextIOWrapper(io.BytesIO(data), encoding="utf-8").read()


@dataclass(frozen=True)
class Template:
    spec: TemplateSpec
    root: Path
    layer: Literal["project", "user", "builtin"]

    @property
    def id(self) -> str:
        return self.spec.id

    @cached_property
    def data(self) -> dict[str, bytes]:
        """The bytes of its main file and of ``files``, read once: what was hashed and checked is what is built,
        even when somebody replaces the template meanwhile. A file that cannot be read is left out."""
        out: dict[str, bytes] = {}
        for rel in (self.spec.main, *self.spec.files):
            path = (self.root / rel).resolve()
            try:
                if self.root.resolve() in path.parents and path.is_file():
                    out[rel] = path.read_bytes()
            except OSError:
                continue
        return out

    @cached_property
    def sha256(self) -> str:
        """SHA-256 over these files (name, length, bytes; sorted by name)."""
        digest = hashlib.sha256()
        for rel, data in sorted(self.data.items()):
            digest.update(f"{rel}\0{len(data)}\0".encode() + data)
        return digest.hexdigest()

    def main_text(self) -> str:
        try:
            text = _text(self.data[self.spec.main])
        except (KeyError, UnicodeDecodeError) as exc:
            raise TemplateInvalid(
                f"cannot read {self.spec.main} of template {self.id}",
                details={"template": self.id, "reason": "main", "file": self.spec.main},
            ) from exc
        missing = [m for m in MARKERS if m not in text]
        if missing:
            raise TemplateInvalid(
                f"template {self.id} lacks markers {', '.join(missing)}",
                details={"template": self.id, "reason": "markers", "missing": ", ".join(missing)},
            )
        return text

    @cached_property
    def findings(self) -> list[SourceFinding]:
        """What keeps a build from using its files: one of ``files`` that is not there, and what the source check
        of a template does not allow."""
        found = [SourceFinding(file=rel, line=1, column=1, code="file_missing", detail=rel) for rel in self.spec.files if rel not in self.data]
        read = {rel: data for rel, data in self.data.items() if rel == self.spec.main or rel.lower().endswith(TEX_EXTENSIONS)}
        return found + sanitize_template_files(read)

    @cached_property
    def report(self) -> dict[str, Any] | None:
        """``import.json``: what Orange read from the official files and how the last trial went. ``None``: a template
        made by hand; empty: the file cannot be read."""
        path = self.root / REPORT_FILE
        if not os.path.lexists(path):
            return None
        try:
            found = json.loads(paper_files.read_text(self.root, path))
        except (OSError, ValueError, TemplateInvalid, paper_files.PaperFileLink):
            return {}
        return found if isinstance(found, dict) else {}

    @property
    def state(self) -> Literal["ready", "failed", "changed"]:
        """``ready``: the sample of these files built (or the template was made by hand); ``changed``: the files are not
        those of the last trial."""
        if self.report is None:
            return "ready"
        trial = self.report.get("trial")
        trial = trial if isinstance(trial, dict) else {}
        if trial.get("template_sha256") != self.sha256:
            return "changed"
        return "ready" if trial.get("ok") is True else "failed"

    def check_ready(self) -> Template:
        """The template when its sample builds, else :class:`TemplateNotReady`."""
        if self.state != "ready":
            raise TemplateNotReady(
                f"the sample of template {self.id} does not build yet", details={"template": self.id, "reason": self.state}
            )
        return self

    def check(self) -> Template:
        """The template when a build can use it, else :class:`TemplateInvalid` with the first reason, or
        :class:`TemplateNotReady`."""
        return self.check_files().check_ready()

    def check_files(self) -> Template:
        """The template when nothing is wrong with its files, whether its sample builds or not."""
        self.main_text()
        for f in self.findings[:1]:
            reason = f.code if f.code == "file_missing" else "file"
            raise TemplateInvalid(
                f"template {self.id}: {f.file}, line {f.line}: {f.code.replace('_', ' ')} {f.token or ''}".rstrip(),
                details={"template": self.id, "reason": reason, "file": f.file, "line": f.line, "token": f.token or "", "code": f.code},
            )
        return self

    def tex_files(self) -> dict[str, str]:
        """The text of its other TeX files, by name; one that cannot be read is left out (:attr:`findings` has it)."""
        out: dict[str, str] = {}
        for rel in self.spec.files:
            if rel.lower().endswith(TEX_EXTENSIONS) and rel in self.data:
                try:
                    out[rel] = _text(self.data[rel])
                except UnicodeDecodeError:
                    continue
        return out

    def as_json(self, locale: str = "en") -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.spec.display_name(locale),
            "version": self.spec.version,
            "layer": self.layer,
            "engine": self.spec.engine,
            "languages": list(self.spec.languages),
            "bibliography": self.spec.bibliography.label,
            "license": self.spec.license,
            "venues": list(self.spec.venues),
            "imported": self.report is not None,
            "state": self.state,
            "open_places": self.open_places,
            "short_title": bool(self.spec.front and self.spec.front.short_title) or "@@ORANGE_TITLE_OPTION@@" in self._marked,
        }

    @property
    def _marked(self) -> str:
        return self.data.get(self.spec.main, b"").decode("utf-8", "replace")

    @property
    def open_places(self) -> list[dict[str, Any]]:
        """The notes of the import that hold for every paper: ``[{code, items, main}]``."""
        return [n for n in self.notes if n.get("code") in OPEN_PLACES]

    @property
    def notes(self) -> list[dict[str, Any]]:
        """The notes of the import, each with ``main``, the file in which the user changes what they name."""
        notes, main = (self.report or {}).get("notes"), str(self.root / self.spec.main)
        return [{**n, "main": main} for n in notes if isinstance(n, dict)] if isinstance(notes, list) else []


def template_roots(ws: Workspace | None) -> list[tuple[Literal["project", "user", "builtin"], Path]]:
    """Template folders in precedence order (project, user, built-in)."""
    from orange_core.paths import home_paths
    from orange_core.resources import templates_root

    roots: list[tuple[Literal["project", "user", "builtin"], Path]] = []
    if ws is not None:
        roots.append(("project", ws.paths.dot_orange / "templates"))
    roots.append(("user", home_paths(create=False).root / "templates"))
    try:
        roots.append(("builtin", templates_root()))
    except Exception:  # a broken install has no built-in templates; others still work
        pass
    return roots


def _there(folder: Path) -> bool:
    """Whether ``folder`` holds a template; one that cannot be looked into counts, and :func:`_load` says why."""
    try:
        return (folder / TEMPLATE_FILE).is_file()
    except OSError:
        return os.path.isdir(folder)


def _load(folder: Path, layer: Literal["project", "user", "builtin"], text: str | None = None) -> Template:
    """The template in ``folder``, with ``text`` as its ``template.toml`` when given."""
    try:
        data = tomllib.loads((folder / TEMPLATE_FILE).read_text(encoding="utf-8") if text is None else text)
        spec = TemplateSpec.model_validate(data)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise TemplateInvalid(
            f"cannot read {folder / TEMPLATE_FILE}: {exc}",
            details={"template": folder.name, "reason": "toml"},
        ) from exc
    except ValidationError as exc:
        first = exc.errors()[0]
        raise TemplateInvalid(
            f"{folder / TEMPLATE_FILE}: {first['msg']}",
            details={"template": folder.name, "reason": "field", "field": ".".join(map(str, first["loc"])) or TEMPLATE_FILE},
        ) from exc
    if spec.id != folder.name:
        raise TemplateInvalid(
            f"template id {spec.id!r} differs from its folder {folder.name!r}",
            details={"template": folder.name, "reason": "id"},
        )
    return Template(spec=spec, root=folder, layer=layer)


def _recover() -> None:
    """Orange stopped while it replaced a template: put the old one back."""
    from orange_core.paths import home_paths

    root = home_paths(create=False).root / "templates"
    try:
        left = (root / INCOMING).is_dir()
    except OSError:  # the folder cannot be read: whoever needs a template says so
        return
    if left:
        from orange_core.papers.templatestore import recover

        recover(root)


def list_templates(ws: Workspace | None = None) -> list[Template]:
    """Every template, the first layer winning for an id; broken folders are skipped (and logged)."""
    _recover()
    out: dict[str, Template] = {}
    for layer, root in template_roots(ws):
        try:
            folders = sorted(p for p in root.iterdir() if _there(p)) if root.is_dir() else []
        except OSError as exc:
            logging.getLogger(__name__).warning("cannot read the templates in %s: %s", root, exc)
            continue
        for folder in folders:
            if folder.name in out:
                continue
            try:
                out[folder.name] = _load(folder, layer)
            except TemplateInvalid as exc:
                logging.getLogger(__name__).warning("skipping template %s: %s", folder, exc.message)
    return sorted(out.values(), key=lambda tpl: tpl.id)


def get_template(ws: Workspace | None, template_id: str, *, language: str | None = None) -> Template:
    """The template ``template_id`` (first layer that has it); checks the paper language."""
    if not _ID_RE.match(template_id or ""):
        raise TemplateNotFound(f"no template {template_id!r}", details={"template": template_id, "layer": "none"})
    _recover()
    for layer, root in template_roots(ws):
        folder = root / template_id
        if _there(folder):
            tpl = _load(folder, layer)
            if language is not None and language not in tpl.spec.languages:
                raise TemplateLanguageMismatch(
                    f"template {template_id} does not support {language}",
                    details={
                        "template": template_id,
                        "language": language,
                        "languages": ", ".join(tpl.spec.languages),
                    },
                )
            return tpl
    raise TemplateNotFound(f"no template {template_id!r}", details={"template": template_id, "layer": "none"})


def not_yours(ws: Workspace | None, template_id: str) -> TemplateNotFound:
    """The refusal to change a template that is not in the user's own folder (``details.layer``: where it is;
    ``user``: one made by hand, which has no sample to try; ``none``: nowhere)."""
    layer = next((t.layer for t in list_templates(ws) if t.id == template_id), "none")
    return TemplateNotFound(f"{template_id!r} is not one of your own templates", details={"template": template_id, "layer": layer})


def venue_templates(ws: Workspace | None, venue: str, language: str, named: str | None = None) -> list[Template]:
    """The official templates of ``venue`` for papers in ``language`` whose sample builds: the one its profile names
    (``named``), then those that name the venue, the later id first (``conf-2027`` before ``conf-2026``). The first is
    the automatic choice; only the pages of a paper built with one of them are compared with the venue's limit."""
    found = [
        t for t in list_templates(ws)
        if language in t.spec.languages and (t.id == named or venue in t.spec.venues) and t.state == "ready"
    ]  # fmt: skip
    return sorted(reversed(found), key=lambda t: t.id != named)


def default_template_id(
    language: str, venue_template: str | None = None, ws: Workspace | None = None, venue: str | None = None
) -> str:
    """The first official template of ``venue`` (``venue_template``: what its profile names) for ``language``,
    else the built-in article for the language."""
    found = venue_templates(ws, venue or "", language, venue_template)
    return found[0].id if found else DEFAULT_TEMPLATES.get(language, DEFAULT_TEMPLATES["en"])


def set_venues(ws: Workspace | None, template_id: str, venues: list[str]) -> Template:
    """Say of which venues a template of the user's own folder is the official one (``venues`` in its
    ``template.toml``; the other bytes stay). A project's or built-in template is not changed here. What the file
    may not say is refused before anything is written."""
    template = get_template(ws, template_id)
    if template.layer != "user":
        raise not_yours(ws, template_id)
    path = template.root / TEMPLATE_FILE
    text = paper_files.read_bytes(template.root, path).decode("utf-8")
    text = set_value(text, None, "venues", list(dict.fromkeys(venues)) or None, file=f"{template_id}/{TEMPLATE_FILE}")
    changed = _load(template.root, template.layer, text)
    paper_files.write_text(template.root, path, text)
    return changed


def choose_bibliography(
    spec: TemplateSpec,
    has_file: Callable[[str], bool],
    has_backend: Callable[[str], bool] = lambda backend: True,
) -> tuple[BibConfig, bool]:
    """The first bibliography setup whose program exists and whose ``requires`` files exist, and
    whether it is a fallback. When none qualifies the last setup is used anyway (the build log says
    what is missing)."""
    candidates = [spec.bibliography, *spec.fallbacks]
    for idx, cfg in enumerate(candidates):
        if has_backend(cfg.backend) and all(has_file(name) for name in cfg.requires):
            return cfg, idx > 0
    return candidates[-1], len(candidates) > 1
