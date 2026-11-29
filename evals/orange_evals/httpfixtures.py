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
sanitised before they are written: abstracts (Crossref ``abstract``, OpenAlex
``abstract_inverted_index``, arXiv ``<summary>``) and Crossref reference lists are removed — the
repository must not carry publisher abstracts (see ``evals/README.md``, provenance and licences). The
citation gate does not read them; the novelty lookup's local re-ranking does, so an offline replay
ranks without it (retrieval order) and its recall can differ from a live run's (``evals/README.md``).
``sanitize=False`` keeps them, for scratch recordings outside the repository only (the novelty
diagnosis, ``evals/diagnose_novelty.py``); :meth:`FixtureStore.sanitized` turns such a recording into a
committable fixture.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode

import httpx

__all__ = [
    "SECRET_PARAMS",
    "TRANSPORT_ERROR",
    "Exchange",
    "FixtureMiss",
    "FixtureStore",
    "RecordMissingTransport",
    "RecordingTransport",
    "ReplayTransport",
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

_ATOM_SUMMARY = re.compile(r"(<summary[^>]*>).*?(</summary>)", re.DOTALL)


def _strip_json(node: Any) -> Any:
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if k == "abstract_inverted_index":
                out[k] = None
            elif k in ("abstract", "reference"):
                continue
            else:
                out[k] = _strip_json(v)
        return out
    if isinstance(node, list):
        return [_strip_json(v) for v in node]
    return node


def sanitize_body(content: bytes, content_type: str) -> bytes:
    """Remove abstracts and reference lists (see the module docstring); other bytes unchanged."""
    ctype = content_type.lower()
    if "json" in ctype:
        try:
            data = json.loads(content)
        except (ValueError, UnicodeDecodeError):
            return content
        return json.dumps(_strip_json(data), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if "atom" in ctype or "xml" in ctype:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            return content
        return _ATOM_SUMMARY.sub(r"\1\2", text).encode("utf-8")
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

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "record": "exchange",
            "key": self.key,
            "status": self.status,
            "content_type": self.content_type,
        }
        if self.synthetic:
            out["synthetic"] = True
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

    def sanitized(self, path: Path, *, keys: Iterable[str] | None = None, note: str = "") -> FixtureStore:
        """A copy of this store's exchanges (or of ``keys``) sanitised exactly like a recording
        (:func:`sanitize_body`) — for turning a raw scratch recording (``sanitize=False``, kept outside
        the repository) into a committable fixture. Every exchange stays a recorded one."""
        wanted = set(self.exchanges) if keys is None else set(keys) & set(self.exchanges)
        out = FixtureStore(path=path, header=dict(self.header))
        if note:
            out.header["note"] = note
        for key in sorted(wanted):
            ex = self.exchanges[key]
            content = ex.content if ex.content_type == TRANSPORT_ERROR else sanitize_body(ex.content, ex.content_type)
            out.add(Exchange(key=ex.key, status=ex.status, content_type=ex.content_type, content=content,
                             synthetic=ex.synthetic))
        return out


# --------------------------------------------------------------------------------------------
# transports
# --------------------------------------------------------------------------------------------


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
        self, store: FixtureStore, inner: httpx.AsyncBaseTransport | None = None, *, sanitize: bool = True
    ) -> None:
        self.store = store
        self.inner = inner or httpx.AsyncHTTPTransport(retries=0)
        self.recorded: list[str] = []
        self.sanitize = sanitize
        """``False`` keeps abstracts — only for scratch recordings outside the repository (the novelty
        diagnosis measures the live ranking, which reads abstracts); committed fixtures are always
        sanitised (``tests/test_httpfixtures.py``)."""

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
            content = sanitize_body(content, ctype)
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
        self, store: FixtureStore, inner: httpx.AsyncBaseTransport | None = None, *, sanitize: bool = True
    ) -> None:
        super().__init__(store, inner, sanitize=sanitize)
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
