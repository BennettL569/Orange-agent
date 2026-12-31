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

    [bibliography]                        # preferred bibliography setup
    backend = "bibtex"                    # bibtex | biber
    package = "natbib"                    # natbib | gbt7714 | biblatex
    style = "plainnat"
    options = "round"
    cite_command = "\\\\citep"              # what [@key] becomes
    requires = []                         # TeX files that must exist (kpsewhich), else the next fallback

    [[fallbacks]]                         # tried in order when a ``requires`` file is missing
    ...

Markers in ``main.tex`` (each on its own): ``@@ORANGE_HEADER@@``, ``@@ORANGE_PREAMBLE@@`` (values,
disclosure, ``\\todo``, bibliography package — before ``hyperref``), ``@@ORANGE_TITLE@@``,
``@@ORANGE_AUTHORS@@``, ``@@ORANGE_ABSTRACT@@``, ``@@ORANGE_KEYWORDS@@`` (optional), ``@@ORANGE_BODY@@``,
``@@ORANGE_BACKMATTER@@`` (acknowledgements, AI-use statement, references, appendix).

Layers: the project's ``.orange/templates/<id>/`` wins over the user's ``~/.orange/templates/<id>/``,
which wins over the built-in ``content/templates/<id>/`` (written for Orange, Apache-2.0; no
third-party conference style files are bundled — a venue's official class goes into a user or
project template). A venue profile's ``template`` field may name a template id; a URL there (where
to get the official style files) is only shown.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from orange_core.papers.errors import TemplateInvalid, TemplateLanguageMismatch, TemplateNotFound
from orange_core.papers.sanitize import check_environment_name, check_relative_path

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = [
    "DEFAULT_TEMPLATES",
    "MARKERS",
    "BibConfig",
    "Template",
    "TemplateSpec",
    "choose_bibliography",
    "default_template_id",
    "get_template",
    "list_templates",
    "template_roots",
]

TEMPLATE_FILE = "template.toml"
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
OPTIONAL_MARKERS = ("@@ORANGE_KEYWORDS@@",)
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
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
    ".pdf",
    ".png",
    ".jpg",
)
TEX_EXTENSIONS = (".tex", ".sty", ".cls", ".def", ".cfg", ".clo", ".bbx", ".cbx")


class BibConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["bibtex", "biber"]
    package: Literal["natbib", "gbt7714", "biblatex"]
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

    def display_name(self, locale: str) -> str:
        if locale.startswith("zh") and self.name.get("zh"):
            return self.name["zh"]
        return self.name.get("en") or self.id


@dataclass(frozen=True)
class Template:
    spec: TemplateSpec
    root: Path
    layer: Literal["project", "user", "builtin"]

    @property
    def id(self) -> str:
        return self.spec.id

    def main_text(self) -> str:
        path = (self.root / self.spec.main).resolve()
        if self.root.resolve() not in path.parents:
            raise TemplateInvalid(
                "the template's main file is outside it", details={"template": self.id, "reason": "main"}
            )
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise TemplateInvalid(
                f"cannot read {self.spec.main} of template {self.id}",
                details={"template": self.id, "reason": "main"},
            ) from exc
        missing = [m for m in MARKERS if m not in text]
        if missing:
            raise TemplateInvalid(
                f"template {self.id} lacks markers {', '.join(missing)}",
                details={"template": self.id, "reason": "markers", "missing": ", ".join(missing)},
            )
        return text

    def tex_files(self) -> dict[str, str]:
        """The text of its other TeX files, by name; one that cannot be read is left out (``sanitize_template_files`` reports it)."""
        out: dict[str, str] = {}
        for rel in self.spec.files:
            path = (self.root / rel).resolve()
            if rel.lower().endswith(TEX_EXTENSIONS) and self.root.resolve() in path.parents:
                try:
                    out[rel] = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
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
        }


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


def _load(folder: Path, layer: Literal["project", "user", "builtin"]) -> Template:
    try:
        data = tomllib.loads((folder / TEMPLATE_FILE).read_text(encoding="utf-8"))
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
            details={"template": folder.name, "reason": ".".join(str(p) for p in first["loc"]) or "toml"},
        ) from exc
    if spec.id != folder.name:
        raise TemplateInvalid(
            f"template id {spec.id!r} differs from its folder {folder.name!r}",
            details={"template": folder.name, "reason": "id"},
        )
    return Template(spec=spec, root=folder, layer=layer)


def list_templates(ws: Workspace | None = None) -> list[Template]:
    """Every template, the first layer winning for an id; broken folders are skipped (and logged)."""
    import logging

    out: dict[str, Template] = {}
    for layer, root in template_roots(ws):
        if not root.is_dir():
            continue
        for folder in sorted(p for p in root.iterdir() if p.is_dir() and (p / TEMPLATE_FILE).is_file()):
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
        raise TemplateNotFound(f"no template {template_id!r}", details={"template": template_id})
    for layer, root in template_roots(ws):
        folder = root / template_id
        if (folder / TEMPLATE_FILE).is_file():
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
    raise TemplateNotFound(f"no template {template_id!r}", details={"template": template_id})


def default_template_id(language: str, venue_template: str | None = None, ws: Workspace | None = None) -> str:
    """The venue profile's template when it names a template that supports ``language``, else the
    built-in article for the language."""
    if venue_template and _ID_RE.match(venue_template):
        try:
            get_template(ws, venue_template, language=language)
            return venue_template
        except (TemplateNotFound, TemplateLanguageMismatch, TemplateInvalid):
            pass
    return DEFAULT_TEMPLATES.get(language, DEFAULT_TEMPLATES["en"])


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
