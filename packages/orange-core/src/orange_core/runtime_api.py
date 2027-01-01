"""AgentRuntime contract (docs/dev/ARCHITECTURE.md §5).

The domain layer talks to LLMs only through :class:`AgentRuntime`. The production implementation
lives in ``orange_runtime`` (Pydantic AI v2 + Harness); tests use ``orange_core.testing.FakeRuntime``.
This module must stay framework-free.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from enum import StrEnum
from typing import Any, Generic, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from orange_core.errors import OrangeError

T = TypeVar("T", bound=BaseModel)


class ModelRef(BaseModel):
    """A concrete model: Orange provider id + exact model snapshot id (never an alias like ``latest``)."""

    model_config = ConfigDict(frozen=True)

    provider: str
    model: str

    @property
    def ref(self) -> str:
        return f"{self.provider}:{self.model}"

    @classmethod
    def parse(cls, value: str) -> ModelRef:
        provider, sep, model = value.partition(":")
        if not sep or not provider or not model:
            raise ValueError(f"model reference must look like 'provider:model', got {value!r}")
        return cls(provider=provider, model=model)

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.ref


class CallAttribution(BaseModel):
    """Who/what a call is charged to (budget ledger, AI-usage ledger, traces)."""

    role: str
    workspace_id: str | None = None
    point_id: str | None = None
    stage: str | None = None
    job_id: str | None = None
    card: str | None = None
    """Card of an exploration round (``r1:3``) for calls made before the card is a point (cheap
    screen, pre-scores), so cost reports can count them per card (``budget.charged``)."""


class QuestionCategory(StrEnum):
    """Why a question is asked. The blocking rule (plan §5.6) is implemented in orange_core.questions."""

    HYPOTHESIS = "hypothesis"
    METRIC = "metric"
    DATASET = "dataset"
    VENUE = "venue"
    BUDGET = "budget"
    ETHICS = "ethics"
    SCOPE = "scope"  # direction / sub-direction choice
    WORDING = "wording"
    ORDERING = "ordering"
    DEFAULT_PARAM = "default_param"
    OTHER = "other"


class NeedsInput(BaseModel):
    """Returned by an agent instead of its normal output when it cannot proceed without the user."""

    question: str
    why: str
    options: list[str] = Field(default_factory=list)
    category: QuestionCategory = QuestionCategory.OTHER


class SourcedAssumption(BaseModel):
    """A gap an agent filled itself, travelling **with** its normal output (plan §5.6): only wording,
    ordering or a cheap-to-revert default parameter, and only with a basis the agent was given — a
    paper the researcher listed or a work found for the point (``paper``: its identifier), an earlier
    answer (``prior_answer``: ``Q0003``), a project setting (``config``: a dotted ``orange.toml`` key) or
    the project briefing (``user_note``: ``ORANGE.md``, ``AGENTS.md``, ``memory/<file>``).

    Code decides (``orange_core.questions``): the basis is checked against what the call was given
    (fail closed) and the category / ``ask_policy`` rule applies; a refused assumption becomes the
    ``question`` instead — blocking or not by the same rule."""

    text: str = Field(min_length=3, max_length=300)
    """The assumption as one sentence ("Report results as mean ± std over 5 seeds")."""
    category: QuestionCategory = QuestionCategory.DEFAULT_PARAM
    basis_kind: str = Field(pattern=r"^(paper|prior_answer|config|user_note)$")
    basis_ref: str = Field(min_length=1, max_length=200)
    quote: str | None = Field(default=None, max_length=300)
    """A short quote from the basis that supports the assumption, if any."""
    question: str = Field(min_length=3, max_length=300)
    """What to ask the user instead when the assumption is not accepted."""
    options: list[str] = Field(default_factory=list, max_length=4)


class ToolContext(BaseModel):
    """Passed to tools whose first parameter is annotated with ``ToolContext``."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    attribution: CallAttribution
    services: Any = None  # opaque bag (e.g. a Workspace) injected by the caller
    approved_by_user: bool = False
    """The user approved this very call (foreground chat). False when the permission policy lets the tool run
    without asking and when an approval reviewer approved it."""


class ApprovalRequest(BaseModel):
    """A tool call waiting for approval, handed to an approval reviewer (``approvals_reviewer =
    "auto_review"``). ``arguments`` are the model's arguments as given (the reviewer redacts and
    bounds them before showing them to a model)."""

    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    tool_call_id: str | None = None
    attribution: CallAttribution


class ApprovalVerdict(BaseModel):
    """Output of the ``approval_reviewer`` role: approve the pending tool call or not, and why."""

    approve: bool
    """True only when the call clearly matches what the user asked for in this conversation."""
    reason: str = Field(min_length=1, max_length=400)
    """One or two sentences the user can audit."""


#: An approval reviewer: decides a pending call, or returns ``None`` when it cannot (the call then
#: goes to the user; it never runs without an approval).
ApprovalReviewer = Callable[[ApprovalRequest], Awaitable[ApprovalVerdict | None]]


class ToolSpec(BaseModel):
    """Framework-agnostic tool. ``func`` may be sync or async; its parameters must be annotated with
    Pydantic-compatible types (the runtime derives the JSON schema from them). If the first parameter
    is annotated ``ToolContext`` it receives the call context and is hidden from the model."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    description: str
    func: Callable[..., Any] | Callable[..., Awaitable[Any]]
    side_effects: bool = False
    requires_approval: bool = False
    approval: Callable[[Mapping[str, Any]], bool] | None = None
    """When set it decides, per call (from the call's arguments), whether the call needs the user's
    approval; ``requires_approval`` stays the static flag (set from the permission policy,
    ``orange_capabilities.permissions``). Unattended runs refuse a call that needs approval."""
    services: Any = None  # forwarded into ToolContext.services


class Usage(BaseModel):
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = None  # None when the price is unknown
    estimated: bool = False
    """Some tokens were counted from the text because the provider did not report them."""

    def __add__(self, other: Usage) -> Usage:
        cost = None if self.cost_usd is None and other.cost_usd is None else (self.cost_usd or 0) + (other.cost_usd or 0)
        return Usage(
            requests=self.requests + other.requests,
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            cost_usd=cost,
            estimated=self.estimated or other.estimated,
        )


class AgentCall(BaseModel, Generic[T]):
    """One structured agent invocation (may internally use several model requests and tool calls)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    role: str
    prompt_ref: str  # "<prompt_id>@<version>#<sha256[:8]>" from orange_core.prompts
    instructions: str  # rendered system prompt (English; output language injected separately)
    user_prompt: str
    output_type: type[T]
    model: ModelRef
    fallback_models: list[ModelRef] = Field(default_factory=list)
    tools: list[ToolSpec] = Field(default_factory=list)
    allow_needs_input: bool = False
    output_language: str = "en"  # BCP-47, e.g. "en" or "zh-CN"
    temperature: float | None = None
    max_output_tokens: int | None = None
    max_requests: int = 8
    timeout_s: float = 300.0
    attribution: CallAttribution
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentResult(BaseModel, Generic[T]):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    output: T | None = None
    needs_input: NeedsInput | None = None
    usage: Usage = Field(default_factory=Usage)
    model: ModelRef  # the model actually used (after fallbacks)
    prompt_ref: str
    trace_id: str
    duration_s: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)
    """Provenance added by runtime decorators (``briefing`` / ``skills`` from
    :class:`~orange_core.agent_context.AgentContextRuntime`); recorded with the call's
    ``budget.charged`` event (``context``)."""
    cached: bool = False
    """The answer was served from the LLM request cache (:mod:`orange_core.llm_cache`): nothing was
    sent to a provider, ``usage`` is zero and the ledger records the call with ``cached=true``."""
    usage_by_model: dict[str, Usage] = Field(default_factory=dict)
    """``usage`` per model ref, only when more than one model of the chain answered requests of this call
    (a fallback took over halfway): each part is priced with its own model."""

    def require_output(self) -> T:
        if self.output is None:
            raise NeedsInputRaised(self.needs_input)
        return self.output


@runtime_checkable
class AgentRuntime(Protocol):
    async def run(self, call: AgentCall[T]) -> AgentResult[T]: ...

    def describe(self) -> dict[str, Any]:
        """Name/version info recorded in provenance (e.g. {"runtime": "pydantic-ai", "version": "2.78.0"})."""
        ...


# --- provider resolution & embeddings (implemented by orange_core.models / orange_runtime) ------


class ApiProtocol(StrEnum):
    """Wire protocol a provider speaks (plan §5.9)."""

    OPENAI_CHAT = "openai-chat"
    OPENAI_RESPONSES = "openai-responses"
    ANTHROPIC_MESSAGES = "anthropic-messages"
    GEMINI = "gemini"


class ResolvedProvider(BaseModel):
    """Everything a runtime needs to talk to one configured provider. Produced by
    ``orange_core.models.ProviderResolverImpl`` from AppConfig.providers + presets + the SecretStore.
    ``api_key`` is None for keyless local servers (Ollama, vLLM, LM Studio)."""

    model_config = ConfigDict(frozen=True)

    id: str  # Orange provider id, e.g. "deepseek", "my-vllm"
    preset: str | None = None  # preset key, e.g. "deepseek", "moonshot", "dashscope", "zai", "ollama"
    protocol: ApiProtocol
    base_url: str | None = None  # None = the SDK default for a native provider
    api_key: str | None = Field(default=None, repr=False)
    native: str | None = None  # pydantic_ai provider module to prefer, e.g. "deepseek", "anthropic", "openai"
    headers: dict[str, str] = Field(default_factory=dict)
    max_concurrent: int | None = None
    """At most this many requests to the provider in flight at once, process-wide (every workspace,
    job and chat turn of the server); ``None`` = no concurrency limit. The resolver fills the effective
    value (``[providers.<id>] max_concurrent``, else ``DEFAULT_PROVIDER_MAX_CONCURRENT``)."""
    requests_per_minute: int | None = None
    """At most this many requests started per rolling minute, process-wide; ``None`` = no limit."""


@runtime_checkable
class ProviderResolver(Protocol):
    def resolve(self, provider_id: str) -> ResolvedProvider:
        """Raise ModelUnavailable if the provider is unknown, disabled, or its key is missing."""
        ...


@runtime_checkable
class Embedder(Protocol):
    """Text embedder used by the knowledge base. ``model_id`` is stored next to an index; changing it
    triggers a rebuild (plan §D8)."""

    model_id: str
    dimensions: int

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        """kind: "document" or "query"."""
        ...


@runtime_checkable
class Reranker(Protocol):
    """Relevance model the knowledge base uses to reorder its fused hits (the ``reranker`` role, plan
    §D8: BM25 + vectors + RRF, then a reranker). Optional: without one the fused order stands. Served
    by an API provider's ``/rerank`` endpoint or by the local Qwen3-Reranker component (scores are
    probabilities in 0..1 there)."""

    model_id: str

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        """One relevance score per document, in the order given (higher is more relevant)."""
        ...


# --- errors -----------------------------------------------------------------------------------


class RuntimeFailure(OrangeError):
    code = "runtime.failure"


class AgentTimeout(RuntimeFailure):
    code = "runtime.timeout"


class AgentCancelled(RuntimeFailure):
    code = "runtime.cancelled"


class ModelUnavailable(RuntimeFailure):
    """Provider not configured, key missing, or all fallbacks failed."""

    code = "runtime.model_unavailable"


class OutputValidationFailed(RuntimeFailure):
    code = "runtime.output_invalid"


class NeedsInputRaised(RuntimeFailure):
    code = "runtime.needs_input"

    def __init__(self, needs_input: NeedsInput | None):
        super().__init__("agent needs user input", details={"needs_input": needs_input.model_dump() if needs_input else None})
        self.needs_input = needs_input
