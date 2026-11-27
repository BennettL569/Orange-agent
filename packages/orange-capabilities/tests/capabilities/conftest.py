"""Fixtures for the capability tests: real domain services on a temporary workspace, literature over
respx-mocked HTTP (``tests/fixtures/literature``), in-memory direction / job stand-ins
(:mod:`orange_capabilities.testing`)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from orange_capabilities import ToolServices
from orange_capabilities.testing import DirectionStub, JobStore, StartJobRecorder, tool_context
from orange_core.budget import BudgetService
from orange_core.config import patch_config
from orange_core.literature import LiteratureService
from orange_core.literature.testing import make_test_http
from orange_core.points import PointService
from orange_core.questions import QuestionService
from orange_core.runtime_api import ToolContext
from orange_core.venues.loader import VenueRegistry
from orange_core.workspace import Workspace

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "literature"
OA = "https://api.openalex.org/works"
CR = "https://api.crossref.org/works"
CVPR = "10.1109/CVPR.2016.90"
PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))


def _load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def load_fixture() -> Callable[[str], Any]:
    """``load_fixture(name)`` -> parsed JSON from ``tests/fixtures/literature``."""
    return _load


@pytest.fixture
def cvpr_message() -> dict[str, Any]:
    """Crossref ``/works/{doi}`` response for Deep Residual Learning (10.1109/CVPR.2016.90)."""
    items = _load("handmade.crossref.works.query_bibliographic.mixed.json")["message"]["items"]
    item = next(i for i in items if i["DOI"] == CVPR)
    return {"status": "ok", "message-type": "work", "message": item}


@pytest.fixture
def scores() -> Callable[[float], dict[str, Any]]:
    """``scores(value)`` -> valid pre-verification scores (3 judges, 3 families) for N, S, F, V, C."""

    def make(value: float) -> dict[str, Any]:
        return {
            d: {
                "value": value,
                "evidence": ["doi:10.1/x"],
                "judges": [{"model": m, "family": f, "value": value} for m, f in PANEL],
            }
            for d in "NSFVC"
        }

    return make


@pytest.fixture
def configure() -> Callable[[Workspace, dict[str, Any]], None]:
    def apply(ws: Workspace, patch: dict[str, Any]) -> None:
        ws.save_config(patch_config(ws.config, patch))

    return apply


@pytest.fixture
def ws(workspace: Workspace, configure: Callable[[Workspace, dict[str, Any]], None]) -> Workspace:
    configure(
        workspace,
        {
            "literature": {"sources": ["openalex", "crossref"]},
            "venues": {
                "systems": ["ccf"],
                "targets": [
                    {"id": "iclr", "priority": "primary"},
                    {"id": "tier/ccf-a-ai-ml-conf", "priority": "secondary"},
                    {"id": "made-up-venue", "priority": "fallback"},
                ],
            },
        },
    )
    return workspace


@pytest.fixture
def jobs(ws: Workspace) -> JobStore:
    return JobStore(ws.id)


@pytest.fixture
def start_job(jobs: JobStore) -> StartJobRecorder:
    return StartJobRecorder(jobs)


@pytest.fixture
def literature(ws: Workspace, tmp_path: Path) -> LiteratureService:
    return LiteratureService(make_test_http(tmp_path / "lit", max_retries=0), ws.config.literature)


@pytest.fixture
def direction_view() -> dict[str, Any]:
    return {
        "text": "Graph neural networks as surrogates for mesh-based PDE solvers.",
        "revision": 2,
        "kind": "detailed",
        "checklist": [{"item": "domain", "present": True, "value": "computational mechanics"}],
        "subdirections": [{"id": "S1", "title": "Mesh GNN", "summary": "x" * 2000, "selected": True}],
    }


@pytest.fixture
def services(
    ws: Workspace,
    literature: LiteratureService,
    jobs: JobStore,
    start_job: StartJobRecorder,
    direction_view: dict[str, Any],
) -> ToolServices:
    return ToolServices(
        workspace=ws,
        points=PointService(ws),
        questions=QuestionService(ws),
        venues=VenueRegistry.for_workspace(ws),
        budget=BudgetService(ws),
        literature=literature,
        kb=None,
        direction=DirectionStub(direction_view),
        jobs=jobs,
        start_job=start_job,
    )


@pytest.fixture
def ctx(services: ToolServices) -> ToolContext:
    return tool_context(services)


@pytest.fixture
def lit_mock() -> Iterator[respx.MockRouter]:
    """respx router answering OpenAlex / Crossref searches from the fixtures (other requests fail)."""
    with respx.mock(assert_all_called=False) as router:
        router.get(OA).mock(return_value=httpx.Response(200, json=_load("openalex.works.search.nokey.json")))
        router.get(CR).mock(
            return_value=httpx.Response(200, json=_load("crossref.works.query_bibliographic.polite.json"))
        )
        yield router
