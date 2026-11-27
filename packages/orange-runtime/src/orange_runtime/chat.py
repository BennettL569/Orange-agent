"""Foreground (interactive) orchestrator agent (plan D1 reuse table: Skills, AskUser, AG-UI).

:func:`build_chat_agent` returns a ``pydantic_ai.Agent`` for the web/CLI chat:

* ``output_type = [str, DeferredToolRequests]``: the agent answers in text, or pauses on deferred
  calls (questions, approvals);
* ``AskUser(answerer=None)``: the model may ask the user multiple-choice questions; the run then
  ends with ``DeferredToolRequests`` and the client answers in the next request (AG-UI tool
  message). **Foreground only** - background jobs never use AskUser; they return ``NeedsInput``
  and wait on the inbox (plan D1 "known limits" 1);
* Harness ``Skills`` over ``skill_dirs`` in precedence order *project -> user -> builtin*
  (``duplicate_names="keep_first"``, missing directories skipped). Skills are read at the start of
  every run, so edits show up without rebuilding the agent;
* ``tools`` are Orange :class:`~orange_core.runtime_api.ToolSpec`\\ s; ``requires_approval=True``
  becomes an AG-UI interrupt (the user approves or denies the call).

:func:`load_skill_catalog` lists the same skills for a host (``GET /skills``, a CLI ``/skill`` menu).
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from orange_core.prompts import language_instruction
from orange_core.runtime_api import CallAttribution, ModelRef, ModelUnavailable, ProviderResolver, ToolSpec
from orange_core.secrets import redact
from pydantic import BaseModel, Field
from pydantic_ai import Agent, DeferredToolRequests
from pydantic_ai.models import Model
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness import AskUser, Skills

from orange_runtime.models import ModelCache, ModelFactory
from orange_runtime.tools import DEFAULT_TOOL_RETRIES, tool_from_spec

__all__ = ["CHAT_ROLE", "SkillCatalog", "SkillInfo", "build_chat_agent", "chat_skills", "load_skill_catalog"]

CHAT_ROLE = "chat"

_shared_cache = ModelCache()


class SkillInfo(BaseModel):
    """One skill visible to the chat agent (or to a person, via a host menu)."""

    name: str
    description: str
    directory: str
    layer: int  # index into the skill_dirs passed (0 = highest precedence, e.g. project)
    model_invocable: bool = True
    user_invocable: bool = True


class SkillCatalog(BaseModel):
    skills: list[SkillInfo] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)  # human-readable reasons (duplicates, invalid files)


def _resolved_dirs(skill_dirs: Sequence[Path]) -> list[Path]:
    return [Path(d).expanduser().resolve() for d in skill_dirs]


def _existing_dirs(skill_dirs: Sequence[Path]) -> list[Path]:
    return [d for d in _resolved_dirs(skill_dirs) if d.is_dir()]


def chat_skills(skill_dirs: Sequence[Path], *, read_files: bool = True) -> Skills[Any] | None:
    """Harness ``Skills`` over the existing ``skill_dirs`` (precedence order), or ``None`` if there are none.

    The libraries are read through a ``LocalWorkspaceBackend`` rooted at their common parent, so the
    model needs no workspace of its own; ``read_files=True`` lets it read files inside a skill it loaded
    (never outside it).
    """
    dirs = _existing_dirs(skill_dirs)
    if not dirs:
        return None
    root = Path(os.path.commonpath([str(d) for d in dirs]))
    return Skills(
        [str(d) for d in dirs],
        workspace=LocalWorkspaceBackend(root),
        missing_directories="skip",
        duplicate_names="keep_first",
        read_files=read_files,
    )


async def load_skill_catalog(skill_dirs: Sequence[Path]) -> SkillCatalog:
    """The skills the chat agent would offer, with their layer (index in ``skill_dirs``)."""
    skills = chat_skills(skill_dirs, read_files=False)
    if skills is None:
        return SkillCatalog()
    catalog = await skills.load()
    dirs = _resolved_dirs(skill_dirs)
    infos: list[SkillInfo] = []
    for skill in catalog.skills:
        directory = Path(skill.directory)
        layer = next((i for i, d in enumerate(dirs) if directory.is_relative_to(d)), len(dirs))
        infos.append(
            SkillInfo(
                name=skill.name,
                description=skill.description,
                directory=str(directory),
                layer=layer,
                model_invocable=skill.model_invocable,
                user_invocable=skill.user_invocable,
            )
        )
    return SkillCatalog(skills=infos, skipped=[redact(str(s)) for s in catalog.skipped])


def _chat_model(
    model_ref: ModelRef,
    fallback_models: Sequence[ModelRef],
    resolver: ProviderResolver,
    cache: ModelCache,
) -> Model:
    models: list[Model] = []
    problems: list[str] = []
    for ref in [model_ref, *fallback_models]:
        try:
            models.append(cache.get(ref, resolver.resolve(ref.provider)))
        except ModelUnavailable as exc:
            problems.append(f"{ref.ref}: {redact(exc.message)}")
    if not models:
        raise ModelUnavailable("no usable model for the chat agent", details={"models": problems})
    return models[0] if len(models) == 1 else FallbackModel(models[0], *models[1:])


def build_chat_agent(
    *,
    model_ref: ModelRef,
    resolver: ProviderResolver,
    tools: Sequence[ToolSpec],
    skill_dirs: Sequence[Path],
    instructions: str,
    output_language: str = "en",
    fallback_models: Sequence[ModelRef] = (),
    attribution: CallAttribution | None = None,
    model_factory: ModelFactory | None = None,
    temperature: float | None = None,
    max_output_tokens: int | None = None,
    tool_retries: int = DEFAULT_TOOL_RETRIES,
    name: str = "orange_chat",
) -> Agent[None, str | DeferredToolRequests]:
    """The foreground orchestrator agent (see the module docstring).

    Raises :class:`ModelUnavailable` when neither ``model_ref`` nor a fallback can be set up.
    ``attribution`` is what tools receive in their ``ToolContext`` (default: role ``"chat"``).
    """
    cache = ModelCache(model_factory) if model_factory else _shared_cache
    model = _chat_model(model_ref, fallback_models, resolver, cache)
    attribution = attribution or CallAttribution(role=CHAT_ROLE)
    capabilities: list[Any] = [AskUser(answerer=None)]
    skills = chat_skills(skill_dirs)
    if skills is not None:
        capabilities.append(skills)
    settings = ModelSettings()
    if temperature is not None:
        settings["temperature"] = temperature
    if max_output_tokens is not None:
        settings["max_tokens"] = max_output_tokens
    full_instructions = "\n\n".join(
        p for p in (instructions.strip(), language_instruction(output_language)) if p
    )
    return Agent(
        model,
        output_type=[str, DeferredToolRequests],
        instructions=full_instructions,
        tools=[
            tool_from_spec(spec, attribution, max_retries=tool_retries, honor_approval=True) for spec in tools
        ],
        capabilities=capabilities,
        model_settings=settings or None,
        retries={"tools": tool_retries, "output": 1},
        name=name,
        defer_model_check=True,
    )
