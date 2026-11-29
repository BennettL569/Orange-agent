"""Record / replay transports of the literature traffic."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from orange_evals.httpfixtures import (
    TRANSPORT_ERROR,
    Exchange,
    FixtureMiss,
    FixtureStore,
    RecordingTransport,
    RecordMissingTransport,
    ReplayTransport,
    request_key,
    sanitize_body,
)


def test_request_key_sorts_params_and_drops_secrets() -> None:
    a = request_key("get", "https://api.example.org/works?b=2&a=1&mailto=me%40x.org&api_key=SECRET")
    b = request_key("GET", httpx.URL("https://api.example.org/works", params={"a": "1", "b": "2"}))
    assert a == b == "GET https://api.example.org/works?a=1&b=2"
    assert "SECRET" not in a and "mailto" not in a


def test_sanitize_strips_abstracts_and_references() -> None:
    body = {
        "message": {"title": ["T"], "abstract": "<jats:p>secret</jats:p>", "reference": [{"key": "r1"}]},
        "results": [{"id": "W1", "abstract_inverted_index": {"word": [0]}}],
    }
    out = json.loads(sanitize_body(json.dumps(body).encode(), "application/json"))
    assert out == {"message": {"title": ["T"]}, "results": [{"id": "W1", "abstract_inverted_index": None}]}
    atom = b"<feed><entry><title>X</title><summary>long abstract</summary></entry></feed>"
    assert (
        sanitize_body(atom, "application/atom+xml")
        == b"<feed><entry><title>X</title><summary></summary></entry></feed>"
    )
    assert sanitize_body(b"not json", "application/json") == b"not json"


async def test_record_then_replay_round_trip(tmp_path: Path) -> None:
    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/missing":
            return httpx.Response(404, text="Resource not found.", headers={"content-type": "text/plain"})
        if request.url.path == "/busy":
            return httpx.Response(429, json={"error": "slow down"})
        if request.url.path == "/slow":
            raise httpx.ReadTimeout("timed out", request=request)
        if request.url.path == "/wall":
            return httpx.Response(
                202,
                text="<html>Making sure you're not a bot! anubis</html>",
                headers={"content-type": "text/html"},
            )
        return httpx.Response(200, json={"ok": True, "abstract": "x", "q": request.url.params.get("q")})

    path = tmp_path / "fx.jsonl"
    store = FixtureStore(path=path)
    rec = RecordingTransport(store, inner=httpx.MockTransport(upstream))
    async with httpx.AsyncClient(transport=rec) as client:
        r = await client.get("https://api.example.org/works", params={"q": "neural", "mailto": "a@b.c"})
        assert r.json() == {"ok": True, "q": "neural"}  # the live run already sees the sanitised body
        assert (await client.get("https://api.example.org/missing")).status_code == 404
        assert (await client.get("https://api.example.org/busy")).status_code == 429
        wall = await client.get("https://api.example.org/wall")
        assert wall.status_code == 202 and "anubis" in wall.text and "bot!" not in wall.text
        with pytest.raises(httpx.ReadTimeout):
            await client.get("https://api.example.org/slow")
    store.save(header={"set": "t"})
    # every outcome is recorded (errors too): a replay fails where the live run failed
    assert len(store.exchanges) == 5

    replay_store = FixtureStore.load(path)
    assert replay_store.header["set"] == "t" and replay_store.header["record"] == "header"
    replay = ReplayTransport(replay_store)
    async with httpx.AsyncClient(transport=replay) as client:
        r = await client.get("https://api.example.org/works", params={"q": "neural"})
        assert r.status_code == 200 and r.json() == {"ok": True, "q": "neural"}
        assert (await client.get("https://api.example.org/missing")).text == "Resource not found."
        assert (await client.get("https://api.example.org/busy")).status_code == 429
        assert "anubis" in (await client.get("https://api.example.org/wall")).text
        with pytest.raises(httpx.ReadTimeout):
            await client.get("https://api.example.org/slow")
        with pytest.raises(FixtureMiss):
            await client.get("https://api.example.org/works", params={"q": "other"})
    assert replay.misses == ["GET https://api.example.org/works?q=other"]


def test_exchange_binary_body_round_trip() -> None:
    ex = Exchange(
        key="GET https://x/y", status=200, content_type="application/octet-stream", content=b"\xff\x00"
    )
    data = ex.to_json()
    assert "body_b64" in data and Exchange.from_json(data).content == b"\xff\x00"


async def test_synthetic_exchanges_are_flagged_and_counted_on_replay(tmp_path: Path) -> None:
    store = FixtureStore(path=tmp_path / "fx.jsonl")
    store.add(Exchange("GET https://x.org/a", 200, "application/json", b"{}"))
    store.add(Exchange("GET https://x.org/b", 0, TRANSPORT_ERROR, b"written by hand", synthetic=True))
    store.save(header={"set": "t"})
    loaded = FixtureStore.load(store.path)
    assert loaded.synthetic_keys == ["GET https://x.org/b"]
    replay = ReplayTransport(loaded)
    async with httpx.AsyncClient(transport=replay) as client:
        await client.get("https://x.org/a")
        with pytest.raises(httpx.ReadTimeout):
            await client.get("https://x.org/b")
    assert replay.synthetic_served == ["GET https://x.org/b"]


async def test_record_missing_serves_the_fixture_and_records_only_new_requests(tmp_path: Path) -> None:
    store = FixtureStore(path=tmp_path / "fx.jsonl")
    store.add(Exchange("GET https://x.org/known", 200, "application/json", b'{"old": true}'))
    store.add(Exchange("GET https://x.org/slow", 0, TRANSPORT_ERROR, b"ReadTimeout"))
    seen: list[str] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json={"new": True, "abstract": "x"})

    rec = RecordMissingTransport(store, inner=httpx.MockTransport(upstream))
    async with httpx.AsyncClient(transport=rec) as client:
        assert (await client.get("https://x.org/known")).json() == {"old": True}
        with pytest.raises(httpx.ReadTimeout):  # a recorded failure fails again, without going live
            await client.get("https://x.org/slow")
        assert (await client.get("https://x.org/new")).json() == {"new": True}  # sanitised
    assert seen == ["/new"] and rec.recorded == ["GET https://x.org/new"]
    assert set(store.exchanges) == {
        "GET https://x.org/known",
        "GET https://x.org/slow",
        "GET https://x.org/new",
    }


async def test_record_missing_does_not_add_a_429(tmp_path: Path) -> None:
    """A rate-limit answer is no answer: passed on, never added (the next run asks again)."""
    store = FixtureStore(path=tmp_path / "fx.jsonl")
    rec = RecordMissingTransport(
        store, inner=httpx.MockTransport(lambda r: httpx.Response(429, json={"error": "Rate limit exceeded"}))
    )
    async with httpx.AsyncClient(transport=rec) as client:
        assert (await client.get("https://api.openalex.org/works?filter=cites:W1")).status_code == 429
    assert store.exchanges == {} and rec.recorded == []


async def test_record_missing_serves_metered_requests_the_fixture_holds_whatever_the_budget(tmp_path: Path) -> None:
    """The local credit gate runs before the transport: under ``--record-missing`` it must not refuse
    a search the fixture answers once live calls have used the budget up (2026-11-29: it did, and the
    later items of a run were recorded without their OpenAlex searches)."""
    from orange_evals.literature import open_literature

    fixtures = tmp_path / "fixtures"
    store = FixtureStore(path=fixtures / "novelty-prior.keywords_only.jsonl", header={"set": "novelty-prior"})
    lit = open_literature("novelty-prior", "record-missing", scratch=tmp_path / "s", fixtures_dir=fixtures)
    url = "https://api.openalex.org/works"
    params = {"search.title_and_abstract": "kelp radar", "per_page": 5, "select": "id"}
    key = request_key("GET", httpx.URL(url, params=params))
    store.add(Exchange(key, 200, "application/json", b'{"meta": {"count": 0}, "results": []}'))
    store.save()
    await lit.aclose()
    lit = open_literature("novelty-prior", "record-missing", scratch=tmp_path / "s", fixtures_dir=fixtures)
    lit.http.usage.mark_exhausted(account="anonymous")
    resp = await lit.http.request("openalex", url, params=params, expected_credits=10)
    assert resp.status == 200
    await lit.aclose()


# --- the committed fixtures follow the provenance rules (evals/README.md) -----------------

_FIXTURE_FILES = sorted((Path(__file__).resolve().parent.parent / "fixtures" / "http").glob("*.jsonl"))


def _walk(node: object) -> list[tuple[str, object]]:
    found: list[tuple[str, object]] = []
    if isinstance(node, dict):
        for k, v in node.items():
            found.append((k, v))
            found.extend(_walk(v))
    elif isinstance(node, list):
        for v in node:
            found.extend(_walk(v))
    return found


@pytest.mark.parametrize("path", _FIXTURE_FILES, ids=[p.name for p in _FIXTURE_FILES])
def test_recorded_fixtures_carry_no_abstracts_and_no_contact_data(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0])
    assert header["record"] == "header" and header["set"] and header["privacy"]
    for n, line in enumerate(lines[1:], start=2):
        ex = json.loads(line)
        assert ex["record"] == "exchange", f"{path.name}:{n}"
        key = ex["key"]
        assert "mailto=" not in key and "api_key=" not in key and "email=" not in key, f"{path.name}:{n}"
        body = ex.get("body", "")
        if "json" in ex.get("content_type", ""):
            for k, v in _walk(json.loads(body)):
                assert k not in ("abstract", "reference"), f"{path.name}:{n}: {k} kept"
                if k == "abstract_inverted_index":
                    assert v is None, f"{path.name}:{n}: abstract_inverted_index kept"
        elif "xml" in ex.get("content_type", ""):
            assert all(
                s.split(">", 1)[1].startswith("</summary") for s in body.split("<summary")[1:] if ">" in s
            ), f"{path.name}:{n}: arXiv <summary> kept"


@pytest.mark.parametrize("path", _FIXTURE_FILES, ids=[p.name for p in _FIXTURE_FILES])
def test_committed_fixtures_are_recordings(path: Path) -> None:
    """A replay must answer what the services answered: hand-written exchanges are flagged
    (``"synthetic": true``) and listed here; the committed v0 fixtures have none (re-record instead)."""
    store = FixtureStore.load(path)
    unflagged = [
        k for k, ex in store.exchanges.items() if not ex.synthetic and b"added after recording" in ex.content
    ]
    assert not unflagged, f"{path.name}: hand-written exchanges without 'synthetic': {unflagged[:3]}"
    assert store.synthetic_keys == [], (
        f"{path.name}: synthetic exchanges (re-record the set): {store.synthetic_keys}"
    )


@pytest.mark.parametrize("path", _FIXTURE_FILES, ids=[p.name for p in _FIXTURE_FILES])
def test_declared_unrecorded_requests_are_really_missing(path: Path) -> None:
    """``not_recorded`` (key → why) lists requests a fixture could not record; each must name a reason
    and be absent from the exchanges (a recorded one would make the declaration stale)."""
    store = FixtureStore.load(path)
    declared = store.header.get("not_recorded") or {}
    assert isinstance(declared, dict)
    for key, why in declared.items():
        assert key not in store.exchanges, f"{path.name}: declared unrecorded but present: {key}"
        assert str(why).strip(), f"{path.name}: no reason for {key}"


async def test_record_missing_fetches_declared_requests_and_clears_the_declaration(tmp_path: Path) -> None:
    from orange_evals.literature import open_literature

    fixtures = tmp_path / "fixtures"
    path = fixtures / "novelty-fresh.keywords_only.jsonl"
    wanted = "https://api.openalex.org/works?filter=cites:W1,cites:W2"
    key = request_key("GET", wanted)
    FixtureStore(path=path, header={"set": "novelty-fresh", "not_recorded": {key: "credits", "GET https://x.org/b": "later"}}).save()
    lit = open_literature("novelty-fresh", "record-missing", scratch=tmp_path / "s", fixtures_dir=fixtures)
    assert isinstance(lit.transport, RecordMissingTransport)
    lit.transport.inner = httpx.MockTransport(lambda r: httpx.Response(200, json={"results": []}))
    await lit.client.get(wanted)
    await lit.aclose()
    header = FixtureStore.load(path).header
    assert header["not_recorded"] == {"GET https://x.org/b": "later"}


async def test_raw_scratch_recordings_keep_abstracts_and_sanitise_into_a_fixture(tmp_path: Path) -> None:
    """``sanitize=False`` (novelty diagnosis, scratch only) keeps what a live run sees; its sanitised copy
    is exactly what a normal recording would have stored."""

    def upstream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"ok": True, "abstract": "copyrighted text", "q": request.url.params.get("q")}
        )

    raw = FixtureStore(path=tmp_path / "raw.jsonl")
    normal = FixtureStore(path=tmp_path / "normal.jsonl")
    for store, sanitize in ((raw, False), (normal, True)):
        rec = RecordingTransport(store, inner=httpx.MockTransport(upstream), sanitize=sanitize)
        async with httpx.AsyncClient(transport=rec) as client:
            r = await client.get("https://api.example.org/works", params={"q": "neural"})
        assert ("abstract" in r.json()) is (not sanitize)
    copy = raw.sanitized(tmp_path / "fixture.jsonl", note="sanitised copy of a raw recording")
    key = next(iter(normal.exchanges))
    assert copy.exchanges[key].content == normal.exchanges[key].content
    assert b"copyrighted" not in copy.exchanges[key].content and not copy.exchanges[key].synthetic
    assert copy.header["note"] == "sanitised copy of a raw recording"
    assert raw.sanitized(tmp_path / "none.jsonl", keys=["GET https://other"]).exchanges == {}


def test_the_fixture_digest_follows_the_exchanges_not_the_header(tmp_path: Path) -> None:
    a = FixtureStore(path=tmp_path / "a.jsonl", header={"note": "first"})
    a.add(Exchange(key="GET https://api.example.org/works?q=x", status=200, content_type="application/json", content=b"{}"))
    b = FixtureStore(path=tmp_path / "b.jsonl", header={"note": "another note", "amended": ["later"]})
    b.add(Exchange(key="GET https://api.example.org/works?q=x", status=200, content_type="application/json", content=b"{}"))
    assert a.digest() == b.digest() and len(a.digest()) == 16
    b.add(Exchange(key="GET https://api.example.org/works?q=y", status=200, content_type="application/json", content=b"{}"))
    assert a.digest() != b.digest()
    a.save()
    assert FixtureStore.load(a.path).digest() == a.digest()  # stable across save / load
