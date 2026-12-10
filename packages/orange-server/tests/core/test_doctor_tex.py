"""The doctor's TeX checks (plan D10): which engine a paper build would use, a warning with a hint
when none can build, biber that does not start, Tectonic refused. Reports are built by hand here (the
probes themselves are tested in ``orange-core/tests/papers/test_tex_engines.py``)."""

from __future__ import annotations

from typing import Any

import pytest
from orange_server.routes import doctor


def _report(
    *,
    texlive: bool = False,
    biber: str = "missing",
    docker: bool = False,
    daemon: bool = False,
    image: bool = False,
    tectonic: bool = False,
) -> dict[str, Any]:
    programs = {"pdflatex": "/tl/pdflatex", "xelatex": "/tl/xelatex"} if texlive else {}
    if biber != "missing":
        programs["biber"] = "/tl/biber"
    auto: dict[str, str | None] = {}
    for program in ("pdflatex", "xelatex"):
        auto[program] = "texlive" if texlive else "docker" if image else "tectonic" if tectonic else None
    return {
        "engines": [
            {"kind": "texlive", "available": texlive, "version": "pdfTeX (TeX Live 2026)" if texlive else None,
             "programs": programs, "biber": biber, "bin_dir": "/tl" if texlive else None},
            {"kind": "docker", "available": image, "docker": "/usr/bin/docker" if docker else None,
             "daemon": daemon, "image": "texlive/texlive:TL2025-historic", "image_present": image,
             "image_digest": "texlive/texlive@sha256:abc" if image else None},
            {"kind": "tectonic", "available": tectonic, "path": "/opt/tectonic" if tectonic else None,
             "version": None, "builds_refused": True, "reason": "inputs_unverified"},
        ],
        "auto": auto,
        "usable": [p for p, k in auto.items() if k in ("texlive", "docker")],
    }  # fmt: skip


def _checks(report: dict[str, Any], locale: str = "en") -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in doctor.tex_checks(locale, report)}


def test_texlive_builds() -> None:
    checks = _checks(_report(texlive=True, biber="works"))
    assert set(checks) == {"tex"}
    tex = checks["tex"]
    assert tex["status"] == "info" and tex["code"] == "doctor.tex_texlive"
    assert "TeX Live 2026" in tex["message"] and "pdflatex, xelatex" in tex["message"]
    assert tex["details"]["auto"] == {"pdflatex": "texlive", "xelatex": "texlive"}
    assert [e["kind"] for e in tex["details"]["engines"]] == ["texlive", "docker", "tectonic"]


def test_biber_that_does_not_start_and_tectonic_are_mentioned() -> None:
    checks = _checks(_report(texlive=True, biber="broken", tectonic=True))
    assert checks["tex"]["status"] == "info"
    assert (
        checks["tex_biber"]["status"] == "info" and checks["tex_biber"]["code"] == "doctor.tex_biber_broken"
    )
    assert "gbt7714" in checks["tex_biber"]["message"]
    assert checks["tex_tectonic"]["code"] == "doctor.tex_tectonic_refused"
    zh = _checks(_report(texlive=True, biber="broken"), "zh-CN")
    assert "biber" in zh["tex_biber"]["message"] and "gbt7714" in zh["tex_biber"]["message"]


def test_docker_image_builds() -> None:
    tex = _checks(_report(docker=True, daemon=True, image=True))["tex"]
    assert tex["status"] == "info" and tex["code"] == "doctor.tex_docker"
    assert "texlive/texlive@sha256:abc" in tex["message"]


@pytest.mark.parametrize(
    ("report", "code", "hint"),
    [
        (_report(), "doctor.tex_missing", "orange component install texlive"),
        (_report(docker=True), "doctor.tex_missing", "TeX Live 2026"),  # docker installed, daemon off
        (
            _report(docker=True, daemon=True),
            "doctor.tex_docker_image_missing",
            "orange component install texlive",
        ),
        (_report(tectonic=True), "doctor.tex_tectonic_only", "/opt/tectonic"),
    ],
)
def test_no_engine_that_builds_is_a_warning_with_a_hint(report: dict[str, Any], code: str, hint: str) -> None:
    checks = _checks(report)
    assert checks["tex"]["status"] == "warn" and checks["tex"]["code"] == code
    assert hint in checks["tex"]["message"]
    zh = _checks(report, "zh-CN")["tex"]["message"]
    assert zh != checks["tex"]["message"] and "TeX" in zh
    assert "tex_tectonic" not in checks  # the warning itself says it (only Tectonic) or there is none


def test_the_report_is_reused_for_a_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.engine as engine_mod

    calls: list[int] = []

    def fake_report(which: Any = None) -> dict[str, Any]:
        calls.append(1)
        return _report(texlive=True)

    monkeypatch.setattr(engine_mod, "engine_report", fake_report)
    monkeypatch.setattr(doctor, "_tex_report_cache", None)
    now = [1000.0]
    monkeypatch.setattr(doctor.time, "monotonic", lambda: now[0])
    assert doctor.tex_report() == doctor.tex_report() and len(calls) == 1
    now[0] += doctor.TEX_REPORT_TTL_S + 1
    doctor.tex_report()
    assert len(calls) == 2


def test_doctor_route_carries_the_tex_report(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        doctor, "_tex_report_cache", (doctor.time.monotonic(), _report(docker=True, daemon=True))
    )
    checks = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}
    assert checks["tex"]["status"] == "warn" and checks["tex"]["code"] == "doctor.tex_docker_image_missing"
    assert checks["tex"]["details"]["engines"][1]["daemon"] is True
