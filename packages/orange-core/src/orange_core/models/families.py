"""Model *families* (lineages) for diversity rules (plan §5.7).

Orange's routing rules talk about model families: a judge panel needs at least two families, the
reviewer must not share the writer's family, the novelty critic should differ from the explorers.
The point of these rules is to avoid one developer's models grading their own output, so a family
here is a **lineage from one developer**: ``claude-opus`` and ``claude-haiku`` are both ``claude``;
``gpt``, ``o3`` and ``gpt-oss`` are all ``gpt``; ``gemini`` and ``gemma`` are both ``gemini``.

models.dev's own ``family`` field is finer (``claude-opus``, ``qwen-max`` …); it is kept as
``ModelInfo.catalog_family`` and normalized with :func:`lineage`.

Resolution order used by :meth:`orange_core.models.catalog.ModelCatalog.family_of`:

1. the catalog entry's family (normalized), if the model is in the catalog;
2. the model id (``qwen3:8b``, ``deepseek-v4-pro``), then the part after a ``vendor/`` prefix, then
   the vendor prefix itself (``anthropic/claude-…`` on OpenRouter, ``Qwen/Qwen3-…`` on SiliconFlow);
3. the preset's ``default_family`` (``deepseek`` → ``deepseek``, ``dashscope`` → ``qwen``);
4. ``None`` — unknown. Unknown families never count toward diversity requirements.
"""

from __future__ import annotations

import re

__all__ = ["LINEAGE_RULES", "VENDOR_FAMILIES", "family_from_model_id", "lineage"]

#: Ordered ``(regex, family)`` rules applied to a lower-cased family name or model id.
LINEAGE_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), family)
    for pattern, family in (
        (r"^(claude|anthropic)", "claude"),
        (r"^(gpt|chatgpt|o\d|o-|o$|text-embedding|codex|davinci|babbage|openai)", "gpt"),
        (r"^(gemini|gemma|nano-banana|lyria|learnlm|deep-research)", "gemini"),
        (r"^deepseek", "deepseek"),
        (r"^(qwen|qwq|qvq)", "qwen"),
        (r"^(kimi|moonshot)", "kimi"),
        (r"^(glm|chatglm|codegeex|cogview|zhipu)", "glm"),
        (r"^(minimax|abab)", "minimax"),
        (r"^(doubao|seed)", "doubao"),
        (r"^grok", "grok"),
        (r"^(mistral|mixtral|magistral|codestral|devstral|ministral|pixtral|voxtral)", "mistral"),
        (r"^(llama|meta-llama)", "llama"),
        (r"^ernie", "ernie"),
        (r"^hunyuan", "hunyuan"),
        (r"^step", "step"),
        (r"^phi", "phi"),
        (r"^(command|cohere|aya)", "cohere"),
        (r"^yi-", "yi"),
        (r"^intern", "internlm"),
        (r"^nemotron", "nemotron"),
        (r"^granite", "granite"),
        (r"^baichuan", "baichuan"),
        (r"^mimo", "mimo"),
    )
)

#: ``vendor/`` prefixes of aggregator / hub model ids → family.
VENDOR_FAMILIES: dict[str, str] = {
    "anthropic": "claude",
    "openai": "gpt",
    "google": "gemini",
    "deepseek": "deepseek",
    "deepseek-ai": "deepseek",
    "qwen": "qwen",
    "alibaba": "qwen",
    "moonshotai": "kimi",
    "z-ai": "glm",
    "zai-org": "glm",
    "thudm": "glm",
    "zhipuai": "glm",
    "minimax": "minimax",
    "minimaxai": "minimax",
    "x-ai": "grok",
    "xai": "grok",
    "mistralai": "mistral",
    "meta-llama": "llama",
    "bytedance": "doubao",
    "bytedance-seed": "doubao",
}


def lineage(name: str | None) -> str | None:
    """Normalize a family name or model id to a lineage (``claude-opus`` → ``claude``); ``None`` if unknown."""
    if not name:
        return None
    text = name.strip().lower()
    for pattern, family in LINEAGE_RULES:
        if pattern.search(text):
            return family
    return None


def family_from_model_id(model_id: str) -> str | None:
    """Best-effort lineage of a bare model id (steps 2 of the module docstring)."""
    text = model_id.strip().lower()
    found = lineage(text)
    if found:
        return found
    if "/" in text:
        vendor, _, rest = text.rpartition("/")
        found = lineage(rest)
        if found:
            return found
        for part in vendor.split("/"):
            if part in VENDOR_FAMILIES:
                return VENDOR_FAMILIES[part]
    return None
