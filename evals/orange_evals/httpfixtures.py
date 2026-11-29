"""Record / replay of the literature HTTP traffic of an eval run (plan §5.14 "录制回放").

Recording wraps the real transport and writes every exchange to a JSONL fixture
(``evals/fixtures/http/<set>.<privacy>.jsonl``); replay serves the same exchanges from that file, so
an offline run (CI) makes exactly the requests a live run made and gets exactly the same answers.

Fixture format (one JSON object per line):

* line 1 — header ``{"record": "header", "set", "privacy", "recorded", "orange_core", "note"}``;
* then ``{"record": "exchange", "key": "GET <url>", "status": int, "content_type": str,
  "body": str}`` (``body_b64`` instead of ``body`` for non-UTF-8 payloads; ``status`` 0 with
  ``content_type`` :data:`TRANSPORT_ERROR` for a request that failed without an HTTP answer).
  An exchange written by hand rather than recorded must carry ``"synthetic": true``; the replay
  counts the synthetic exchanges it serves (reported per set, and the fixture tests list them).

The key is the method plus the URL with its query parameters sorted; secret / contact parameters
(``api_key``, ``mailto``, ``email``) are never part of a key or a fixture. Response bodies are
sanitised before they are written (:func:`sanitize_body`):

* **abstracts** (Crossref ``abstract``, OpenAlex ``abstract_inverted_index``, arXiv ``<summary>``) and
  Crossref reference lists are removed — the repository must not carry publisher abstracts (see
  ``evals/README.md``, provenance and licences). When the recording has a :class:`ProfileSpec` (the
  novelty sets), each removed abstract is replaced by its **abstract profile**
  (:class:`orange_core.literature.terms.AbstractProfile`, record field
  :data:`~orange_core.literature.terms.PROFILE_FIELD`): word count, length in terms and the counts of
  the set's card terms only, under salted hashes — never the text, never a word or an adjacent-word pair
  that is not a card term. That is all the novelty lookup's local ordering reads of an abstract, so a
  replay orders works exactly like the live run (``docs/dev/NOVELTY-RETRIEVAL.md`` §8); the connectors
  read the profile into ``Work.abstract_profile``;
* **contact data**: free-text affiliations (OpenAlex ``raw_affiliation_strings`` and ``affiliations``,
  Crossref ``affiliation``, arXiv ``<arxiv:affiliation>``, which carry postal and e-mail addresses) are
  removed, and any e-mail address left in a body is replaced by :data:`EMAIL_REDACTED`. No connector
  reads affiliations.

``sanitize=False`` keeps the bodies as they came, for scratch recordings outside the repository only
(the novelty diagnosis, ``evals/diagnose_novelty.py``); :meth:`FixtureStore.sanitized` turns such a
recording into a committable fixture.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode
from xml.sax.saxutils import escape as xml_escape
from xml.sax.saxutils import unescape as xml_unescape

import httpx
from orange_core.literature.model import clean_text, reconstruct_abstract
from orange_core.literature.sources.crossref import abstract_text as crossref_abstract_text
from orange_core.literature.terms import (
    PROFILE_FIELD,
    PROFILE_NAMESPACE,
    PROFILE_VERSION,
    AbstractProfile,
    new_salt,
    term_key,
)

__all__ = [
    "CONTACT_KEYS",
    "EMAIL_REDACTED",
    "SECRET_PARAMS",
    "TRANSPORT_ERROR",
    "Exchange",
    "FixtureMiss",
    "FixtureStore",
    "ProfileSpec",
    "RecordMissingTransport",
    "RecordingTransport",
    "ReplayTransport",
    "may_carry_abstracts",
    "request_key",
    "sanitize_body",
]

SECRET_PARAMS = frozenset({"api_key", "mailto", "email"})


def request_key(method: str, url: httpx.URL | str) -> str:
    """``"<METHOD> <scheme>://<host><path>?<sorted non-secret params>"``."""
    u = httpx.URL(str(url))
    params = sorted(
        (k, v)
        for k, v in parse_qsl(u.query.decode("ascii", "replace"), keep_blank_values=True)
        if k not in SECRET_PARAMS
    )
    base = f"{u.scheme}://{u.host}{u.path}"
    query = urlencode(params)
    return f"{method.upper()} {base}?{query}" if query else f"{method.upper()} {base}"


# --------------------------------------------------------------------------------------------
# sanitising
# --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ProfileSpec:
    """How a recording keeps what the local ordering needs of its abstracts: profiles under ``salt``
    that keep only the terms of ``vocabulary`` (the set's card terms, :func:`set_vocabulary` in
    ``orange_evals.literature``)."""

    salt: str
    vocabulary: frozenset[str]

    def __post_init__(self) -> None:
        # a profile without a vocabulary would keep every word of the abstract (its bag of words)
        if not isinstance(self.vocabulary, frozenset):
            raise TypeError("ProfileSpec.vocabulary must be a frozenset of card terms")

    @classmethod
    def new(cls, vocabulary: Collection[str]) -> ProfileSpec:
        return cls(salt=new_salt(), vocabulary=frozenset(vocabulary))

    @cached_property
    def keys(self) -> frozenset[str]:
        """The stored keys of :attr:`vocabulary` under :attr:`salt`."""
        return frozenset(term_key(self.salt, t) for t in self.vocabulary)

    def profile(self, text: str | None) -> dict[str, Any] | None:
        """The stored profile of an abstract text as the connector would read it (``None`` for an
        empty one)."""
        prof = AbstractProfile.from_text(clean_text(text), salt=self.salt, vocabulary=self.vocabulary)
        return prof.to_payload() if prof is not None else None

    def rekey(self, payload: Any) -> dict[str, Any] | None:
        """A profile already stored in a body, as this spec stores it: keys of terms outside
        :attr:`vocabulary` dropped (a card lost a term since the recording) and, for a profile under
        another salt, every kept key re-hashed under :attr:`salt` (the vocabulary names the terms, so no
        text is needed). ``None`` for a value that is not a valid profile."""
        prof = AbstractProfile.from_payload(payload)
        if prof is None or prof.salt is None:
            return None
        if prof.salt == self.salt:
            keep = self.keys
            counts = {k: n for k, n in prof.counts.items() if k in keep}
        else:
            moved = {term_key(prof.salt, t): term_key(self.salt, t) for t in self.vocabulary}
            counts = {moved[k]: n for k, n in prof.counts.items() if k in moved}
        return prof.model_copy(update={"salt": self.salt, "counts": dict(sorted(counts.items()))}).to_payload()

    def header(self) -> dict[str, Any]:
        """The fixture header's ``abstract_profiles`` entry: version, salt and the hashed vocabulary (a
        replay checks that a card's terms are covered, :meth:`FixtureStore.uncovered_terms`)."""
        return {
            "v": PROFILE_VERSION,
            "salt": self.salt,
            "vocabulary": sorted(term_key(self.salt, t) for t in self.vocabulary),
        }


#: What an e-mail address in a recorded body is replaced with.
EMAIL_REDACTED = "[e-mail removed]"
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
#: JSON keys of free-text affiliations (they carry postal and e-mail addresses): never recorded.
CONTACT_KEYS = frozenset({"raw_affiliation_strings", "affiliations", "affiliation"})
_ATOM_SUMMARY = re.compile(r"(<summary[^>]*>).*?(</summary>)", re.DOTALL)
_ATOM_AFFILIATION = re.compile(r"<arxiv:affiliation[^>]*>.*?</arxiv:affiliation>\s*", re.DOTALL)
_ATOM_PROFILE = re.compile(
    f"(<orange:{PROFILE_FIELD}[^>]*>)(.*?)(</orange:{PROFILE_FIELD}>)", re.DOTALL
)
_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_UNSAFE_XML = re.compile(r"<!(?:DOCTYPE|ENTITY)", re.IGNORECASE)


def _redact(text: str) -> str:
    return _EMAIL_RE.sub(EMAIL_REDACTED, text)


def _strip_json(node: Any, profiles: ProfileSpec | None) -> Any:
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        profile: dict[str, Any] | None = None
        stored: dict[str, Any] | None = None
        for k, v in node.items():
            if k == "abstract_inverted_index":  # OpenAlex work: the text the connector rebuilds
                out[k] = None
                if profiles is not None and isinstance(v, dict):
                    profile = profiles.profile(reconstruct_abstract(v))
            elif k == "abstract":  # Crossref message: the text the connector extracts
                if profiles is not None and isinstance(v, str):
                    profile = profiles.profile(crossref_abstract_text(v))
            elif k == PROFILE_FIELD:  # a fixture sanitised before: keep only this spec's vocabulary
                stored = v if profiles is None else profiles.rekey(v)
            elif k == "reference" or k in CONTACT_KEYS:
                continue
            else:
                out[k] = _strip_json(v, profiles)
        if profile is not None or stored is not None:
            out[PROFILE_FIELD] = profile if profile is not None else stored
        return out
    if isinstance(node, list):
        return [_strip_json(v, profiles) for v in node]
    if isinstance(node, str):
        return _redact(node)
    return node


def _atom_summaries(text: str) -> list[str | None] | None:
    """The text of every Atom ``<summary>`` in document order, as the arXiv connector reads it
    (``None`` when the feed does not parse)."""
    if _UNSAFE_XML.search(text):
        return None
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    return [el.text or None for el in root.iter(f"{_ATOM_NS}summary")]


def _atom_profile(payload: dict[str, Any]) -> str:
    body = xml_escape(json.dumps(payload, sort_keys=True, separators=(",", ":")))
    return f'<orange:{PROFILE_FIELD} xmlns:orange="{PROFILE_NAMESPACE}">{body}</orange:{PROFILE_FIELD}>'


def _rekey_atom(text: str, profiles: ProfileSpec) -> str:
    """The profile elements of a feed sanitised before, as ``profiles`` stores them
    (:meth:`ProfileSpec.rekey`; an invalid one is removed)."""

    def repl(m: re.Match[str]) -> str:
        try:
            payload = profiles.rekey(json.loads(xml_unescape(m.group(2))))
        except ValueError:
            payload = None
        return _atom_profile(payload) if payload is not None else ""

    return _ATOM_PROFILE.sub(repl, text)


def _strip_atom(text: str, profiles: ProfileSpec | None) -> str:
    if profiles is not None:
        text = _rekey_atom(text, profiles)
    matches = list(_ATOM_SUMMARY.finditer(text))
    summaries = _atom_summaries(text) if profiles is not None else None
    if summaries is not None and len(summaries) != len(matches):
        summaries = None  # cannot tell which profile belongs to which entry: strip only
    pieces: list[str] = []
    last = 0
    for i, m in enumerate(matches):
        pieces += [text[last : m.start()], m.group(1), m.group(2)]
        payload = profiles.profile(summaries[i]) if profiles is not None and summaries is not None else None
        if payload is not None:
            pieces.append(_atom_profile(payload))
        last = m.end()
    pieces.append(text[last:])
    return _redact(_ATOM_AFFILIATION.sub("", "".join(pieces)))


def may_carry_abstracts(content_type: str) -> bool:
    """A body of this type is one :func:`sanitize_body` takes abstracts from (JSON, Atom / XML)."""
    ctype = content_type.lower()
    return content_type != TRANSPORT_ERROR and any(t in ctype for t in ("json", "atom", "xml"))


def sanitize_body(content: bytes, content_type: str, *, profiles: ProfileSpec | None = None) -> bytes:
    """Remove abstracts, reference lists and contact data; with ``profiles``, put each abstract's
    profile in its place (see the module docstring). Other bytes unchanged."""
    ctype = content_type.lower()
    if "json" in ctype:
        try:
            data = json.loads(content)
        except (ValueError, UnicodeDecodeError):
            return content
        return json.dumps(_strip_json(data, profiles), ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
    if "atom" in ctype or "xml" in ctype:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            return content
        return _strip_atom(text, profiles).encode("utf-8")
    return content


# --------------------------------------------------------------------------------------------
# store
# --------------------------------------------------------------------------------------------


@dataclass
class Exchange:
    key: str
    status: int
    content_type: str
    content: bytes
    synthetic: bool = False
    """Written by hand, not recorded (see the module docstring)."""
    no_profiles: bool = False
    """Recorded before its fixture had abstract profiles (its abstracts were dropped, not profiled):
    while a fixture holds such an exchange its profiles are incomplete
    (:attr:`FixtureStore.profile_header`). Not part of :meth:`FixtureStore.digest` (a replay serves the
    same bytes either way)."""

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "record": "exchange",
            "key": self.key,
            "status": self.status,
            "content_type": self.content_type,
        }
        if self.synthetic:
            out["synthetic"] = True
        if self.no_profiles:
            out["no_abstract_profiles"] = True
        try:
            out["body"] = self.content.decode("utf-8")
        except UnicodeDecodeError:
            out["body_b64"] = base64.b64encode(self.content).decode("ascii")
        return out

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Exchange:
        if "body_b64" in data:
            content = base64.b64decode(data["body_b64"])
        else:
            content = str(data.get("body", "")).encode("utf-8")
        return cls(
            key=str(data["key"]),
            status=int(data["status"]),
            content_type=str(data.get("content_type") or ""),
            content=content,
            synthetic=bool(data.get("synthetic", False)),
            no_profiles=bool(data.get("no_abstract_profiles", False)),
        )


@dataclass
class FixtureStore:
    """Exchanges of one fixture file, keyed by :func:`request_key` (the last recording wins)."""

    path: Path
    header: dict[str, Any] = field(default_factory=dict)
    exchanges: dict[str, Exchange] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> FixtureStore:
        store = cls(path=path)
        if not path.exists():
            return store
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                data = json.loads(line)
                if data.get("record") == "header":
                    store.header = data
                elif data.get("record") == "exchange":
                    ex = Exchange.from_json(data)
                    store.exchanges[ex.key] = ex
        return store

    def add(self, exchange: Exchange) -> None:
        self.exchanges[exchange.key] = exchange

    @property
    def synthetic_keys(self) -> list[str]:
        return sorted(k for k, ex in self.exchanges.items() if ex.synthetic)

    def digest(self) -> str:
        """Content digest of the exchanges (key, status, content type, body; not the header): two
        replays are comparable only when they replay the same recording (``gates.compare_to_baseline``)."""
        h = hashlib.sha256()
        for key in sorted(self.exchanges):
            ex = self.exchanges[key]
            h.update(f"{key}\n{ex.status}\n{ex.content_type}\n{int(ex.synthetic)}\n".encode())
            h.update(ex.content)
            h.update(b"\n")
        return h.hexdigest()[:16]

    def save(self, *, header: dict[str, Any] | None = None) -> Path:
        head = {"record": "header", **(header or self.header)}
        head.setdefault("recorded", datetime.now(UTC).replace(microsecond=0).isoformat())
        profiles = self._profile_header(head)
        if profiles is not None:
            head["abstract_profiles"] = profiles  # ``incomplete`` as the exchanges now say
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps(head, ensure_ascii=False, sort_keys=True) + "\n")
            for key in sorted(self.exchanges):
                fh.write(json.dumps(self.exchanges[key].to_json(), ensure_ascii=False, sort_keys=True) + "\n")
        tmp.replace(self.path)
        return self.path

    def merge(self, others: Iterable[Exchange]) -> None:
        for ex in others:
            self.add(ex)

    @property
    def profile_header(self) -> dict[str, Any] | None:
        """The header's ``abstract_profiles`` entry (:meth:`ProfileSpec.header`), if the fixture has
        abstract profiles; its ``incomplete`` is set exactly while the fixture holds an exchange recorded
        before it had profiles (:attr:`Exchange.no_profiles`)."""
        return self._profile_header(self.header)

    def _profile_header(self, header: dict[str, Any]) -> dict[str, Any] | None:
        value = header.get("abstract_profiles")
        if not isinstance(value, dict) or not isinstance(value.get("salt"), str):
            return None
        out = {k: v for k, v in value.items() if k != "incomplete"}
        if any(ex.no_profiles for ex in self.exchanges.values()):
            out["incomplete"] = INCOMPLETE_PROFILES
        return out

    def profile_coverage(self, spec: ProfileSpec) -> ProfileSpec:
        """The terms of ``spec`` that every profile of this store keeps once its exchanges are sanitised
        with ``spec`` (:meth:`sanitized`), as a spec under ``spec``'s salt: all of them for a store
        without profiles (a raw recording: the profiles are built from the texts), else those its header
        covers (stored profiles cannot gain terms; :meth:`ProfileSpec.rekey`)."""
        if self.profile_header is None:
            return spec
        return ProfileSpec(salt=spec.salt, vocabulary=spec.vocabulary - set(self.uncovered_terms(spec.vocabulary)))

    def profile_spec(self, vocabulary: Collection[str]) -> ProfileSpec:
        """The spec new exchanges of this fixture are sanitised with: its own salt (a new one for a
        fixture without profiles of the current version) and ``vocabulary``."""
        head = self.profile_header
        if head is not None and head.get("v") == PROFILE_VERSION:
            return ProfileSpec(salt=str(head["salt"]), vocabulary=frozenset(vocabulary))
        return ProfileSpec.new(vocabulary)

    def uncovered_terms(self, terms: Collection[str]) -> list[str]:
        """Those of ``terms`` (a card's :func:`~orange_core.literature.rerank.query_vocabulary`) that the
        fixture's profiles did not keep: the replay's local ordering is exact only when there are none.
        Every term when the fixture has no profiles of the current version."""
        head = self.profile_header
        if head is None or head.get("v") != PROFILE_VERSION:
            return sorted(terms)
        kept = set(head.get("vocabulary") or ())
        salt = str(head["salt"])
        return sorted(t for t in terms if term_key(salt, t) not in kept)

    def sanitized(
        self,
        path: Path,
        *,
        keys: Iterable[str] | None = None,
        note: str = "",
        profiles: ProfileSpec | None = None,
    ) -> FixtureStore:
        """A copy of this store's exchanges (or of ``keys``) sanitised exactly like a recording
        (:func:`sanitize_body`; with ``profiles`` the abstracts become profiles and the header says so)
        — for turning a raw scratch recording (``sanitize=False``, kept outside the repository) into a
        committable fixture, or for applying the current rules to a committed one (sanitising is
        idempotent; the profiles already in a fixture keep only ``profiles``' vocabulary, under its salt,
        and the header names only the terms every profile keeps, :meth:`profile_coverage`). Every
        exchange stays a recorded one."""
        wanted = set(self.exchanges) if keys is None else set(keys) & set(self.exchanges)
        out = FixtureStore(path=path, header=dict(self.header))
        if note:
            out.header["note"] = note
        if profiles is not None:
            out.header["abstract_profiles"] = self.profile_coverage(profiles).header()
        for key in sorted(wanted):
            ex = self.exchanges[key]
            content = (
                ex.content
                if ex.content_type == TRANSPORT_ERROR
                else sanitize_body(ex.content, ex.content_type, profiles=profiles)
            )
            out.add(Exchange(key=ex.key, status=ex.status, content_type=ex.content_type, content=content,
                             synthetic=ex.synthetic, no_profiles=ex.no_profiles))
        return out


# --------------------------------------------------------------------------------------------
# transports
# --------------------------------------------------------------------------------------------


def _merged_profile_header(old: dict[str, Any] | None, spec: ProfileSpec) -> dict[str, Any]:
    """The ``abstract_profiles`` header once exchanges sanitised with ``spec`` join a fixture whose
    header was ``old``: the vocabulary every profile keeps is the intersection (profiles built for
    another vocabulary do not cover the new terms)."""
    new = spec.header()
    if old is None or old.get("salt") != spec.salt or old.get("v") != PROFILE_VERSION:
        return new
    merged = {**old, **new, "vocabulary": sorted(set(old.get("vocabulary") or ()) & set(new["vocabulary"]))}
    return merged


#: ``abstract_profiles.incomplete`` of a fixture that held exchanges before it got profiles.
INCOMPLETE_PROFILES = (
    "exchanges recorded before this fixture had abstract profiles carry none: their works count as "
    "records without abstract in a replay; re-record the set (--record) for an exact local ordering"
)


class FixtureMiss(httpx.TransportError):
    """An offline run asked for a request that is not in the fixture (re-record the set)."""


#: ``content_type`` of an exchange that recorded a transport failure (timeout, connection error).
TRANSPORT_ERROR = "x-orange-evals/transport-error"


def _response(request: httpx.Request, ex: Exchange) -> httpx.Response:
    headers = {"content-type": ex.content_type} if ex.content_type else {}
    return httpx.Response(ex.status, headers=headers, content=ex.content, request=request)


class ReplayTransport(httpx.AsyncBaseTransport):
    """Serves requests from a :class:`FixtureStore`; unknown requests raise :class:`FixtureMiss`
    (LiteratureHttp turns that into ``literature.source_unavailable``) and are listed in ``misses``.
    A recorded transport failure is raised again as :class:`httpx.ReadTimeout`."""

    def __init__(self, store: FixtureStore) -> None:
        self.store = store
        self.misses: list[str] = []
        self.served: list[str] = []
        self.synthetic_served: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        key = request_key(request.method, request.url)
        ex = self.store.exchanges.get(key)
        if ex is None:
            self.misses.append(key)
            raise FixtureMiss(f"no recorded response for {key}", request=request)
        self.served.append(key)
        if ex.synthetic:
            self.synthetic_served.append(key)
        if ex.content_type == TRANSPORT_ERROR:
            raise httpx.ReadTimeout(
                f"recorded transport failure: {ex.content.decode('utf-8', 'replace')}", request=request
            )
        return _response(request, ex)


class RecordingTransport(httpx.AsyncBaseTransport):
    """Forwards to the network and keeps every exchange (sanitised) in ``store``.

    Every answer is recorded, errors included (the last attempt of a retried request wins): replays
    run with zero retries, so a request that finally failed live (429 after retries, a timeout) fails
    the same way offline. Transport failures are stored with :data:`TRANSPORT_ERROR`."""

    def __init__(
        self,
        store: FixtureStore,
        inner: httpx.AsyncBaseTransport | None = None,
        *,
        sanitize: bool = True,
        profiles: ProfileSpec | None = None,
    ) -> None:
        self.store = store
        self.inner = inner or httpx.AsyncHTTPTransport(retries=0)
        self.recorded: list[str] = []
        self.sanitize = sanitize
        """``False`` keeps abstracts and contact data: only for scratch recordings outside the
        repository (the novelty diagnosis); committed fixtures are always sanitised
        (``tests/test_httpfixtures.py``)."""
        self.profiles = profiles if sanitize else None
        """Abstracts become profiles (:class:`ProfileSpec`; the novelty sets) instead of being dropped;
        the store's header names the spec."""
        if self.profiles is not None:
            old = store.profile_header
            if old is None or old.get("v") != PROFILE_VERSION:
                # their abstracts were dropped (or profiled by another tokeniser): until they are
                # recorded again the fixture's profiles are incomplete (FixtureStore.profile_header)
                for ex in store.exchanges.values():
                    ex.no_profiles = may_carry_abstracts(ex.content_type)
            store.header["abstract_profiles"] = _merged_profile_header(old, self.profiles)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        key = request_key(request.method, request.url)
        try:
            response = await self.inner.handle_async_request(request)
            content = await response.aread()
        except httpx.TransportError as exc:
            self.store.add(
                Exchange(
                    key=key,
                    status=0,
                    content_type=TRANSPORT_ERROR,
                    content=type(exc).__name__.encode("utf-8"),
                )
            )
            self.recorded.append(key)
            raise
        ctype = response.headers.get("content-type", "")
        status = response.status_code
        if "html" in ctype.lower():
            # proxy pages / bot walls are never data: keep only what LiteratureHttp looks at
            wall = b"anubis" in content[:20000].lower() or b"not a bot" in content[:20000].lower()
            content = (
                b"<html><!-- recorded HTML page, body dropped -->"
                + (b" anubis" if wall else b"")
                + b"</html>"
            )
        elif self.sanitize:
            content = sanitize_body(content, ctype, profiles=self.profiles)
        self.store.add(Exchange(key=key, status=status, content_type=ctype, content=content))
        self.recorded.append(key)
        # the live run sees exactly what a replay will see (sanitised body, decoded once)
        headers = [
            (k, v)
            for k, v in response.headers.items()
            if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")
        ]
        return httpx.Response(status, headers=headers, content=content, request=request)

    async def aclose(self) -> None:
        await self.inner.aclose()


class RecordMissingTransport(RecordingTransport):
    """Serves what the fixture already has and records only the requests it lacks (live).

    For a run that adds a few new requests (a new lookup in a runner, a changed query) without
    re-sending everything else, e.g. the dblp keyword searches that cost ~2 minutes each. The
    recorded exchanges stay as they were; the new ones are listed in ``recorded``. A 429 (rate limit,
    OpenAlex's daily credits) is passed on but **not added**: it is no answer, only a gap the next
    ``--record-missing`` run fills (a full ``--record`` keeps it, so a replay fails the same way)."""

    def __init__(
        self,
        store: FixtureStore,
        inner: httpx.AsyncBaseTransport | None = None,
        *,
        sanitize: bool = True,
        profiles: ProfileSpec | None = None,
    ) -> None:
        super().__init__(store, inner, sanitize=sanitize, profiles=profiles)
        self.served: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        key = request_key(request.method, request.url)
        ex = self.store.exchanges.get(key)
        if ex is None or key in self.recorded:
            response = await super().handle_async_request(request)
            if response.status_code == 429 and ex is None:
                self.store.exchanges.pop(key, None)
                self.recorded = [k for k in self.recorded if k != key]
            return response
        self.served.append(key)
        if ex.content_type == TRANSPORT_ERROR:
            raise httpx.ReadTimeout(
                f"recorded transport failure: {ex.content.decode('utf-8', 'replace')}", request=request
            )
        return _response(request, ex)
