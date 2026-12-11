"""Event payload models and their registry (ARCHITECTURE.md §4, work package p15a-schemas gap A).

* completeness: every reducer-handled type and every declared event-type constant has a model;
* the frozen v0.1.0 sample validates against the models AND the exported JSON Schemas;
* strict append mode (``ORANGE_STRICT_EVENT_PAYLOADS``).
"""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from orange_core.events import WILDCARD, NewEvent, load_all_slices, registered_slices
from orange_core.events.envelope import EVENT_TYPE_RE, Actor
from orange_core.events.payloads import (
    EventPayloadError,
    check_payload,
    payload_model,
    register_payload,
    registered_payloads,
)
from orange_core.events.registry_modules import FOUNDATION_MODULE, SLICE_MODULES
from orange_core.events.store import EventStore
from referencing import Registry, Resource

REPO_ROOT = Path(__file__).resolve().parents[4]
SCHEMAS = REPO_ROOT / "schemas" / "events"
SAMPLE = (
    REPO_ROOT / "packages/orange-core/tests/fixtures/workspaces/v0.1.0/workspace/.orange/events/2026-12.jsonl"
)
_CONSTANT = re.compile(r"^[A-Z][A-Z0-9_]*$")


@pytest.fixture(autouse=True)
def _slices() -> None:
    load_all_slices()


def _reducer_types() -> set[str]:
    types: set[str] = set()
    for spec in registered_slices().values():
        types.update(t for t in spec.reducers if t != WILDCARD)
    return types


def _constant_types() -> set[str]:
    types: set[str] = set()
    for mod in [FOUNDATION_MODULE, *SLICE_MODULES]:
        module = importlib.import_module(mod)
        for name, value in vars(module).items():
            if _CONSTANT.match(name) and isinstance(value, str) and EVENT_TYPE_RE.match(value):
                types.add(value)
    return types


def test_every_reducer_type_has_a_payload_model() -> None:
    missing = _reducer_types() - set(registered_payloads())
    assert missing == set()


def test_every_declared_constant_has_a_payload_model() -> None:
    missing = _constant_types() - set(registered_payloads())
    assert missing == set()


def test_registered_types_match_the_event_type_pattern() -> None:
    assert all(EVENT_TYPE_RE.match(t) for t in registered_payloads())


def test_registering_a_different_model_for_a_type_raises() -> None:
    from pydantic import BaseModel

    class Other(BaseModel):
        pass

    model = payload_model("point.created")
    assert model is not None
    register_payload("point.created", model)  # same model: no-op
    with pytest.raises(EventPayloadError):
        register_payload("point.created", Other)


def test_check_payload_names_the_type_and_errors() -> None:
    with pytest.raises(EventPayloadError) as exc:
        check_payload("point.flagged", {"flag": "stale"})  # missing required "value"
    assert exc.value.event_type == "point.flagged"
    assert "value" in str(exc.value)


def test_check_payload_ignores_unknown_types() -> None:
    check_payload("not.a.registered.type", {"anything": 1})


def _sample_events() -> list[dict]:
    return [json.loads(line) for line in SAMPLE.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_sample_events_validate_against_the_models() -> None:
    for event in _sample_events():
        check_payload(event["type"], event.get("data", {}))


def _schema_registry() -> Registry:
    resources = []
    for path in sorted(SCHEMAS.glob("*.schema.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        resources.append((doc["$id"], Resource.from_contents(doc)))
    return Registry().with_resources(resources)


def test_sample_events_validate_against_the_exported_schemas() -> None:
    registry = _schema_registry()
    for event in _sample_events():
        path = SCHEMAS / f"{event['type']}.schema.json"
        assert path.is_file(), f"no exported schema for {event['type']}"
        schema = json.loads(path.read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema, registry=registry)
        errors = list(validator.iter_errors(event))
        assert errors == [], f"{event['type']} seq {event.get('seq')}: {errors[:1]}"


def test_exported_envelope_schema_is_valid() -> None:
    schema = json.loads((SCHEMAS / "envelope.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)


def test_strict_append_raises_on_a_wrong_payload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORANGE_STRICT_EVENT_PAYLOADS", "1")
    store = EventStore(tmp_path / "events")
    with pytest.raises(EventPayloadError):
        store.append([NewEvent(type="point.flagged", actor=Actor.user(), data={"flag": "stale"})])
    assert store.last_seq == 0  # nothing written


def test_strict_append_passes_on_a_correct_payload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORANGE_STRICT_EVENT_PAYLOADS", "1")
    store = EventStore(tmp_path / "events")
    written = store.append(
        [
            NewEvent(
                type="point.flagged",
                actor=Actor.user(),
                subject="P0001",
                data={"flag": "stale", "value": True},
            )
        ]
    )
    assert len(written) == 1
    assert store.last_seq == 1


def test_strict_append_is_off_without_the_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORANGE_STRICT_EVENT_PAYLOADS", raising=False)
    store = EventStore(tmp_path / "events")
    store.append([NewEvent(type="point.flagged", actor=Actor.user(), data={"flag": "stale"})])
    assert store.last_seq == 1
