"""scripts/update_model_catalog.py and the bundled content/catalog snapshot."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest
from orange_core.resources import catalog_root

REPO = Path(__file__).resolve().parents[4]
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "catalog" / "models.dev.api.subset.json"


@pytest.fixture(scope="module")
def script() -> ModuleType:
    path = REPO / "scripts" / "update_model_catalog.py"
    spec = importlib.util.spec_from_file_location("update_model_catalog", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["update_model_catalog"] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("npm", "protocol"),
    [
        ("@ai-sdk/openai", "openai-responses"),
        ("@ai-sdk/anthropic", "anthropic-messages"),
        ("@ai-sdk/google", "gemini"),
        ("@ai-sdk/openai-compatible", "openai-chat"),
        ("@openrouter/ai-sdk-provider", "openai-chat"),
        ("@ai-sdk/xai", "openai-chat"),
        (None, "openai-chat"),
    ],
)
def test_protocol_for_npm(script: ModuleType, npm: str | None, protocol: str) -> None:
    assert script.protocol_for_npm(npm) == protocol


def test_trim_model_keeps_only_brief_fields(script: ModuleType) -> None:
    raw = json.loads(FIXTURE.read_text())["anthropic"]["models"]["claude-opus-5-5"]
    out = script.trim_model(raw, "@ai-sdk/anthropic")
    assert out is not None
    assert set(out) <= {
        "id", "name", "family", "reasoning", "tool_call", "structured_output", "attachment",
        "temperature", "knowledge", "release_date", "last_updated", "modalities", "cost", "limit",
        "open_weights", "status", "type", "protocol",
    }  # fmt: skip
    assert out["cost"] == {"input": 4, "output": 20, "cache_read": 0.2, "cache_write": 5}
    assert out["limit"] == {"context": 1000000, "output": 128000}
    assert "experimental" not in out and "reasoning_options" not in out and "description" not in out
    assert "protocol" not in out  # same as provider


def test_trim_model_skips_non_text_types_and_records_protocol_override(script: ModuleType) -> None:
    assert script.trim_model({"id": "img", "type": "image"}, None) is None
    for kind in ("video", "speech", "transcription", "realtime"):
        assert script.trim_model({"id": "x", "type": kind}, None) is None
    kept = script.trim_model({"id": "e", "type": "embedding", "cost": {"input": 0.1}}, None)
    assert kept == {"id": "e", "type": "embedding", "cost": {"input": 0.1}}
    over = script.trim_model(
        {"id": "m", "provider": {"npm": "@ai-sdk/anthropic"}}, "@ai-sdk/openai-compatible"
    )
    assert over["protocol"] == "anthropic-messages"
    # cost without input/output and garbage numbers are dropped
    assert "cost" not in script.trim_model({"id": "m", "cost": {"cache_read": 1}}, None)
    assert script.trim_model({"id": "m", "limit": {"context": True, "output": 5}}, None)["limit"] == {
        "output": 5
    }


def test_build_snapshot_from_fixture(script: ModuleType) -> None:
    raw = FIXTURE.read_bytes()
    snap = script.build_snapshot(
        raw, source="https://models.dev/api.json", retrieved_at="2026-11-27T00:00:00Z"
    )
    meta = snap["snapshot"]
    assert meta["license"] == "MIT"
    assert "models.dev" in meta["attribution"]
    assert meta["retrieved_at"] == "2026-11-27T00:00:00Z"
    assert len(meta["source_sha256"]) == 64
    providers = snap["providers"]
    available = set(json.loads(raw))
    assert set(providers) == available & set(script.DEFAULT_PROVIDERS)
    assert meta["provider_count"] == len(providers)
    assert meta["model_count"] == sum(len(p["models"]) for p in providers.values())
    assert providers["anthropic"]["protocol"] == "anthropic-messages"
    assert providers["deepseek"]["api"] == "https://api.deepseek.com"


def test_entry_only_providers_have_no_models(script: ModuleType) -> None:
    api = {
        "openrouter": {
            "id": "openrouter",
            "npm": "@openrouter/ai-sdk-provider",
            "models": {"a/b": {"id": "a/b"}},
        }
    }
    out = script.trim_catalog(api, providers=("openrouter", "missing"))
    assert out["openrouter"]["models"] == {}
    assert out["openrouter"]["model_list"] is False
    assert "missing" not in out


def test_dumps_is_deterministic_json(script: ModuleType) -> None:
    raw = FIXTURE.read_bytes()
    a = script.dumps(script.build_snapshot(raw, source="s", retrieved_at="t"))
    b = script.dumps(script.build_snapshot(raw, source="s", retrieved_at="t"))
    assert a == b
    assert json.loads(a)["snapshot"]["source"] == "s"


def test_main_writes_output_file(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "models.json"
    rc = script.main([str(FIXTURE), "--out", str(out), "--retrieved-at", "2026-01-01T00:00:00Z"])
    assert rc == 0
    doc = json.loads(out.read_text())
    assert doc["snapshot"]["retrieved_at"] == "2026-01-01T00:00:00Z"
    assert doc["snapshot"]["source"] == "https://models.dev/api.json"
    assert "wrote" in capsys.readouterr().out


def test_load_source_from_url_uses_httpx(script: ModuleType) -> None:
    respx = pytest.importorskip("respx")
    import httpx

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://models.dev/api.json").mock(return_value=httpx.Response(200, content=b"{}"))
        raw, retrieved = script.load_source("https://models.dev/api.json")
    assert raw == b"{}"
    assert retrieved.endswith("Z")


# --- the bundled snapshot ---------------------------------------------------------------------------


def test_bundled_snapshot_is_small_and_attributed(script: ModuleType) -> None:
    path = catalog_root() / "models.json"
    assert path.stat().st_size < 600 * 1024
    doc = json.loads(path.read_text(encoding="utf-8"))
    meta = doc["snapshot"]
    assert meta["license"] == "MIT"
    assert meta["source"].startswith("https://models.dev")
    assert meta["retrieved_at"]
    for pid in (
        "openai", "anthropic", "google", "deepseek", "moonshotai", "moonshotai-cn", "alibaba",
        "alibaba-cn", "zhipuai", "zai", "minimax", "xai", "mistral", "openrouter", "lmstudio",
    ):  # fmt: skip
        assert pid in doc["providers"], pid
    assert doc["providers"]["openrouter"]["models"] == {}
    for pid, entry in doc["providers"].items():
        for mid, model in entry["models"].items():
            assert model["id"] == mid
            assert model.get("type") not in script.SKIPPED_TYPES
            if "cost" in model:
                assert set(model["cost"]) <= {"input", "output", "cache_read", "cache_write"}, pid


def test_notice_attributes_models_dev() -> None:
    text = (catalog_root() / "NOTICE.md").read_text(encoding="utf-8")
    assert "models.dev" in text and "MIT License" in text
    assert "Permission is hereby granted" in text
