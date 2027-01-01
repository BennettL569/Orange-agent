"""Versioned prompt templates (plan §5.13, §5.20).

Files: ``<root>/<role>/<name>.md`` with YAML front matter::

    ---
    id: explore.gap_explorer          # unique id (stable across versions)
    version: 3                        # integer; bump on every meaningful change
    role: explore                     # must equal the directory name
    description: Finds literature gaps for a direction.
    rubric_version: 2                 # optional: scoring rubric the prompt implements
    variables: [direction, known_points]
    ---
    You are ... {{ direction }} ...

Templates use ``{{ var }}`` placeholders only (no logic). The declared ``variables`` must match the
placeholders exactly; :meth:`PromptRegistry.render` requires exactly those variables. Prompts are
written in English; the output language is injected separately with :func:`language_instruction`.

Every render yields a reference ``"<id>@<version>#<sha256(body)[:8]>"`` recorded with each LLM
call (``AgentCall.prompt_ref``), so a result can always be traced to the exact template text.

Layers (highest first): ``extra_roots`` passed to the constructor (e.g. the workspace's
``.orange/prompts``) → ``~/.orange/prompts`` → built-in ``content/prompts``. A prompt id defined in
a higher layer replaces the lower one entirely — but only if it keeps the same ``role`` and exactly
the same ``variables`` (code always renders an id with the variables of the built-in prompt, so an
override that adds or drops one would make every render fail). Broken built-in prompts raise; broken
or incompatible overrides are logged and skipped (recorded in :attr:`PromptRegistry.refused`; ``orange doctor``
names them).
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from orange_core.errors import NotFoundError, OrangeError

__all__ = [
    "MissingPromptVariable",
    "PromptError",
    "PromptInvalid",
    "PromptNotFound",
    "PromptRegistry",
    "PromptTemplate",
    "RenderedPrompt",
    "UnexpectedPromptVariable",
    "fence",
    "language_instruction",
    "parse_prompt_file",
    "retrieval_language_instruction",
]

log = logging.getLogger(__name__)

_FRONT_MATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n(?P<meta>.*?)\r?\n---[ \t]*(?:\r?\n|\Z)(?P<body>.*)\Z", re.DOTALL
)
_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-/]*$")


#: Anything a model could read as the start or end of a data block: ``<name>``, ``</name>``, also with
#: spaces (``</ materials >``, ``< /materials>``), hyphens (``</current-text>``) and full-width brackets,
#: and a closing tag whatever follows its name (``</materials x>``, ``<//materials>``, ``</materials``).
_TAG_RE = re.compile(r"[<＜]\s*(?:(/)\s*)?([A-Za-z_][\w-]*)\s*[>＞]|[<＜](?=\s*/[\s/]*[A-Za-z_])")


def fence(text: str | None, *, limit: int | None = None, empty: str = "none") -> str:
    """Untrusted text for a prompt's data block: tag-like ``<name>`` / ``</name>`` sequences (see
    ``_TAG_RE``) are defused (``‹name›``) so the text can never close or open a block, and it is cut at
    ``limit``."""
    value = (text or "").strip()
    if not value:
        return empty
    value = _TAG_RE.sub(lambda m: f"‹{m[1] or ''}{m[2]}›" if m[2] else "‹", value)
    if limit is not None and len(value) > limit:
        value = value[:limit] + " …"
    return value


class PromptError(OrangeError):
    code = "prompts.invalid"
    http_status = 500


class PromptInvalid(PromptError):
    code = "prompts.invalid"


class PromptNotFound(NotFoundError):
    code = "prompts.not_found"


class MissingPromptVariable(PromptError):
    code = "prompts.missing_variable"


class UnexpectedPromptVariable(PromptError):
    code = "prompts.unexpected_variable"


class PromptMeta(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    version: int = Field(ge=1)
    role: str
    description: str = ""
    rubric_version: int | None = None
    variables: list[str] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not _ID_RE.match(v):
            raise ValueError(f"invalid prompt id {v!r}")
        return v

    @field_validator("version", mode="before")
    @classmethod
    def _strict_int(cls, v: Any) -> Any:
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError("version must be an integer")
        return v


class PromptTemplate(BaseModel):
    """A parsed prompt file."""

    model_config = ConfigDict(frozen=True)

    id: str
    version: int
    role: str
    description: str = ""
    rubric_version: int | None = None
    variables: tuple[str, ...] = ()
    body: str
    source: str
    layer: str

    @property
    def body_hash(self) -> str:
        return hashlib.sha256(self.body.encode("utf-8")).hexdigest()[:8]

    @property
    def ref(self) -> str:
        """``"<id>@<version>#<sha256(body)[:8]>"``."""
        return f"{self.id}@{self.version}#{self.body_hash}"


class RenderedPrompt(BaseModel):
    text: str
    ref: str
    id: str
    version: int
    rubric_version: int | None = None


def parse_prompt_file(path: Path, *, layer: str = "builtin", role_dir: str | None = None) -> PromptTemplate:
    """Parse and validate one prompt file; raises :class:`PromptInvalid`."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PromptInvalid(f"{path}: cannot read ({exc})", details={"path": str(path)}) from exc
    m = _FRONT_MATTER_RE.match(text)
    if m is None:
        raise PromptInvalid(f"{path}: missing YAML front matter (--- ... ---)", details={"path": str(path)})
    try:
        raw = yaml.safe_load(m.group("meta")) or {}
    except yaml.YAMLError as exc:
        raise PromptInvalid(
            f"{path}: invalid YAML front matter ({exc})", details={"path": str(path)}
        ) from exc
    if not isinstance(raw, dict):
        raise PromptInvalid(f"{path}: front matter must be a mapping", details={"path": str(path)})
    try:
        meta = PromptMeta.model_validate(raw)
    except ValidationError as exc:
        msgs = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors(include_url=False))
        raise PromptInvalid(f"{path}: {msgs}", details={"path": str(path)}) from exc
    if role_dir is not None and meta.role != role_dir:
        raise PromptInvalid(
            f"{path}: role {meta.role!r} does not match its directory {role_dir!r}",
            details={"path": str(path)},
        )
    body = m.group("body").strip("\n").rstrip() + "\n"
    used = set(_VAR_RE.findall(body))
    declared = set(meta.variables)
    if len(declared) != len(meta.variables):
        raise PromptInvalid(f"{path}: duplicate entries in variables", details={"path": str(path)})
    if used != declared:
        raise PromptInvalid(
            f"{path}: declared variables {sorted(declared)} do not match placeholders {sorted(used)}",
            details={"path": str(path), "declared": sorted(declared), "used": sorted(used)},
        )
    return PromptTemplate(
        id=meta.id,
        version=meta.version,
        role=meta.role,
        description=meta.description,
        rubric_version=meta.rubric_version,
        variables=tuple(meta.variables),
        body=body,
        source=str(path),
        layer=layer,
    )


class PromptRegistry:
    """Layered prompt lookup. ``extra_roots`` are highest priority, in the order given.

    ``user_root``: ``None`` → ``~/.orange/prompts`` (if it exists); ``False`` → no user layer.
    ``builtin_root``: ``None`` → ``content/prompts``.
    """

    def __init__(
        self,
        extra_roots: Sequence[Path] = (),
        *,
        user_root: Path | Literal[False] | None = None,
        builtin_root: Path | None = None,
    ) -> None:
        self._extra_roots = [Path(p) for p in extra_roots]
        self._user_root = user_root
        self._builtin_root = builtin_root
        self._templates: dict[str, PromptTemplate] | None = None
        self.refused: list[PromptInvalid] = []
        """The overrides the last load skipped; ``details``: ``path`` and, when only the variables differ,
        ``variables`` and ``expected_variables``."""

    @classmethod
    def for_workspace(cls, workspace_prompts_dir: Path, **kwargs: Any) -> PromptRegistry:
        """Registry with the workspace layer (``<ws>/.orange/prompts``) on top."""
        return cls([workspace_prompts_dir], **kwargs)

    def _layers(self) -> list[tuple[str, Path]]:
        """Layers from lowest to highest priority."""
        layers: list[tuple[str, Path]] = []
        if self._builtin_root is not None:
            layers.append(("builtin", self._builtin_root))
        else:
            from orange_core.resources import prompts_root

            layers.append(("builtin", prompts_root()))
        if self._user_root is None:
            from orange_core.paths import home_paths

            layers.append(("user", home_paths(create=False).prompts))
        elif self._user_root is not False:
            layers.append(("user", Path(self._user_root)))
        # extra roots: the first one given has the highest priority, so it is applied last
        for index in reversed(range(len(self._extra_roots))):
            layers.append((f"extra{index}", self._extra_roots[index]))
        return layers

    def _load(self) -> dict[str, PromptTemplate]:
        if self._templates is not None:
            return self._templates
        templates: dict[str, PromptTemplate] = {}
        self.refused = []
        for layer, root in self._layers():
            if not root.is_dir():
                continue
            seen_here: dict[str, str] = {}
            for path in sorted(root.glob("*/*.md")):
                try:
                    tpl = parse_prompt_file(path, layer=layer, role_dir=path.parent.name)
                    if tpl.id in seen_here:
                        raise PromptInvalid(
                            f"{path}: duplicate prompt id {tpl.id!r} (also in {seen_here[tpl.id]})",
                            details={"path": str(path)},
                        )
                    lower = templates.get(tpl.id)
                    if lower is not None and (
                        set(tpl.variables) != set(lower.variables) or tpl.role != lower.role
                    ):
                        raise PromptInvalid(
                            f"{path}: override of {tpl.id!r} must keep role {lower.role!r} and variables "
                            f"{sorted(lower.variables)} (has role {tpl.role!r}, variables {sorted(tpl.variables)}); "
                            f"using the {lower.layer} prompt instead",
                            details={
                                "path": str(path),
                                "expected_variables": sorted(lower.variables),
                                "variables": sorted(tpl.variables),
                            },
                        )
                except PromptInvalid as exc:
                    if layer == "builtin":
                        raise
                    log.warning("ignoring invalid prompt override: %s", exc.message)
                    self.refused.append(exc)
                    continue
                seen_here[tpl.id] = str(path)
                templates[tpl.id] = tpl
        self._templates = templates
        return templates

    @property
    def problems(self) -> list[str]:
        return [exc.message for exc in self.refused]

    def reload(self) -> None:
        self._templates = None

    def ids(self) -> list[str]:
        return sorted(self._load())

    def templates(self) -> list[PromptTemplate]:
        return [self._load()[i] for i in self.ids()]

    def get(self, prompt_id: str) -> PromptTemplate:
        try:
            return self._load()[prompt_id]
        except KeyError:
            raise PromptNotFound(f"unknown prompt {prompt_id!r}", details={"prompt_id": prompt_id}) from None

    def render(self, prompt_id: str, /, **variables: Any) -> RenderedPrompt:
        """Substitute ``{{ var }}`` placeholders; exactly the declared variables must be given."""
        tpl = self.get(prompt_id)
        declared = set(tpl.variables)
        missing = sorted(declared - variables.keys())
        if missing:
            raise MissingPromptVariable(
                f"prompt {tpl.id!r} needs {missing}", details={"prompt_id": tpl.id, "missing": missing}
            )
        extra = sorted(variables.keys() - declared)
        if extra:
            raise UnexpectedPromptVariable(
                f"prompt {tpl.id!r} does not use {extra}", details={"prompt_id": tpl.id, "unexpected": extra}
            )
        text = _VAR_RE.sub(lambda m: str(variables[m.group(1)]), tpl.body)
        return RenderedPrompt(
            text=text, ref=tpl.ref, id=tpl.id, version=tpl.version, rubric_version=tpl.rubric_version
        )


_LANGUAGE_NAMES = {
    "en": "English",
    "zh-CN": "Simplified Chinese (简体中文)",
    "zh-TW": "Traditional Chinese (繁體中文)",
    "ja": "Japanese",
    "ko": "Korean",
    "de": "German",
    "fr": "French",
    "es": "Spanish",
    "pt": "Portuguese",
    "ru": "Russian",
}


#: Models that write CJK text often leave a straight quote inside a JSON string unescaped; it then ends the
#: string, and some services repair such an answer by dropping the rest of the sentence.
_CJK_QUOTES = (
    ' Inside text values quote with “ ” (or 「 」), never with the straight double quote character ("), which '
    "would end the JSON string."
)


def language_instruction(lang: str) -> str:
    """English instruction telling the model which language to write natural-language output in.

    JSON keys, enum values, identifiers, code and citation keys always stay as specified (English).
    """
    from orange_core.i18n import normalize_locale

    tag = normalize_locale(lang)
    name = _LANGUAGE_NAMES.get(tag) or _LANGUAGE_NAMES.get(tag.split("-")[0]) or tag
    if tag == "en":
        return (
            "Write all natural-language output (explanations, summaries, questions, rationales) in English. "
            "Keep JSON keys, enum values, identifiers, code, file paths and citation keys exactly as specified."
        )
    return (
        f"Write all natural-language output (explanations, summaries, questions, rationales) in {name}. "
        "Keep JSON keys, enum values, identifiers, code, file paths, citation keys and paper titles exactly "
        "as specified or as in the source (do not translate them). Technical terms without an established "
        f"translation may stay in English. Language tag: {tag}."
        + (_CJK_QUOTES if tag.split("-")[0] in ("zh", "ja", "ko") else "")
    )


def retrieval_language_instruction(lang: str, fields: Sequence[str]) -> str:
    """The exception to the output language for query fields (plan §5.13 retrieval language): the
    card is written in the agent language, but its literature queries go to databases searched in
    ``lang``. Appended by :meth:`ExploreServices.make_call` only when the retrieval language differs
    from the call's output language — an English workspace's instructions stay byte-identical."""
    from orange_core.i18n import normalize_locale

    tag = normalize_locale(lang)
    names = ", ".join(f"`{f}`" for f in fields)
    if tag == "en":
        return (
            f"Exception to the output language: write {names} in English, the language of the international "
            "literature databases (OpenAlex, Crossref, arXiv). Use the field's established English terms; "
            "do not translate your own wording word by word."
        )
    name = _LANGUAGE_NAMES.get(tag) or _LANGUAGE_NAMES.get(tag.split("-")[0]) or tag
    return (
        f"Exception to the output language: write {names} in {name}, the language of the literature "
        "sources searched here. Use the field's established terms in that language; do not translate "
        "your own wording word by word."
    )
