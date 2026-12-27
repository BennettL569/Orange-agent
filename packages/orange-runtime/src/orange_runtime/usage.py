"""Token usage of one model request, estimated from the text when the endpoint does not report it.

Every provider bills by tokens, but some OpenAI / Anthropic compatible endpoints (third-party relays
above all) leave ``usage`` out of their answers or send zeros. Charged as reported, such a request
would cost nothing and a budget would never stop it. :func:`request_usage` therefore counts the side
(input, output) that is missing from the text that was sent or received and marks the result
(``Usage.estimated``). The count is rough and leans high for text; hidden reasoning tokens are not in the
answer, so they cannot be counted.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Sequence
from typing import Any

from orange_core.runtime_api import Usage
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.usage import RequestUsage

__all__ = ["estimate_tokens", "input_text", "output_text", "request_usage", "unanswered_usage"]

#: Characters per token of alphabetic text. Real text has about four, code and JSON about three.
_CHARS_PER_TOKEN = 3
#: From here on (CJK, kana, hangul, emoji...) a character is counted as one token.
_WIDE_FROM = 0x2E80


def estimate_tokens(texts: Iterable[str]) -> int:
    """Rough number of tokens in ``texts``."""
    wide = narrow = 0
    for text in texts:
        count = sum(1 for ch in text if ord(ch) >= _WIDE_FROM)
        wide += count
        narrow += len(text) - count
    return wide + math.ceil(narrow / _CHARS_PER_TOKEN)


def _part_texts(part: Any) -> Iterable[str]:
    for name in ("tool_name", "args", "content"):
        value = getattr(part, name, None)
        if value is None:
            continue
        for item in value if isinstance(value, (list, tuple)) else (value,):
            if isinstance(item, str):
                yield item
            elif isinstance(item, (dict, int, float)):
                yield json.dumps(item, ensure_ascii=False, default=str)
            elif isinstance(text := getattr(item, "content", None), str):
                yield text
            elif not hasattr(item, "media_type"):  # images and files are not billed by their text
                yield str(item)


def input_text(messages: Sequence[ModelMessage], params: ModelRequestParameters | None) -> list[str]:
    """What a request sends: the conversation, the current instructions and the tool schemas."""
    texts: list[str] = []
    instructions = None
    for message in messages:
        if isinstance(message, ModelRequest) and message.instructions:
            instructions = message.instructions  # only the latest ones are sent
        for part in message.parts:
            texts.extend(_part_texts(part))
    if instructions:
        texts.append(instructions)
    if params is not None:
        for tool in (*params.function_tools, *params.output_tools):
            texts += [tool.name, tool.description or "", json.dumps(tool.parameters_json_schema, default=str)]
    return texts


def output_text(response: ModelResponse | None) -> list[str]:
    return [text for part in response.parts for text in _part_texts(part)] if response is not None else []


def request_usage(
    reported: RequestUsage | None,
    *,
    messages: Sequence[ModelMessage],
    params: ModelRequestParameters | None,
    response: ModelResponse | None,
) -> Usage:
    """Orange ``Usage`` of one answered request (``requests=1``; a provider-reported price is kept)."""
    usage = Usage(requests=1)
    if reported is not None:
        cost = getattr(reported, "cost", None)
        usage = Usage(
            requests=1,
            input_tokens=reported.input_tokens,
            output_tokens=reported.output_tokens,
            cache_read_tokens=reported.cache_read_tokens,
            cache_write_tokens=reported.cache_write_tokens,
            cost_usd=float(cost) if cost is not None else None,
        )
    missing: dict[str, Any] = {}
    if usage.input_tokens <= 0:
        missing["input_tokens"] = estimate_tokens(input_text(messages, params))
    if usage.output_tokens <= 0 and (tokens := estimate_tokens(output_text(response))):
        missing["output_tokens"] = tokens
    if not missing:
        return usage
    if not usage.cost_usd:  # a price of zero tokens says nothing about this request
        missing["cost_usd"] = None
    return usage.model_copy(update={**missing, "estimated": True})


def unanswered_usage(messages: Sequence[ModelMessage], params: ModelRequestParameters | None) -> Usage:
    """Usage of a request that was sent but whose answer is lost (timeout, cancelled, unreadable): what
    was sent. How much the model wrote is unknown."""
    return Usage(requests=1, input_tokens=estimate_tokens(input_text(messages, params)), estimated=True)
