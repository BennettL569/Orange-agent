"""Zero-telemetry checks for LanceDB (plan §5.18) and import hygiene of the kb package."""

from __future__ import annotations

import importlib.util
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from orange_core.kb.model import KbLayer
from orange_core.kb.retriever import LanceRetriever, SourceFile, import_lancedb

TELEMETRY_MODULES = ("posthog", "sentry_sdk", "opentelemetry", "segment", "mixpanel", "scarf")


def test_installed_lancedb_has_no_usage_telemetry_module() -> None:
    lancedb = import_lancedb()
    assert lancedb.__version__.startswith("0.")
    # Early LanceDB releases shipped PostHog diagnostics here; a re-introduction must fail this test.
    for legacy in ("lancedb.utils.events", "lancedb.utils.config", "lancedb.utils.general"):
        try:
            spec = importlib.util.find_spec(legacy)
        except ModuleNotFoundError:
            spec = None
        assert spec is None, f"{legacy} exists again: check it for telemetry and disable it"
    pkg_dir = Path(lancedb.__file__).parent
    for py in pkg_dir.rglob("*.py"):
        text = py.read_text(encoding="utf-8", errors="replace").lower()
        assert "posthog" not in text, py
        assert "telemetry.lancedb" not in text, py


def test_lancedb_log_level_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LANCEDB_LOG", raising=False)
    import_lancedb()
    assert os.environ["LANCEDB_LOG"] == "error"
    monkeypatch.setenv("LANCEDB_LOG", "debug")
    import_lancedb()
    assert os.environ["LANCEDB_LOG"] == "debug"  # the user's choice wins


async def test_index_and_search_make_no_python_network_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[Any] = []
    # Other tests in the same process (e.g. pydantic_ai) may already have imported telemetry
    # packages; only modules imported *by this test* count.
    preloaded = set(sys.modules)

    def deny(*args: Any, **kwargs: Any) -> Any:
        attempts.append(args)
        raise OSError("network disabled in test")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    root = tmp_path / "src"
    root.mkdir()
    (root / "a.md").write_text("# T\n\nhello offline world 你好世界", encoding="utf-8")
    r = LanceRetriever(tmp_path / "db", KbLayer.USER, root)
    import hashlib

    sha = hashlib.sha256((root / "a.md").read_bytes()).hexdigest()
    await r.sync([SourceFile(relpath="a.md", path=root / "a.md", content_sha256=sha)])
    assert (await r.search("世界", 1))[0].doc_id == "user:a.md"
    assert attempts == []
    for name in TELEMETRY_MODULES:
        assert name in preloaded or name not in sys.modules, f"{name} was imported"


def test_slice_import_does_not_load_lancedb() -> None:
    code = (
        "import sys, orange_core.kb.events, orange_core.kb;"
        "import orange_core.skills;"
        "print(sorted(m for m in ('lancedb', 'pyarrow', 'pypdf') if m in sys.modules))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=120
    )
    assert out.stdout.strip() == "[]"
