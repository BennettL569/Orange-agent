"""Skills for the background roles (plan §5.8: skills tell agents how to do each step; ``orange.stage``).

The chat agent loads skills through the Harness ``Skills`` capability. The roles of the background
pipelines (explore, verification, venue fit, writing, reviewing) get theirs here, chosen by the stage
of the call (``AgentCall.attribution.stage``, :func:`skill_stage`) — :class:`orange_core.agent_context.AgentContextRuntime`
adds them to every call:

* **Which skills**: the effective skills (project > user > builtin, the same precedence as
  ``orange skill list``) that are compatible with this Orange, may be invoked by a model
  (``disable-model-invocation`` is respected) and whose ``metadata.orange.stage`` is the call's stage.
  A *language skill* (``metadata.orange.languages``, e.g. ``["zh"]``) is chosen by language instead:
  for every call whose output language it names (``zh`` matches ``zh-CN``), whatever the stage, and
  for no other call — the zh–en academic glossary keeps the terminology of Chinese text consistent.
* **How**: project and user skills — the ones a team or the user wrote for exactly this — and language
  skills in the writing stage are **inlined** in the instructions (at most :data:`MAX_INLINE_CHARS`
  together). The other chosen skills (the built-in ones) are **offered**: a short index (name and
  description) plus the ``load_skill`` tool that returns a skill's ``SKILL.md`` or one of its files
  (contained in the skill folder, at most :data:`MAX_LOAD_BYTES`).
* The skills used are recorded in ``AgentCall.metadata["skills"]`` (name, layer, content hash, how)
  for prompt provenance.

The catalog is cached by a stat-only fingerprint of the skill folders (re-read when a file changes).
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from orange_core.skills.loader import discover_skills, layer_dirs, parse_skill_md
from orange_core.skills.model import SKILL_FILE, SkillInfo, SkillLayer

if TYPE_CHECKING:
    from orange_core.runtime_api import ToolSpec
    from orange_core.workspace import Workspace

__all__ = [
    "MAX_INLINE_CHARS",
    "MAX_LOAD_BYTES",
    "STAGE_ALIASES",
    "SkillSelection",
    "SkillUse",
    "load_skill_tool",
    "select_skills",
    "skill_stage",
    "skills_fingerprint",
]

log = logging.getLogger(__name__)

#: Call stages (``CallAttribution.stage``) → skill stages (``metadata.orange.stage``). Prefix matches
#: end with ``*``.
STAGE_ALIASES: dict[str, str] = {
    "direction": "explore",
    "direction.*": "explore",
    "scan": "explore",
    "explore": "explore",
    "complete_card": "explore",
    "verify.complete_card": "explore",
    "verify": "verify",
    "screen": "verify",
    "score": "verify",
    "venue_assess": "venue",
    "venue*": "venue",
    "writing": "writing",
    "paper_outline:*": "writing",
    "review": "reviewing",
    "review_external": "reviewing",
    "experiment*": "experimenting",
}
#: Inlined skill text per call (beyond: offered).
MAX_INLINE_CHARS = 12000
#: Largest file ``load_skill`` returns.
MAX_LOAD_BYTES = 64 * 1024
#: Index entries are cut to this.
_DESCRIPTION_CHARS = 300
_CACHE_TTL_S = 5.0


def skill_stage(call_stage: str | None) -> str | None:
    """The skill stage of a call stage (``None``: no skills for it)."""
    if not call_stage:
        return None
    exact = STAGE_ALIASES.get(call_stage)
    if exact is not None:
        return exact
    for pattern, stage in STAGE_ALIASES.items():
        if pattern.endswith("*") and call_stage.startswith(pattern[:-1]):
            return stage
    return None


class SkillUse(BaseModel):
    name: str
    layer: SkillLayer
    path: Path
    description: str
    content_sha256: str
    mode: str
    """``inline`` or ``offered``."""
    body: str = ""


class SkillSelection(BaseModel):
    """The skills of one call."""

    stage: str | None = None
    inline: list[SkillUse] = Field(default_factory=list)
    offered: list[SkillUse] = Field(default_factory=list)

    def instructions(self) -> str:
        """The section appended to the call's instructions ('' when no skill applies)."""
        if not self.inline and not self.offered:
            return ""
        parts = [
            "## Skills for this step\n"
            "Skills are the project's and the user's written know-how for this kind of task. Follow them "
            "where they fit the task; your task, output format and the rules above take precedence."
        ]
        for use in self.inline:
            parts.append(
                f'<<<SKILL name="{use.name}" layer="{use.layer.value}"\n{use.body.strip()}\nSKILL>>>'
            )
        if self.offered:
            lines = "\n".join(f"- {use.name}: {use.description}" for use in self.offered)
            parts.append(
                "More skills are available; call the `load_skill` tool with a name to read one when it "
                f"would help:\n{lines}"
            )
        return "\n\n".join(parts)

    def provenance(self) -> list[dict[str, Any]]:
        return [
            {"name": u.name, "layer": u.layer.value, "content_sha256": u.content_sha256, "mode": u.mode}
            for u in [*self.inline, *self.offered]
        ]


class _Catalog:
    def __init__(self) -> None:
        self.skills: list[tuple[SkillInfo, str, bool, list[str]]] = []
        """(info, body, model_invocable, languages)."""


_cache_lock = threading.Lock()
_cache: dict[str, tuple[str, float, _Catalog]] = {}


def skills_fingerprint(workspace: Workspace | None) -> str:
    """Stat-only fingerprint of every skill folder (paths, sizes, modification times of their files):
    changes when a skill is added, removed or edited. Used to re-read the catalog and, by the server's
    knowledge-base watcher, to rewrite ``kb.lock.json`` (it pins the effective skills)."""
    digest = hashlib.sha256()
    for layer, folder in layer_dirs(workspace):
        digest.update(f"{layer.value}:{folder}\n".encode())
        if not folder.is_dir():
            continue
        try:
            for path in sorted(folder.rglob("*")):
                if not path.is_file() or any(part.startswith(".") for part in path.relative_to(folder).parts):
                    continue
                st = path.stat()
                digest.update(f"{path}\0{st.st_size}\0{st.st_mtime_ns}\n".encode("utf-8", "surrogatepass"))
        except OSError:
            continue
    return digest.hexdigest()


def _languages(meta: dict[str, Any]) -> list[str]:
    orange = meta.get("orange") if isinstance(meta, dict) else None
    value = orange.get("languages") if isinstance(orange, dict) else None
    if isinstance(value, str):
        value = [value]
    return [str(v).strip().lower() for v in value or [] if str(v).strip()]


def _catalog(workspace: Workspace | None) -> _Catalog:
    key = str(workspace.root) if workspace is not None else ""
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None and now - cached[1] < _CACHE_TTL_S:
        return cached[2]
    fingerprint = skills_fingerprint(workspace)
    if cached is not None and cached[0] == fingerprint:
        with _cache_lock:
            _cache[key] = (fingerprint, now, cached[2])
        return cached[2]
    catalog = _Catalog()
    for info in discover_skills(workspace).skills:
        try:
            parsed = parse_skill_md(info.path)
        except Exception as exc:  # changed since the scan: skipped this time
            log.debug("cannot read skill %s: %s", info.path, exc)
            continue
        catalog.skills.append((info, parsed.body, parsed.model_invocable, _languages(parsed.metadata)))
    with _cache_lock:
        _cache[key] = (fingerprint, now, catalog)
    return catalog


def _matches_language(languages: list[str], output_language: str | None) -> bool:
    lang = (output_language or "").lower()
    return any(lang == want or lang.startswith(want + "-") for want in languages)


def select_skills(
    workspace: Workspace | None, stage: str | None, output_language: str | None = None
) -> SkillSelection:
    """The skills of a call of ``stage`` (a call stage, :func:`skill_stage`) — see the module docstring."""
    wanted = skill_stage(stage)
    selection = SkillSelection(stage=wanted)
    if wanted is None:
        return selection
    order = {SkillLayer.PROJECT: 0, SkillLayer.USER: 1, SkillLayer.BUILTIN: 2}
    chosen: list[tuple[SkillInfo, str, bool]] = []
    for info, body, invocable, languages in _catalog(workspace).skills:
        if not info.compatible or not invocable or info.requires_confirmation:
            continue
        if languages:
            if not _matches_language(languages, output_language):
                continue  # a language skill for another language
            # the call writes in this skill's language: inlined into paper text, offered elsewhere
            chosen.append((info, body, wanted == "writing"))
        elif info.stage == wanted:
            chosen.append((info, body, False))
    chosen.sort(key=lambda item: (order[item[0].layer], item[0].name))
    budget = MAX_INLINE_CHARS
    for info, body, language_inline in chosen:
        description = " ".join(info.description.split())
        if len(description) > _DESCRIPTION_CHARS:
            description = description[: _DESCRIPTION_CHARS - 1].rstrip() + "…"
        inline = (info.layer is not SkillLayer.BUILTIN or language_inline) and len(body) <= budget
        use = SkillUse(
            name=info.name,
            layer=info.layer,
            path=info.path,
            description=description,
            content_sha256=info.content_sha256,
            mode="inline" if inline else "offered",
            body=body if inline else "",
        )
        if inline:
            budget -= len(body)
            selection.inline.append(use)
        else:
            selection.offered.append(use)
    return selection


def load_skill_tool(selection: SkillSelection) -> ToolSpec | None:
    """The ``load_skill`` tool for the offered skills of ``selection`` (``None`` when none is offered)."""
    from orange_core.runtime_api import ToolSpec

    offered = {use.name: use for use in selection.offered}
    if not offered:
        return None

    def load_skill(name: str, file: str | None = None) -> str:
        """Read a skill offered for this step: its SKILL.md, or one of its files (``file``: a path inside
        the skill folder, e.g. ``references/checklist.md``)."""
        use = offered.get(name)
        if use is None:
            return f"No skill named {name!r} is offered for this step. Offered: {', '.join(sorted(offered))}."
        root = use.path.resolve()
        target = (root / (file or SKILL_FILE)).resolve()
        if root not in target.parents and target != root:
            return "That file is outside the skill folder."
        if not target.is_file():
            return f"The skill {name!r} has no file {file!r}."
        try:
            data = target.read_bytes()[: MAX_LOAD_BYTES + 1]
        except OSError:
            return "The file cannot be read."
        text = data[:MAX_LOAD_BYTES].decode("utf-8", errors="replace")
        if len(data) > MAX_LOAD_BYTES:
            text += "\n[… cut]"
        return text

    return ToolSpec(
        name="load_skill",
        description="Read one of the skills offered for this step (its SKILL.md, or a file it refers to).",
        func=load_skill,
    )
