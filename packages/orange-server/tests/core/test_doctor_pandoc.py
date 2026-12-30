"""Pandoc diagnostics for the optional Word export."""

from __future__ import annotations

from typing import Any

import pytest
from orange_server.routes import doctor


@pytest.mark.parametrize(
    ("report", "status", "code"),
    [
        ({"available": True, "version": "3.9.0.2", "path": "/usr/local/bin/pandoc", "figure_converter": "pdftocairo"}, "info", "doctor.pandoc_ok"),
        ({"available": False, "reason": "missing", "minimum": "3.1"}, "info", "doctor.pandoc_missing"),
        ({"available": False, "reason": "too_old", "version": "3.0", "minimum": "3.1"}, "warn", "doctor.pandoc_too_old"),
        ({"available": False, "reason": "no_lua", "version": "3.1.3", "minimum": "3.1"}, "warn", "doctor.pandoc_no_lua"),
    ],
)
def test_pandoc_states(report: dict[str, Any], status: str, code: str) -> None:
    check = doctor.pandoc_checks("en", report)[0]
    assert check["id"] == "pandoc"
    assert check["status"] == status
    assert check["code"] == code
    assert check["message_key"] == "errors." + code
    if code == "doctor.pandoc_missing":
        assert "brew install pandoc" in check["message"]
        assert "winget install --id JohnMacFarlane.Pandoc" in check["message"]
    if code == "doctor.pandoc_ok":
        assert "3.9.0.2" in check["message"]
        assert "pdftocairo" in check["message"]


def test_pandoc_messages_are_localized() -> None:
    check = doctor.pandoc_checks("zh-CN", {"available": False, "reason": "missing", "minimum": "3.1"})[0]
    assert "没有找到 pandoc" in check["message"]
    assert "Word 导出是可选功能" in check["message"]


def test_doctor_route_includes_pandoc(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.word as word_mod

    monkeypatch.setattr(word_mod, "pandoc_report", lambda: {"available": True, "version": "3.9", "path": "/fake/pandoc", "figure_converter": None})
    checks = {check["id"]: check for check in api.get("/api/doctor").json()["checks"]}
    assert checks["pandoc"]["code"] == "doctor.pandoc_ok"
    assert checks["pandoc"]["details"]["figure_converter"] == "-"
