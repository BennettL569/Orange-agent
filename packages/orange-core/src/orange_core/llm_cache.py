"""LLM request cache: record / replay agent answers by request hash (plan D5 constraint 5, §5.1
``.orange-cache/llm``, §5.14 item 3).

**Never on for real users.** The cache exists for tests, evals and development: it makes a pipeline
run reproducible without a provider (``replay``) and lets a developer iterate on non-LLM code without
paying for the same calls again (``reuse``). Nothing turns it on by default; the server enables it
only through ``ORANGE_LLM_CACHE`` (and says so at start-up and in ``orange doctor``).

:class:`CachingRuntime` wraps an :class:`~orange_core.runtime_api.AgentRuntime`. The wrap order is
``MeteredRuntime(AgentContextRuntime(CachingRuntime(real runtime)))`` (``build_services``): the budget
pre-check still runs, and a cached answer is written to the ledger with ``cached=true``, zero requests
and zero cost. The project briefing and the stage's skills
(:class:`~orange_core.agent_context.AgentContextRuntime`) are added above the cache, so they are part of
the request key: editing ``ORANGE.md``, the memory or a skill changes the key of every request that
carries them (a ``replay`` recording made before then misses).

Modes (:data:`LlmCacheMode`):

* ``off`` - no cache (the default everywhere);
* ``record`` - every call goes to the provider; its answer is stored (an older answer for the same
  request is replaced);
* ``replay`` - answers come only from the store; a request that was never recorded raises
  :class:`LlmCacheMiss` (``runtime.cache_miss``) and nothing is sent anywhere;
* ``reuse`` - a stored answer is served, otherwise the provider is called and its answer stored.
  Calls that offer tools with side effects always go to the provider in this mode.

The request key (:func:`request_key`) is the SHA-256 of everything that shapes the answer: role,
prompt reference, rendered instructions and user prompt, output type (name and JSON schema), the
model and its fallbacks, the tools offered (name, description, flags, parameter names),
``allow_needs_input``, output language, temperature, output-token and request limits. Attribution
(workspace, job, point, stage), ``metadata`` (idempotency keys, estimates, trace ids) and the timeout
are not part of it, so the same request in another job or workspace hits the same entry.

On replay the stored *final* answer is returned: tools are not executed again.

Store layout (:class:`LlmCacheStore`): ``<root>/<key[:2]>/<key>.json``, one JSON object per request
(:class:`CacheEntry`: the answer, the model that gave it, the recorded usage and per-part digests of
the request for diagnosing misses - never the prompt text itself). The workspace default root is
``WorkspacePaths.llm_cache`` (``.orange-cache/llm``, git-ignored).
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from orange_core.runtime_api import (
    AgentCall,
    AgentResult,
    AgentRuntime,
    ModelRef,
    NeedsInput,
    RuntimeFailure,
    ToolSpec,
    Usage,
)

__all__ = [
    "CACHE_FORMAT",
    "ENV_LLM_CACHE",
    "ENV_LLM_CACHE_DIR",
    "CacheEntry",
    "CachingRuntime",
    "LlmCacheMiss",
    "LlmCacheMode",
    "LlmCacheStore",
    "parse_mode",
    "request_key",
    "request_parts",
]

log = logging.getLogger(__name__)

#: Version of the key derivation and of the entry format; bumping it invalidates every recording.
CACHE_FORMAT = 1

#: Environment variable that selects the mode for the server (and evals): off | record | replay | reuse.
ENV_LLM_CACHE = "ORANGE_LLM_CACHE"
#: Optional shared store directory (default: each workspace's ``.orange-cache/llm``).
ENV_LLM_CACHE_DIR = "ORANGE_LLM_CACHE_DIR"

LlmCacheMode = Literal["off", "record", "replay", "reuse"]
_MODES: tuple[str, ...] = get_args(LlmCacheMode)


class LlmCacheMiss(RuntimeFailure):
    """Replay mode found no recorded answer for a request (nothing was sent to a provider)."""

    code = "runtime.cache_miss"


def parse_mode(value: str | None) -> LlmCacheMode:
    """``value`` as a mode (empty / ``None`` = ``off``, case-insensitive); ``ValueError`` otherwise."""
    mode = (value or "off").strip().lower() or "off"
    if mode not in _MODES:
        raise ValueError(f"LLM cache mode must be one of {', '.join(_MODES)}, got {value!r}")
    return mode  # type: ignore[return-value]


# --- request key -----------------------------------------------------------------------------------


def _type_fingerprint(tp: Any) -> dict[str, Any]:
    name = f"{getattr(tp, '__module__', '')}.{getattr(tp, '__qualname__', repr(tp))}"
    try:
        schema: Any = TypeAdapter(tp).json_schema()
    except Exception:  # a type pydantic cannot describe: its name has to do
        schema = None
    return {"name": name, "schema": schema}


def _tool_fingerprint(tool: ToolSpec) -> dict[str, Any]:
    try:
        params = list(inspect.signature(tool.func).parameters)
    except (TypeError, ValueError):
        params = []
    out: dict[str, Any] = {
        "name": tool.name,
        "description": tool.description,
        "side_effects": tool.side_effects,
        "requires_approval": tool.requires_approval,
        "params": params,
    }
    if tool.approval is not None:  # only then: keys of tools without a per-call predicate stay as before
        out["per_call_approval"] = True
    return out


def request_parts(call: AgentCall[Any]) -> dict[str, Any]:
    """The parts of ``call`` that make up its key (see the module docstring)."""
    return {
        "format": CACHE_FORMAT,
        "role": call.role,
        "prompt_ref": call.prompt_ref,
        "instructions": call.instructions,
        "user_prompt": call.user_prompt,
        "output_type": _type_fingerprint(call.output_type),
        "model": call.model.ref,
        "fallbacks": [ref.ref for ref in call.fallback_models],
        "tools": sorted((_tool_fingerprint(t) for t in call.tools), key=lambda t: t["name"]),
        "allow_needs_input": call.allow_needs_input,
        "output_language": call.output_language,
        "temperature": call.temperature,
        "max_output_tokens": call.max_output_tokens,
        "max_requests": call.max_requests,
    }


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str).encode()


def request_key(call: AgentCall[Any]) -> str:
    """SHA-256 (hex) of :func:`request_parts`."""
    return hashlib.sha256(_canonical(request_parts(call))).hexdigest()


def _digests(parts: dict[str, Any]) -> dict[str, str]:
    return {k: hashlib.sha256(_canonical(v)).hexdigest()[:12] for k, v in parts.items()}


# --- store -----------------------------------------------------------------------------------------


class CacheEntry(BaseModel):
    """One recorded answer (``<root>/<key[:2]>/<key>.json``)."""

    format: int = CACHE_FORMAT
    key: str
    recorded_at: str
    role: str
    prompt_ref: str
    model: str
    """The requested model."""
    served_model: str
    """The model that answered (a fallback when the primary failed)."""
    output_type: str
    output: Any = None
    needs_input: NeedsInput | None = None
    usage: Usage = Field(default_factory=Usage)
    """What the recorded call cost when it was made (replays are charged at zero)."""
    parts: dict[str, str] = Field(default_factory=dict)
    """Short digests of each key part, to see which part changed when a replay misses."""


class LlmCacheStore:
    """Entries under ``root`` (created on the first write). Thread-safe: writes are atomic renames."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def path(self, key: str) -> Path:
        if len(key) < 3 or not all(c in "0123456789abcdef" for c in key):
            raise ValueError(f"not a cache key: {key!r}")
        return self.root / key[:2] / f"{key}.json"

    def get(self, key: str) -> CacheEntry | None:
        """The entry for ``key``, ``None`` when there is none (an unreadable entry counts as none)."""
        path = self.path(key)
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return None
        try:
            entry = CacheEntry.model_validate_json(raw)
        except ValidationError:
            log.warning("ignoring an unreadable LLM cache entry %s", path)
            return None
        if entry.format != CACHE_FORMAT or entry.key != key:
            return None
        return entry

    def put(self, entry: CacheEntry) -> Path:
        path = self.path(entry.key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(entry.model_dump_json(indent=2).encode())
                fh.write(b"\n")
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return path

    def keys(self) -> Iterator[str]:
        if not self.root.is_dir():
            return
        for path in sorted(self.root.glob("??/*.json")):
            yield path.stem

    def __len__(self) -> int:
        return sum(1 for _ in self.keys())


# --- runtime ---------------------------------------------------------------------------------------


class CachingRuntime:
    """An :class:`AgentRuntime` serving recorded answers (see the module docstring).

    ``inner`` may be ``None`` only in ``replay`` mode (nothing is ever sent).
    """

    def __init__(self, inner: AgentRuntime | None, store: LlmCacheStore, mode: LlmCacheMode) -> None:
        mode = parse_mode(mode)
        if mode == "off":
            raise ValueError("CachingRuntime needs a cache mode other than 'off' (use the inner runtime)")
        if inner is None and mode != "replay":
            raise ValueError(f"LLM cache mode {mode!r} needs a runtime to call")
        self.inner = inner
        self.store = store
        self.mode: LlmCacheMode = mode
        self.hits = 0
        self.misses = 0
        self.recorded = 0

    def describe(self) -> dict[str, Any]:
        base = self.inner.describe() if self.inner is not None else {"runtime": "llm-cache"}
        return {**base, "llm_cache": self.mode}

    async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
        key = request_key(call)
        if self.mode == "record":
            return await self._call_and_store(key, call)
        if self.mode == "reuse" and any(tool.side_effects for tool in call.tools):
            assert self.inner is not None
            return await self.inner.run(call)
        entry = await asyncio.to_thread(self.store.get, key)
        if entry is not None:
            try:
                result = self._result(call, key, entry)
            except ValidationError as exc:
                log.warning("LLM cache entry %s no longer fits %s: %s", key[:12], call.role, exc)
            else:
                self.hits += 1
                return result
        self.misses += 1
        if self.mode == "replay":
            raise LlmCacheMiss(
                f"no recorded answer for this {call.role} request (prompt {call.prompt_ref}, "
                f"model {call.model.ref}); record it again with a real model",
                details={
                    "role": call.role,
                    "prompt_ref": call.prompt_ref,
                    "model": call.model.ref,
                    "key": key,
                    "parts": _digests(request_parts(call)),
                },
            )
        return await self._call_and_store(key, call)

    async def _call_and_store(self, key: str, call: AgentCall[Any]) -> AgentResult[Any]:
        assert self.inner is not None
        result = await self.inner.run(call)
        try:
            entry = self._entry(key, call, result)
            await asyncio.to_thread(self.store.put, entry)
            self.recorded += 1
        except Exception as exc:  # a full disk must not fail the call that already succeeded
            log.warning("cannot record an LLM answer for %s: %s", call.role, exc)
        return result

    @staticmethod
    def _entry(key: str, call: AgentCall[Any], result: AgentResult[Any]) -> CacheEntry:
        adapter: TypeAdapter[Any] = TypeAdapter(call.output_type)
        output = adapter.dump_python(result.output, mode="json") if result.output is not None else None
        return CacheEntry(
            key=key,
            recorded_at=datetime.now(UTC).isoformat(timespec="seconds"),
            role=call.role,
            prompt_ref=call.prompt_ref,
            model=call.model.ref,
            served_model=result.model.ref,
            output_type=_type_fingerprint(call.output_type)["name"],
            output=output,
            needs_input=result.needs_input,
            usage=result.usage,
            parts=_digests(request_parts(call)),
        )

    @staticmethod
    def _result(call: AgentCall[Any], key: str, entry: CacheEntry) -> AgentResult[Any]:
        output = None
        if entry.output is not None:
            output = TypeAdapter(call.output_type).validate_python(entry.output)
        supplied = call.metadata.get("trace_id")
        trace_id = supplied if isinstance(supplied, str) and supplied else f"llmcache-{key[:16]}"
        return AgentResult[call.output_type](  # type: ignore[name-defined]
            output=output,
            needs_input=entry.needs_input,
            usage=Usage(cost_usd=0.0),
            model=ModelRef.parse(entry.served_model),
            prompt_ref=call.prompt_ref,
            trace_id=trace_id,
            duration_s=0.0,
            cached=True,
        )
