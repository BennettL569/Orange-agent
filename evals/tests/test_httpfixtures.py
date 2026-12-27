"""Record / replay transports of the literature traffic."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_core.literature.errors import SourceRateLimited
from orange_core.literature.terms import term_key
from orange_evals.httpfixtures import (
    CONTACT_KEYS,
    EMAIL_REDACTED,
    TRANSPORT_ERROR,
    Exchange,
    FixtureMiss,
    FixtureStore,
    ProfileSpec,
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


# --- abstract profiles and contact data (invented records, not gold items) ------------------

CARD = {
    "title": "Kelp canopy mapping from synthetic aperture radar backscatter",
    "method": "Train a segmentation network on Sentinel-1 backscatter with labels from cloud-free Landsat scenes.",
}
ABSTRACT = (
    "We map floating kelp canopies from Sentinel-1 synthetic aperture radar backscatter. A segmentation "
    "network trained with Landsat labels separates kelp from open water; the confidential phrase "
    "zebrafish lighthouse never occurs in the card, and kelp canopy maps follow the seasons."
)
PRIVATE_WORDS = ("zebrafish", "lighthouse", "confidential", "seasons")


def _inverted(text: str) -> dict[str, list[int]]:
    index: dict[str, list[int]] = {}
    for pos, word in enumerate(text.split()):
        index.setdefault(word, []).append(pos)
    return index


def _spec() -> ProfileSpec:
    from orange_core.explore.pipelines import idea_vocabulary

    return ProfileSpec(salt="00112233445566778899aabbccddeeff", vocabulary=idea_vocabulary(CARD))


def _openalex_body() -> bytes:
    rec = {
        "id": "https://openalex.org/W1",
        "doi": "https://doi.org/10.5555/w1",
        "title": "Mapping kelp with radar",
        "publication_year": 2021,
        "abstract_inverted_index": _inverted(ABSTRACT),
        "authorships": [
            {
                "author": {"display_name": "Ada Example", "orcid": None},
                "raw_affiliation_strings": ["Dept. of Kelp, 1 Shore Rd, ada@example.org"],
                "affiliations": [{"raw_affiliation_string": "Dept. of Kelp, ada@example.org"}],
            }
        ],
        "referenced_works": ["https://openalex.org/W2"],
    }
    return json.dumps({"meta": {"count": 1}, "results": [rec]}).encode()


def _crossref_body() -> bytes:
    msg = {
        "DOI": "10.5555/c1",
        "title": ["Mapping kelp with radar"],
        "abstract": f"<jats:title>Abstract</jats:title><jats:p>{ABSTRACT}</jats:p>",
        "author": [{"given": "Ada", "family": "Example", "affiliation": [{"name": "Kelp Lab, ada@example.org"}]}],
        "reference": [{"key": "r1", "unstructured": "Someone 2020"}],
        "issued": {"date-parts": [[2021]]},
        "type": "journal-article",
    }
    return json.dumps({"status": "ok", "message": {"items": [msg]}}).encode()


def _atom_body() -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom" '
        'xmlns:arxiv="http://arxiv.org/schemas/atom"><entry><id>http://arxiv.org/abs/2101.00001v1</id>'
        "<published>2021-01-01T00:00:00Z</published><title>Mapping kelp with radar</title>"
        f"<summary>{ABSTRACT}\n</summary><author><name>Ada Example</name>"
        "<arxiv:affiliation>Kelp Lab, ada@example.org</arxiv:affiliation></author>"
        "<arxiv:comment>contact ada@example.org</arxiv:comment></entry></feed>"
    ).encode()


def _parse(body: bytes, kind: str) -> Any:
    from orange_core.literature.sources.arxiv import parse_atom
    from orange_core.literature.sources.crossref import work_from_crossref
    from orange_core.literature.sources.openalex import work_from_openalex

    if kind == "openalex":
        return work_from_openalex(json.loads(body)["results"][0])
    if kind == "crossref":
        return work_from_crossref(json.loads(body)["message"]["items"][0])
    return parse_atom(body.decode())[0][0]


@pytest.mark.parametrize(
    ("kind", "ctype", "make"),
    [
        ("openalex", "application/json", _openalex_body),
        ("crossref", "application/json; charset=utf-8", _crossref_body),
        ("arxiv", "application/atom+xml; charset=utf-8", _atom_body),
    ],
)
def test_an_abstract_becomes_a_profile_that_ranks_like_the_text(kind: str, ctype: str, make: Any) -> None:
    from orange_core.literature.rerank import has_abstract, idea_terms, score_works
    from orange_core.literature.terms import AbstractProfile, term_key

    raw = make()
    clean = sanitize_body(raw, ctype, profiles=_spec())
    text = clean.decode()
    # no text of the abstract, no contact data
    for word in (*PRIVATE_WORDS, "floating", "ada@example.org", "Shore Rd"):
        assert word not in text, (kind, word)
    live, replay = _parse(raw, kind), _parse(clean, kind)
    assert live.abstract and replay.abstract is None and replay.abstract_profile is not None
    profile = replay.abstract_profile
    # the profile keeps only card terms, hashed: no private word, no pair outside the card
    for word in ("zebrafish", "lighthouse", "zebrafish lighthouse", "season", "open water"):
        assert term_key(profile.salt, word) not in profile.counts, word
    assert all(len(k) == 12 for k in profile.counts)
    # ... and exactly what the ordering reads of the text: length, word count, every card term's count
    full = AbstractProfile.from_text(live.abstract)
    assert (profile.words, profile.length) == (full.words, full.length)
    for term in idea_terms(CARD):
        assert profile.count(term) == full.count(term), term
    assert profile.count("kelp") == 3 and profile.count("kelp canopy") == 2
    assert has_abstract(replay) is has_abstract(live) is True
    other = live.model_copy(update={"ids": live.ids.model_copy(update={"doi": "10.5555/other"}), "abstract": ABSTRACT[:120]})
    assert score_works([live, other], CARD) == score_works([replay, other], CARD)


def test_contact_data_is_removed_without_profiles_too() -> None:
    out = json.loads(sanitize_body(_openalex_body(), "application/json"))
    authorship = out["results"][0]["authorships"][0]
    assert set(authorship) == {"author"} and authorship["author"]["display_name"] == "Ada Example"
    assert "orange_abstract_profile" not in out["results"][0]  # no spec: abstracts are only dropped
    crossref = json.loads(sanitize_body(_crossref_body(), "application/json"))["message"]["items"][0]
    assert crossref["author"] == [{"given": "Ada", "family": "Example"}] and "reference" not in crossref
    atom = sanitize_body(_atom_body(), "application/atom+xml").decode()
    assert "affiliation" not in atom and "ada@example.org" not in atom and EMAIL_REDACTED in atom
    assert "<summary></summary>" in atom and "orange_abstract_profile" not in atom
    text = json.dumps({"title": "Contact: first.last@uni-x.example.edu or x@y.org"})
    assert json.loads(sanitize_body(text.encode(), "application/json"))["title"] == (
        f"Contact: {EMAIL_REDACTED} or {EMAIL_REDACTED}"
    )


def test_sanitising_is_idempotent_and_keeps_existing_profiles(tmp_path: Path) -> None:
    once = sanitize_body(_openalex_body(), "application/json", profiles=_spec())
    assert sanitize_body(once, "application/json", profiles=_spec()) == once
    assert sanitize_body(once, "application/json") == once
    atom = sanitize_body(_atom_body(), "application/atom+xml", profiles=_spec())
    assert sanitize_body(atom, "application/atom+xml", profiles=_spec()) == atom


def test_a_profile_of_another_version_or_without_salt_is_ignored() -> None:
    from orange_core.literature.sources.openalex import work_from_openalex

    rec = json.loads(sanitize_body(_openalex_body(), "application/json", profiles=_spec()))["results"][0]
    assert work_from_openalex(rec).abstract_profile is not None
    for broken in ({**rec["orange_abstract_profile"], "v": 99}, {**rec["orange_abstract_profile"], "salt": None},
                   {**rec["orange_abstract_profile"], "counts": {"kelp": 3}}, "not a profile"):
        assert work_from_openalex({**rec, "orange_abstract_profile": broken}).abstract_profile is None


async def test_a_recording_with_profiles_names_them_in_the_header(tmp_path: Path) -> None:
    spec = _spec()
    store = FixtureStore(path=tmp_path / "fx.jsonl")
    rec = RecordingTransport(
        store,
        inner=httpx.MockTransport(lambda r: httpx.Response(200, content=_openalex_body(),
                                                           headers={"content-type": "application/json"})),
        profiles=spec,
    )
    async with httpx.AsyncClient(transport=rec) as client:
        live = (await client.get("https://api.openalex.org/works", params={"search": "kelp"})).json()
    assert "orange_abstract_profile" in live["results"][0]  # the recording run sees what a replay sees
    head = store.profile_header
    assert head is not None and head["salt"] == spec.salt and "incomplete" not in head
    assert store.uncovered_terms(spec.vocabulary) == []
    assert store.uncovered_terms(["unseen term"]) == ["unseen term"]
    assert FixtureStore(path=tmp_path / "none.jsonl").uncovered_terms(["kelp"]) == ["kelp"]
    # a fixture that already held exchanges without profiles is marked incomplete
    old = FixtureStore(path=tmp_path / "old.jsonl")
    old.add(Exchange("GET https://x.org/a", 200, "application/json", b"{}"))
    RecordingTransport(old, inner=httpx.MockTransport(lambda r: httpx.Response(200)), profiles=spec)
    assert old.profile_header is not None and old.profile_header["incomplete"]
    # the same salt is reused by the next recording of the fixture
    assert store.profile_spec(spec.vocabulary).salt == spec.salt
    assert FixtureStore(path=tmp_path / "new.jsonl").profile_spec(spec.vocabulary).salt != spec.salt


def test_a_spec_needs_a_vocabulary() -> None:
    """Without a vocabulary a profile would keep every word of the abstract (its bag of words)."""
    with pytest.raises(TypeError):
        ProfileSpec(salt="00112233445566778899aabbccddeeff", vocabulary=None)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        ProfileSpec(salt="00112233445566778899aabbccddeeff", vocabulary={"kelp"})  # type: ignore[arg-type]


def _profiles_of(body: bytes, kind: str) -> list[dict[str, Any]]:
    if kind == "json":
        return [v for k, v in _walk(json.loads(body)) if k == "orange_abstract_profile"]
    return [json.loads(m.group(1)) for m in _ATOM_PROFILE.finditer(body.decode())]


@pytest.mark.parametrize(
    ("kind", "ctype", "make"),
    [("json", "application/json", _openalex_body), ("json", "application/json", _crossref_body),
     ("atom", "application/atom+xml", _atom_body)],
)
def test_resanitising_keeps_only_the_specs_vocabulary_under_its_salt(kind: str, ctype: str, make: Any) -> None:
    """A card that lost terms, or a new salt: stored profiles are filtered and re-keyed from the
    vocabulary alone (no text needed), and still count every kept term exactly."""
    from orange_core.literature.terms import AbstractProfile

    full = _spec()
    once = sanitize_body(make(), ctype, profiles=full)
    (before,) = _profiles_of(once, kind)
    small = ProfileSpec(salt=full.salt, vocabulary=frozenset({"kelp", "kelp canopy", "radar"}))
    (filtered,) = _profiles_of(sanitize_body(once, ctype, profiles=small), kind)
    assert set(filtered["counts"]) == small.keys & set(before["counts"]) and len(filtered["counts"]) == 3
    assert {k: before["counts"][k] for k in filtered["counts"]} == filtered["counts"]
    other = ProfileSpec(salt="ffeeddccbbaa99887766554433221100", vocabulary=full.vocabulary)
    (moved,) = _profiles_of(sanitize_body(once, ctype, profiles=other), kind)
    assert moved["salt"] == other.salt and set(moved["counts"]) <= other.keys
    old, new = AbstractProfile.from_payload(before), AbstractProfile.from_payload(moved)
    assert old is not None and new is not None
    for term in full.vocabulary:
        assert new.count(term) == old.count(term), term
    assert (new.words, new.length) == (old.words, old.length)
    # an invalid stored profile is removed, not carried over
    broken = once.replace(b'"v":1', b'"v":7')
    assert _profiles_of(sanitize_body(broken, ctype, profiles=full), kind) == []


def test_a_sanitised_copy_names_only_the_terms_every_profile_keeps(tmp_path: Path) -> None:
    """Re-sanitising a fixture for a card that gained a term cannot invent its counts: the header leaves
    the new term out, so a replay reports it as uncovered."""
    spec = _spec()
    raw = FixtureStore(path=tmp_path / "raw.jsonl")
    raw.add(Exchange("GET https://api.openalex.org/works?search=kelp", 200, "application/json", _openalex_body()))
    fixture = raw.sanitized(tmp_path / "fx.jsonl", profiles=spec)
    assert fixture.uncovered_terms(spec.vocabulary) == []  # built from the text: every term
    grown = fixture.profile_spec(spec.vocabulary | {"seaweed"})
    again = fixture.sanitized(tmp_path / "fx2.jsonl", profiles=grown)
    assert again.uncovered_terms(grown.vocabulary) == ["seaweed"]
    shrunk = fixture.profile_spec(frozenset({"kelp"}))
    head = fixture.sanitized(tmp_path / "fx3.jsonl", profiles=shrunk).profile_header
    assert head is not None and head["vocabulary"] == [term_key(spec.salt, "kelp")]


async def test_incomplete_profiles_follow_the_exchanges_that_lack_them(tmp_path: Path) -> None:
    """A fixture recorded before it had profiles is incomplete exactly while it holds such an exchange:
    re-recording them clears it (the documented ``--record`` of a set), a save / load keeps the mark,
    and the mark does not change the replayed bytes' digest."""
    path = tmp_path / "old.jsonl"
    old = FixtureStore(path=path)
    key = request_key("GET", "https://api.openalex.org/works?search=kelp")
    old.add(Exchange(key, 200, "application/json", sanitize_body(_openalex_body(), "application/json")))
    old.add(Exchange("GET https://x.org/err", 0, TRANSPORT_ERROR, b"ConnectError"))
    digest = old.digest()
    upstream = httpx.MockTransport(
        lambda r: httpx.Response(200, content=_openalex_body(), headers={"content-type": "application/json"})
    )
    rec = RecordingTransport(old, inner=upstream, profiles=_spec())
    assert old.profile_header is not None and old.profile_header["incomplete"]
    assert old.digest() == digest and not old.exchanges["GET https://x.org/err"].no_profiles
    old.save()
    loaded = FixtureStore.load(path)
    assert loaded.exchanges[key].no_profiles and loaded.profile_header["incomplete"]  # type: ignore[index]
    assert '"no_abstract_profiles": true' in path.read_text(encoding="utf-8")
    async with httpx.AsyncClient(transport=rec) as client:
        await client.get("https://api.openalex.org/works", params={"search": "kelp"})
    assert not old.exchanges[key].no_profiles and "incomplete" not in (old.profile_header or {})
    old.save()
    assert "incomplete" not in json.loads(path.read_text(encoding="utf-8").splitlines()[0])["abstract_profiles"]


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


@pytest.mark.parametrize("body", [b"{}", b'{"retryAfter": 600}'])
async def test_replay_429_does_not_hide_the_next_recorded_answer(tmp_path: Path, body: bytes) -> None:
    from orange_evals.literature import open_literature

    store = FixtureStore(path=tmp_path / "test.keywords_only.jsonl")
    url = "https://api.openalex.org/works"
    store.add(Exchange(f"GET {url}/W1", 429, "application/json", body))
    store.add(Exchange(f"GET {url}/W2", 200, "application/json", b'{"id": "W2"}'))
    store.save()
    lit = open_literature("test", "replay", scratch=tmp_path / "s", fixtures_dir=tmp_path)
    try:
        with pytest.raises(SourceRateLimited) as info:
            await lit.http.request("openalex", f"{url}/W1")
        assert info.value.details["status"] == 429
        assert (await lit.http.request("openalex", f"{url}/W2")).json() == {"id": "W2"}
        assert not lit.misses
    finally:
        await lit.aclose()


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


_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_ATOM_PROFILE = re.compile(r"<orange:orange_abstract_profile[^>]*>(.*?)</orange:orange_abstract_profile>")


def _check_profile(payload: Any, header: dict[str, Any], where: str) -> None:
    """A stored profile is valid, hashed under the fixture's salt, and keeps only vocabulary terms."""
    from orange_core.literature.terms import AbstractProfile

    profile = AbstractProfile.from_payload(payload)
    assert profile is not None, f"{where}: invalid abstract profile"
    head = header.get("abstract_profiles") or {}
    assert profile.salt == head.get("salt"), f"{where}: profile salt is not the fixture's"
    assert set(profile.counts) <= set(head.get("vocabulary") or ()), f"{where}: a profile keeps a non-card term"
    assert set(payload) == {"v", "salt", "words", "length", "counts"}, f"{where}: unexpected profile fields"


@pytest.mark.parametrize("path", _FIXTURE_FILES, ids=[p.name for p in _FIXTURE_FILES])
def test_recorded_fixtures_carry_no_abstracts_and_no_contact_data(path: Path) -> None:
    """Provenance rules (evals/README.md): no abstract text (only abstract profiles: salted hashes of card
    terms, checked against the header's vocabulary), no reference lists, no affiliations, no e-mail
    address anywhere, no contact or secret parameter in a request."""
    text = path.read_text(encoding="utf-8")
    assert not _EMAIL.search(text), f"{path.name}: e-mail address {_EMAIL.search(text).group(0)!r}"  # type: ignore[union-attr]
    lines = text.splitlines()
    header = json.loads(lines[0])
    assert header["record"] == "header" and header["set"] and header["privacy"]
    for n, line in enumerate(lines[1:], start=2):
        where = f"{path.name}:{n}"
        ex = json.loads(line)
        assert ex["record"] == "exchange", where
        key = ex["key"]
        assert "mailto=" not in key and "api_key=" not in key and "email=" not in key, where
        body = ex.get("body", "")
        if "json" in ex.get("content_type", ""):
            for k, v in _walk(json.loads(body)):
                assert k not in ("abstract", "reference"), f"{where}: {k} kept"
                assert k not in CONTACT_KEYS, f"{where}: {k} (contact data) kept"
                if k == "abstract_inverted_index":
                    assert v is None, f"{where}: abstract_inverted_index kept"
                if k == "orange_abstract_profile":
                    _check_profile(v, header, where)
        elif "xml" in ex.get("content_type", ""):
            assert all(
                s.split(">", 1)[1].startswith("</summary") for s in body.split("<summary")[1:] if ">" in s
            ), f"{where}: arXiv <summary> kept"
            assert "<arxiv:affiliation" not in body, f"{where}: arXiv affiliation kept"
            for m in _ATOM_PROFILE.finditer(body):
                _check_profile(json.loads(m.group(1).replace("&quot;", '"')), header, where)


@pytest.mark.parametrize("path", _FIXTURE_FILES, ids=[p.name for p in _FIXTURE_FILES])
def test_novelty_fixtures_keep_profiles_of_the_current_cards(path: Path) -> None:
    """A fixture with abstract profiles covers every term of its set's cards (else its replay would not
    order works like the live run), and keeps no other term."""
    from orange_evals.literature import set_vocabulary

    store = FixtureStore.load(path)
    if store.profile_header is None:
        return
    vocabulary = set_vocabulary(str(store.header["set"]))
    assert vocabulary, f"{path.name}: profiles in a set without idea cards"
    _assert_card_terms_exactly(store, vocabulary, path.name)


def _assert_card_terms_exactly(store: FixtureStore, vocabulary: frozenset[str], name: str) -> None:
    head = store.profile_header
    assert head is not None
    assert store.uncovered_terms(vocabulary) == [], f"{name}: the cards changed; rebuild the fixture"
    assert all(re.fullmatch(r"[0-9a-f]{12}", k) for k in head["vocabulary"])
    # ... and nothing else: every profile key is in the header vocabulary (checked by the fixture test
    # above), so a header vocabulary of card terms only means that no profile counts a word that is not a
    # card term (a spec built from a dictionary would store the bag of words of every abstract)
    cards = {term_key(head["salt"], t) for t in vocabulary}
    extra = set(head["vocabulary"]) - cards
    assert not extra, f"{name}: {len(extra)} profile key(s) of terms that are not card terms; rebuild"
    assert not head.get("incomplete"), f"{name}: exchanges without profiles ({head.get('incomplete')})"


def test_the_card_terms_check_refuses_a_fixture_built_from_a_dictionary(tmp_path: Path) -> None:
    """The check above fails for a fixture whose profiles keep words beyond the cards."""
    spec = _spec()
    raw = FixtureStore(path=tmp_path / "raw.jsonl")
    raw.add(Exchange("GET https://api.openalex.org/works?search=kelp", 200, "application/json", _openalex_body()))
    _assert_card_terms_exactly(raw.sanitized(tmp_path / "ok.jsonl", profiles=spec), spec.vocabulary, "ok")
    leaky = ProfileSpec(salt=spec.salt, vocabulary=spec.vocabulary | {"zebrafish", "lighthouse"})
    with pytest.raises(AssertionError, match="not card terms"):
        _assert_card_terms_exactly(raw.sanitized(tmp_path / "bad.jsonl", profiles=leaky), spec.vocabulary, "bad")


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
