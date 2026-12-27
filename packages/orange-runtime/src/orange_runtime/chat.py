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
  becomes an AG-UI interrupt (the user approves or denies the call);
* every model of the chain (primary and fallbacks) sits behind its provider's process-wide request
  limiter (:mod:`orange_runtime.limits`), shared with the background jobs of every workspace;
* ``meter`` (a :class:`~orange_core.budget.meter.RequestMeter`): every model request is metered
  (plan §5.9 "每次调用都记入预算账本"). Before each request ``meter.check()`` runs (a used-up budget
  raises :class:`~orange_core.errors.BudgetExceeded` and ends the run; over AG-UI the client gets
  ``RUN_ERROR`` with code ``budget.exceeded``); after each request one ``budget.charged`` is written
  with that request's usage and the model that answered. A streamed request that ends early (an
  error while consuming it, a client disconnect, a cancellation) is charged with the usage known so
  far; a request that failed before answering is not charged. Token counts the provider leaves out are
  estimated from the text (:mod:`orange_runtime.usage`).

:func:`load_skill_catalog` lists the same skills for a host (``GET /skills``, a CLI ``/skill`` menu).
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orange_core.prompts import language_instruction
from orange_core.runtime_api import (
    ApprovalReviewer,
    CallAttribution,
    ModelRef,
    ModelUnavailable,
    ProviderResolver,
    ToolSpec,
    Usage,
)
from orange_core.secrets import redact
from pydantic import BaseModel, Field
from pydantic_ai import Agent, DeferredToolRequests
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness import AskUser, Skills

from orange_runtime.limits import ProviderLimiterRegistry, rate_limited
from orange_runtime.models import ModelCache, ModelFactory
from orange_runtime.tools import DEFAULT_TOOL_RETRIES, tool_from_spec
from orange_runtime.usage import request_usage

if TYPE_CHECKING:
    from orange_core.budget.meter import RequestMeter

__all__ = [
    "CHAT_ROLE",
    "MeteredChatModel",
    "SkillCatalog",
    "SkillInfo",
    "build_chat_agent",
    "chat_skills",
    "load_skill_catalog",
]

log = logging.getLogger(__name__)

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


class MeteredChatModel(WrapperModel):
    """Meters every request of the wrapped model (see the module docstring): ``meter.check()`` before,
    one ``budget.charged`` after, attributed to ``ref`` (the model of the chain that answered)."""

    def __init__(self, wrapped: Model, *, ref: ModelRef, requested: ModelRef, meter: RequestMeter) -> None:
        super().__init__(wrapped)
        self.orange_ref = ref
        self.orange_requested = requested
        self.orange_meter = meter

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        await self.orange_meter.acheck()
        started = time.perf_counter()
        response = await self.wrapped.request(messages, model_settings, model_request_parameters)
        await self.orange_meter.acharge(
            requested=self.orange_requested,
            served=self.orange_ref,
            usage=request_usage(
                response.usage, messages=messages, params=model_request_parameters, response=response
            ),
            duration_s=round(time.perf_counter() - started, 6),
        )
        return response

    @asynccontextmanager
    async def request_stream(  # type: ignore[override]
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: Any = None,
    ):
        await self.orange_meter.acheck()
        started = time.perf_counter()
        opened: Any = None
        try:
            async with self.wrapped.request_stream(
                messages, model_settings, model_request_parameters, run_context
            ) as stream:
                opened = stream
                yield stream
        except BaseException:
            if opened is not None:
                # The request was answered (the provider bills it): charge what is known so far. No
                # ``await`` here - in a cancelled scope every await would raise again.
                self._charge_now(self._stream_usage(opened, messages, model_request_parameters), started)
            raise
        await self.orange_meter.acharge(
            requested=self.orange_requested,
            served=self.orange_ref,
            usage=self._stream_usage(opened, messages, model_request_parameters),
            duration_s=round(time.perf_counter() - started, 6),
        )

    @staticmethod
    def _stream_usage(
        stream: Any, messages: list[ModelMessage], params: ModelRequestParameters
    ) -> Usage:
        response = stream.get() if hasattr(stream, "get") else None
        return request_usage(
            getattr(stream, "usage", None), messages=messages, params=params, response=response
        )

    def _charge_now(self, usage: Usage, started: float) -> None:
        try:
            self.orange_meter.charge(
                requested=self.orange_requested,
                served=self.orange_ref,
                usage=usage,
                duration_s=round(time.perf_counter() - started, 6),
            )
        except Exception as exc:  # never hide the original error
            log.warning("cannot charge an interrupted chat request to %s: %s", self.orange_ref.ref, exc)


def _chat_model(
    model_ref: ModelRef,
    fallback_models: Sequence[ModelRef],
    resolver: ProviderResolver,
    cache: ModelCache,
    *,
    meter: RequestMeter | None = None,
    limiters: ProviderLimiterRegistry | None = None,
) -> Model:
    if meter is not None and hasattr(meter, "check_prices"):
        meter.check_prices(model_ref, *fallback_models)
    models: list[Model] = []
    problems: list[str] = []
    for ref in [model_ref, *fallback_models]:
        try:
            provider = resolver.resolve(ref.provider)
            model: Model = rate_limited(cache.get(ref, provider), provider, limiters)
        except ModelUnavailable as exc:
            problems.append(f"{ref.ref}: {redact(exc.message)}")
            continue
        if meter is not None:
            model = MeteredChatModel(model, ref=ref, requested=model_ref, meter=meter)
        models.append(model)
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
    meter: RequestMeter | None = None,
    limiters: ProviderLimiterRegistry | None = None,
    approval_reviewer: ApprovalReviewer | None = None,
) -> Agent[None, str | DeferredToolRequests]:
    """The foreground orchestrator agent (see the module docstring).

    Raises :class:`ModelUnavailable` when neither ``model_ref`` nor a fallback can be set up.
    ``attribution`` is what tools receive in their ``ToolContext`` (default: role ``"chat"``).
    ``meter`` meters every model request (budget check before, ledger entry after); ``limiters`` are
    the per-provider request limiters (default: the process-wide registry). ``approval_reviewer``
    (``approvals_reviewer = "auto_review"``) answers approval requests before the user is asked; when
    it cannot decide, the call is deferred to the user (``orange_runtime.tools``).
    """
    cache = ModelCache(model_factory) if model_factory else _shared_cache
    model = _chat_model(model_ref, fallback_models, resolver, cache, meter=meter, limiters=limiters)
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
            tool_from_spec(
                spec, attribution, max_retries=tool_retries, honor_approval=True, reviewer=approval_reviewer
            )
            for spec in tools
        ],
        capabilities=capabilities,
        model_settings=settings or None,
        retries={"tools": tool_retries, "output": 1},
        name=name,
        defer_model_check=True,
    )
