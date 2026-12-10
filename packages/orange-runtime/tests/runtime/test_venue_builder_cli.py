"""``orange-venue-builder`` command line (plan §5.21): drafts and refreshes into an output folder, never
into the built-in profiles; OpenAlex and pages are mocked (no network)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import yaml
from orange_core.resources import content_root
from orange_core.testing import FakeRuntime
from orange_core.venues.schema import VenueProfile
from orange_runtime.venue_builder import build_parser, main, run

FIXTURES = Path(__file__).resolve().parents[3] / "orange-core" / "tests" / "fixtures" / "literature"
OA = "https://api.openalex.org"
TODAY = date(2026, 12, 4)
GUIDE = "https://journal.example.org/guide"


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _mock_openalex(router: respx.MockRouter) -> None:
    source = {**_fixture("openalex.source.issn.jcp.json"), "host_organization_name": "Elsevier BV"}
    router.get(f"{OA}/sources/issn:0021-9991").mock(return_value=httpx.Response(200, json=source))
    router.get(f"{OA}/sources/S148709879").mock(return_value=httpx.Response(200, json=source))

    def works(request: httpx.Request) -> httpx.Response:
        if "group_by" in request.url.params:
            return httpx.Response(200, json=_fixture("openalex.works.group_by_primary_topic.jcp.json"))
        return httpx.Response(200, json=_fixture("openalex.works.source_most_cited.jcp.json"))

    router.get(f"{OA}/works").mock(side_effect=works)


async def _run(argv: list[str], **kw: Any) -> tuple[int, list[str], list[str]]:
    out: list[str] = []
    err: list[str] = []
    code = await run(build_parser().parse_args(argv), today=TODAY, out=out.append, err=err.append, **kw)
    return code, out, err


@respx.mock
async def test_draft_without_llm(tmp_path: Path) -> None:
    _mock_openalex(respx.mock)
    out_dir = tmp_path / "drafts"
    code, out, err = await _run(
        [
            "draft",
            "--id",
            "venue/jcp-new",
            "--issn",
            "0021-9991",
            "--type",
            "journal",
            "--no-llm",
            "--out",
            str(out_dir),
        ]
    )
    assert code == 0, err
    profile = VenueProfile.model_validate(
        yaml.safe_load((out_dir / "jcp-new.yaml").read_text(encoding="utf-8"))
    )
    assert (
        profile.id == "venue/jcp-new" and profile.openalex_id == "S148709879" and len(profile.exemplars) == 5
    )
    assert (out_dir / "jcp-new.review.md").exists()
    assert any("Drafted venue/jcp-new" in line for line in out)
    assert not any("LLM use" in line for line in out)  # no runtime, no usage line


@respx.mock
async def test_draft_with_llm_reads_pages(tmp_path: Path) -> None:
    _mock_openalex(respx.mock)
    respx.get(GUIDE).mock(
        return_value=httpx.Response(
            200, text="<p>Manuscripts must be written in English.</p>", headers={"content-type": "text/html"}
        )
    )
    runtime = FakeRuntime(
        {
            "venue_assessor": {
                "languages": [{"value": "English", "evidence": "Manuscripts must be written in English."}]
            }
        }
    )
    code, out, err = await _run(
        ["draft", "--id", "venue/jcp-new", "--issn", "0021-9991", "--guide", GUIDE, "--model", "openai:gpt-5",
         "--out", str(tmp_path / "d")],
        runtime=runtime,
    )  # fmt: skip
    assert code == 0, err
    profile = VenueProfile.model_validate(
        yaml.safe_load((tmp_path / "d" / "jcp-new.yaml").read_text(encoding="utf-8"))
    )
    assert profile.languages == ["en"] and profile.field_provenance["languages"].source_url == GUIDE
    assert len(runtime.calls) == 1 and any("LLM use" in line for line in out)


@respx.mock
async def test_refresh_auto_only_writes_a_draft_and_leaves_the_file(tmp_path: Path) -> None:
    _mock_openalex(respx.mock)
    src = tmp_path / "jcp.yaml"
    # the built-in profile as it was before its auto fields were first drafted
    data = yaml.safe_load((content_root() / "kb-venues" / "venues" / "jcp.yaml").read_text(encoding="utf-8"))
    data.pop("openalex_id", None)
    data["exemplars"] = []
    data["scope"].pop("topic_distribution", None)
    data["profile_version"] = "2026.11.0"
    for name in ("openalex_id", "scope.topic_distribution", "exemplars"):
        data["field_provenance"].pop(name, None)
    src.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    before = src.read_bytes()
    code, out, err = await _run(
        ["refresh", str(src), "--auto-only", "--no-llm", "--out", str(tmp_path / "out")]
    )
    assert code == 0, err
    assert src.read_bytes() == before
    refreshed = yaml.safe_load((tmp_path / "out" / "jcp.yaml").read_text(encoding="utf-8"))
    assert refreshed["openalex_id"] == "S148709879" and refreshed["profile_version"] == "2026.12.0"
    assert any("Refreshed venue/jcp" in line for line in out)


async def test_refuses_the_built_in_folder_and_bad_input(tmp_path: Path) -> None:
    target = content_root() / "kb-venues" / "venues"
    bad = tmp_path / "bad.yaml"
    bad.write_text("id: nope\n", encoding="utf-8")
    code, _, err = await _run(["refresh", str(bad), "--auto-only", "--no-llm", "--out", str(tmp_path)])
    assert code == 1 and "not a valid venue profile" in err[0]
    code, _, err = await _run(["refresh", "--no-llm", "--out", str(tmp_path)])
    assert code == 2 and "--all" in err[0]
    with respx.mock:
        _mock_openalex(respx.mock)
        code, _, err = await _run(
            ["draft", "--id", "venue/x", "--issn", "0021-9991", "--no-llm", "--out", str(target)]
        )
    assert code == 2 and "Refused to write" in err[0]
    assert not (target / "x.yaml").exists()


@respx.mock
async def test_ambiguous_name_lists_candidates(tmp_path: Path) -> None:
    respx.get(f"{OA}/sources").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {"id": "https://openalex.org/S1", "display_name": "Physics Letters"},
                    {"id": "https://openalex.org/S2", "display_name": "Physics letters"},
                ]
            },
        )
    )
    code, _, err = await _run(
        ["draft", "--id", "venue/pl", "--name", "Physics Letters", "--no-llm", "--out", str(tmp_path)]
    )
    assert code == 2 and any("S2" in line for line in err)


async def test_no_model_is_a_usage_error(tmp_path: Path) -> None:
    code, _, err = await _run(["draft", "--id", "venue/x", "--issn", "0021-9991", "--out", str(tmp_path)])
    assert code == 2 and "--no-llm" in err[0]


def test_main_help() -> None:
    with pytest.raises(SystemExit) as info:
        main(["--help"])
    assert info.value.code == 0


def test_help_follows_the_locale(capsys: pytest.CaptureFixture[str]) -> None:
    zh = build_parser("zh-CN")
    assert "供人工审核" in zh.format_help()  # the description
    with pytest.raises(SystemExit) as info:
        main(["draft", "--locale", "zh-CN", "--help"])
    assert info.value.code == 0
    text = capsys.readouterr().out
    assert "画像 id，格式 venue/<slug>" in text and "只用 OpenAlex 数据" in text
    assert "profile id" not in text
    with pytest.raises(SystemExit):
        main(["refresh", "--locale=en", "--help"])
    assert "only the auto-generated fields" in capsys.readouterr().out


def test_help_locale() -> None:
    from types import SimpleNamespace

    from orange_runtime.venue_builder import help_locale

    app = SimpleNamespace(locale=SimpleNamespace(ui_locale="zh-CN"))
    assert help_locale(["draft", "--locale", "en"], app) == "en"
    assert help_locale(["draft", "--locale=zh"], app) == "zh-CN"
    assert help_locale(["draft"], app) == "zh-CN"  # the app's UI language
    assert help_locale(["draft"], SimpleNamespace()) == "en"  # an unreadable config: English
