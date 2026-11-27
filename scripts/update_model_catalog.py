#!/usr/bin/env python3
"""Regenerate Orange's bundled model catalog (``content/catalog/models.json``) from models.dev.

models.dev (https://models.dev, repository ``anomalyco/models.dev``) publishes an MIT-licensed
catalog of model metadata as one JSON document (``https://models.dev/api.json``, ~7 MB). Orange
ships a trimmed snapshot: only the providers it has presets for, only the fields the Model Registry
uses, and only text / embedding / reranking models.

Usage (from the repository root)::

    uv run python scripts/update_model_catalog.py                       # download https://models.dev/api.json
    uv run python scripts/update_model_catalog.py ~/.cache/orange-dev/models.dev.api.json
    uv run python scripts/update_model_catalog.py SRC --out /tmp/models.json --retrieved-at 2026-11-27T13:30:00Z

The output is deterministic for a given input (sorted keys, no timestamps except ``retrieved_at``),
so diffs between snapshots stay readable. Review the diff before committing a refresh: prices of
CN-billed providers in models.dev are USD conversions, not official CNY prices.

Output shape::

    {"snapshot": {"source", "retrieved_at", "license": "MIT", "attribution", "source_sha256",
                  "generator", "provider_count", "model_count"},
     "providers": {"<models.dev provider id>": {"id", "name", "npm", "api", "env", "doc", "protocol",
                                                "model_list": bool, "models": {"<id>": {...}}}}}

Each model keeps: id, name, family, reasoning, tool_call, structured_output, attachment,
temperature, knowledge, release_date, last_updated, modalities, cost {input, output, cache_read,
cache_write} (USD per 1M tokens), limit {context, output}, plus status / type / open_weights /
protocol when present (protocol only when a model overrides its provider's npm package).

This script deliberately depends only on the standard library (``httpx`` is imported lazily when
downloading), so it can run before the workspace is synced.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_SOURCE = "https://models.dev/api.json"
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = REPO_ROOT / "content" / "catalog" / "models.json"

#: models.dev provider ids included in the snapshot (Orange presets reference them).
DEFAULT_PROVIDERS: tuple[str, ...] = (
    "openai",
    "anthropic",
    "google",
    "deepseek",
    "moonshotai",
    "moonshotai-cn",
    "alibaba",
    "alibaba-cn",
    "zhipuai",
    "zai",
    "minimax",
    "minimax-cn",
    "xai",
    "mistral",
    "openrouter",
    "lmstudio",
    "siliconflow",
    "siliconflow-cn",
    "volcengine",
)

#: Providers whose model list is not copied (huge aggregators; prices differ from first-party).
PROVIDER_ENTRY_ONLY: frozenset[str] = frozenset({"openrouter"})

#: Model ``type`` values Orange never routes to (no text output for agents, embedders or rerankers).
SKIPPED_TYPES: frozenset[str] = frozenset({"image", "video", "speech", "transcription", "realtime"})

#: npm package of the AI-SDK adapter → Orange wire protocol (``orange_core.runtime_api.ApiProtocol``).
NPM_PROTOCOL: dict[str, str] = {
    "@ai-sdk/openai": "openai-responses",
    "@ai-sdk/anthropic": "anthropic-messages",
    "@ai-sdk/google": "gemini",
    "@ai-sdk/google-vertex": "gemini",
}
DEFAULT_PROTOCOL = "openai-chat"

MODEL_FIELDS: tuple[str, ...] = (
    "id",
    "name",
    "family",
    "reasoning",
    "tool_call",
    "structured_output",
    "attachment",
    "temperature",
    "knowledge",
    "release_date",
    "last_updated",
    "open_weights",
    "status",
    "type",
)
COST_FIELDS: tuple[str, ...] = ("input", "output", "cache_read", "cache_write")
LIMIT_FIELDS: tuple[str, ...] = ("context", "output")

ATTRIBUTION = (
    "Model metadata from models.dev (https://models.dev, github.com/anomalyco/models.dev), "
    "MIT License. Trimmed by Orange's scripts/update_model_catalog.py."
)


def protocol_for_npm(npm: str | None) -> str:
    """Orange wire protocol for an AI-SDK npm package name (default ``openai-chat``)."""
    return NPM_PROTOCOL.get(npm or "", DEFAULT_PROTOCOL)


def load_source(source: str) -> tuple[bytes, str]:
    """Raw bytes of the models.dev document and its retrieval time (ISO-8601 UTC).

    ``source`` is a local path or an ``http(s)://`` URL. For files the modification time is used
    as retrieval time.
    """
    if source.startswith(("http://", "https://")):
        import httpx  # lazy: only needed for downloads

        response = httpx.get(
            source,
            headers={"User-Agent": "Orange-model-catalog-updater", "Accept": "application/json"},
            timeout=60.0,
            follow_redirects=True,
        )
        response.raise_for_status()
        return response.content, _iso(datetime.now(UTC))
    path = Path(source).expanduser()
    raw = path.read_bytes()
    return raw, _iso(datetime.fromtimestamp(path.stat().st_mtime, UTC))


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def trim_model(model: dict[str, Any], provider_npm: str | None) -> dict[str, Any] | None:
    """Trimmed copy of one models.dev model entry, or ``None`` if Orange skips it."""
    if model.get("type") in SKIPPED_TYPES:
        return None
    out: dict[str, Any] = {}
    for key in MODEL_FIELDS:
        value = model.get(key)
        if value is not None:
            out[key] = value
    modalities = model.get("modalities")
    if isinstance(modalities, dict):
        out["modalities"] = {
            k: list(modalities.get(k) or []) for k in ("input", "output") if modalities.get(k) is not None
        }
    cost = model.get("cost")
    if isinstance(cost, dict):
        trimmed_cost = {k: _number(cost.get(k)) for k in COST_FIELDS}
        trimmed_cost = {k: v for k, v in trimmed_cost.items() if v is not None}
        if "input" in trimmed_cost or "output" in trimmed_cost:
            out["cost"] = trimmed_cost
    limit = model.get("limit")
    if isinstance(limit, dict):
        trimmed_limit = {k: _number(limit.get(k)) for k in LIMIT_FIELDS}
        out["limit"] = {k: v for k, v in trimmed_limit.items() if v is not None}
    override = model.get("provider")
    if isinstance(override, dict) and override.get("npm"):
        protocol = protocol_for_npm(override.get("npm"))
        if protocol != protocol_for_npm(provider_npm):
            out["protocol"] = protocol
    return out


def trim_catalog(
    api: dict[str, Any],
    *,
    providers: tuple[str, ...] = DEFAULT_PROVIDERS,
    entry_only: frozenset[str] = PROVIDER_ENTRY_ONLY,
) -> dict[str, dict[str, Any]]:
    """``{provider_id: trimmed provider}`` for the requested providers (missing ones are skipped)."""
    result: dict[str, dict[str, Any]] = {}
    for pid in providers:
        entry = api.get(pid)
        if not isinstance(entry, dict):
            print(f"warning: provider {pid!r} not in source", file=sys.stderr)
            continue
        npm = entry.get("npm")
        trimmed: dict[str, Any] = {
            "id": entry.get("id", pid),
            "name": entry.get("name", pid),
            "npm": npm,
            "api": entry.get("api"),
            "env": list(entry.get("env") or []),
            "doc": entry.get("doc"),
            "protocol": protocol_for_npm(npm),
            "model_list": pid not in entry_only,
            "models": {},
        }
        if pid not in entry_only:
            for mid in sorted(entry.get("models") or {}):
                model = trim_model(entry["models"][mid], npm)
                if model is not None:
                    model.setdefault("id", mid)
                    trimmed["models"][mid] = model
        result[pid] = trimmed
    return result


def build_snapshot(
    raw: bytes,
    *,
    source: str,
    retrieved_at: str,
    providers: tuple[str, ...] = DEFAULT_PROVIDERS,
) -> dict[str, Any]:
    """The complete ``models.json`` document for the models.dev bytes ``raw``."""
    api = json.loads(raw)
    if not isinstance(api, dict):
        raise ValueError("models.dev document must be a JSON object keyed by provider id")
    trimmed = trim_catalog(api, providers=providers)
    return {
        "snapshot": {
            "source": source,
            "retrieved_at": retrieved_at,
            "license": "MIT",
            "attribution": ATTRIBUTION,
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "generator": "scripts/update_model_catalog.py",
            "provider_count": len(trimmed),
            "model_count": sum(len(p["models"]) for p in trimmed.values()),
        },
        "providers": trimmed,
    }


def dumps(snapshot: dict[str, Any]) -> str:
    """Compact, deterministic JSON (one provider per line keeps diffs reviewable)."""
    head = json.dumps(snapshot["snapshot"], ensure_ascii=False, sort_keys=True, indent=1)
    lines = [
        f"  {json.dumps(pid)}: {json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(',', ':'))}"
        for pid, entry in snapshot["providers"].items()
    ]
    return (
        '{\n "snapshot": '
        + head.replace("\n", "\n ")
        + ',\n "providers": {\n'
        + ",\n".join(lines)
        + "\n }\n}\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("source", nargs="?", default=DEFAULT_SOURCE, help="models.dev api.json path or URL")
    parser.add_argument(
        "--out", type=Path, default=DEFAULT_OUT, help="output file (default: content/catalog/models.json)"
    )
    parser.add_argument("--retrieved-at", help="override the retrieval timestamp (ISO-8601, UTC)")
    parser.add_argument(
        "--source-label",
        help="value recorded as snapshot.source (default: the URL, or https://models.dev/api.json for files)",
    )
    parser.add_argument("--providers", nargs="*", help="models.dev provider ids (default: Orange's list)")
    args = parser.parse_args(argv)

    raw, retrieved_at = load_source(args.source)
    label = args.source_label or (args.source if args.source.startswith("http") else DEFAULT_SOURCE)
    snapshot = build_snapshot(
        raw,
        source=label,
        retrieved_at=args.retrieved_at or retrieved_at,
        providers=tuple(args.providers) if args.providers else DEFAULT_PROVIDERS,
    )
    text = dumps(snapshot)
    json.loads(text)  # self-check
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    meta = snapshot["snapshot"]
    print(
        f"wrote {args.out} ({len(text.encode('utf-8')) / 1024:.0f} KB): "
        f"{meta['provider_count']} providers, {meta['model_count']} models, retrieved_at {meta['retrieved_at']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
