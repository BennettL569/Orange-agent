"""The LiteratureService an eval run uses: live, recording, or replaying recorded fixtures.

* ``live``   — the real APIs (polite rate limits of :mod:`orange_core.literature.http`, no contact
  address, no API key: nothing personal is sent);
* ``record`` — live, and every exchange is written to ``evals/fixtures/http/<set>.<privacy>.jsonl``;
* ``record-missing`` — the file answers what it has; only the requests it lacks go live and are
  added (``--record-missing``);
* ``replay`` — no network: requests are answered from that file (``--offline``, CI).

The on-disk HTTP cache of Orange is switched off (an eval must see the services, or the recording,
not a stale cache), and the OpenAlex credit counter is kept in the run's scratch directory instead of
``~/.orange``.

A sanitised recording of a set with idea cards (the novelty sets) keeps, in place of every abstract,
its profile over the set's card terms (:func:`set_vocabulary`, ``httpfixtures.ProfileSpec``), so its
replay orders works exactly like the live run; :meth:`EvalLiterature.check_card` tells whether a
replayed card is covered.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from orange_core import __version__ as orange_core_version
from orange_core.literature import LiteratureHttp, LiteratureService, LiteratureSettings, RateLimiterRegistry
from orange_core.literature.http import CORE_SOURCES, RATE_INTERVALS, OpenAlexUsageStore
from orange_core.literature.usage import LiteratureUsageStore

from orange_evals import adapters
from orange_evals.datasets import EVALS_DIR, load_set
from orange_evals.httpfixtures import (
    FixtureStore,
    ProfileSpec,
    RecordingTransport,
    RecordMissingTransport,
    ReplayTransport,
)

__all__ = [
    "FIXTURES_DIR",
    "EvalLiterature",
    "LiteratureMode",
    "Privacy",
    "fixture_path",
    "open_literature",
    "set_vocabulary",
]

FIXTURES_DIR = EVALS_DIR / "fixtures" / "http"


class _FixtureFirstUsage(OpenAlexUsageStore):
    """``--record-missing``: the fixture answers most OpenAlex requests, so the local credit gate of
    :class:`~orange_core.literature.http.LiteratureHttp` (which refuses a request whose cost exceeds the
    credits the last live response reported) must not refuse them — it runs before the transport and
    would turn a fixture-held search into ``credits_exhausted`` once a few live calls used the budget
    up, changing the run (and what it records) from then on. OpenAlex itself answers a live request
    beyond the budget with 429, which :class:`RecordMissingTransport` does not add to the fixture."""

    def remaining(self, *, account: str, now: datetime | None = None) -> int | None:
        return None
LiteratureMode = Literal["live", "record", "record-missing", "replay"]
Privacy = Literal["keywords_only", "full"]


def fixture_path(set_name: str, privacy: Privacy = "keywords_only", directory: Path | None = None) -> Path:
    return (directory or FIXTURES_DIR) / f"{set_name}.{privacy}.jsonl"


def set_vocabulary(set_name: str) -> frozenset[str] | None:
    """The card terms of a gold set's idea cards (:func:`adapters.idea_vocabulary` of every item): what
    its fixture's abstract profiles keep. ``None`` for a set without idea cards (its abstracts are
    dropped: no ranking reads them) or a name that is not a gold set."""
    try:
        items = load_set(set_name).items
    except (FileNotFoundError, KeyError, ValueError):
        return None
    cards = [it.idea.as_card() for it in items if getattr(it, "idea", None) is not None]
    if not cards:
        return None
    return frozenset().union(*(adapters.idea_vocabulary(card) for card in cards))


async def _no_sleep(_seconds: float) -> None:
    return None


@dataclass
class EvalLiterature:
    service: LiteratureService
    mode: LiteratureMode
    privacy: Privacy
    set_name: str
    client: httpx.AsyncClient
    store: FixtureStore | None = None
    transport: ReplayTransport | RecordingTransport | None = None
    usage: OpenAlexUsageStore | None = None
    extra_header: dict[str, Any] = field(default_factory=dict)
    profiles: ProfileSpec | None = None
    """How this recording keeps abstracts (``None``: dropped; not used by a replay)."""
    uncovered: set[str] = field(default_factory=set)
    """Card terms of the replayed cards that the fixture's profiles do not keep (:meth:`check_card`)."""
    cards_checked: int = 0

    @property
    def misses(self) -> list[str]:
        return list(self.transport.misses) if isinstance(self.transport, ReplayTransport) else []

    @property
    def http(self) -> LiteratureHttp:
        return self.service.http

    def check_card(self, card: dict[str, Any]) -> list[str]:
        """Replay: the terms of ``card``'s local ordering that the fixture's abstract profiles do not keep
        (none: the replay orders the works exactly like the live run). Collected for the report."""
        if self.mode != "replay" or self.store is None:
            return []
        self.cards_checked += 1
        missing = self.store.uncovered_terms(adapters.idea_vocabulary(card))
        self.uncovered.update(missing)
        return missing

    async def aclose(self) -> None:
        await self.service.aclose()
        await self.client.aclose()
        if self.mode == "record" and self.store is not None:
            note = "recorded by evals/run.py --record; abstracts, reference lists and contact data stripped"
            if self.profiles is not None:
                note += "; each abstract replaced by its profile over the set's card terms (salted hashes)"
            header: dict[str, Any] = {
                "set": self.set_name,
                "privacy": self.privacy,
                "orange_core": orange_core_version,
                "note": note,
                **self.extra_header,
            }
            if self.store.profile_header is not None:
                header["abstract_profiles"] = self.store.profile_header
            self.store.save(header=header)
        elif (
            self.mode == "record-missing"
            and self.store is not None
            and isinstance(self.transport, RecordMissingTransport)
        ):
            added = len(set(self.transport.recorded))
            if added:
                header = dict(self.store.header)
                header.setdefault("set", self.set_name)
                header.setdefault("privacy", self.privacy)
                stamp = datetime.now(UTC).replace(microsecond=0).isoformat()
                header["amended"] = [
                    *header.get("amended", []),
                    f"{stamp}: {added} missing exchange(s) recorded live by evals/run.py --record-missing "
                    f"(orange_core {orange_core_version})",
                ]
                pending = {k: v for k, v in self.not_recorded.items() if k not in self.store.exchanges}
                if pending:
                    header["not_recorded"] = pending
                else:
                    header.pop("not_recorded", None)
                self.store.save(header=header)

    @property
    def not_recorded(self) -> dict[str, str]:
        """Requests the fixture's header declares it could not record (key → why, e.g. OpenAlex's daily
        credits ran out): a replay misses them knowingly, and the report says so. Any other miss is a
        broken fixture (``tests/test_runner.py``); ``--record-missing`` fetches them and clears the
        declaration."""
        value = (self.store.header.get("not_recorded") if self.store is not None else None) or {}
        return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}

    def notes(self) -> list[str]:
        """Report notes about the replay: declared, unrecorded requests that it missed, and a local
        ordering it could not reproduce (no abstract profiles, or profiles that miss card terms)."""
        out: list[str] = []
        declared = self.not_recorded
        hit = sorted({m for m in self.misses if m in declared})
        if hit:
            reasons = sorted({declared[k] for k in hit})
            out.append(
                f"{len(hit)} request(s) of this replay were never recorded ({'; '.join(reasons)}): the "
                "replay answers them as unavailable, so their results are missing from the pool; record "
                "them with evals/run.py --record-missing"
            )
        head = self.store.profile_header if self.store is not None else None
        if self.mode == "replay" and self.cards_checked:
            if head is None:
                out.append(
                    "this fixture carries no abstract profiles: the local ordering cannot read any abstract "
                    "in this replay (retrieval order for every work), so the ranking is not the live one; "
                    "re-record the set (evals/run.py <set> --record)"
                )
            elif self.uncovered:
                out.append(
                    f"the fixture's abstract profiles miss {len(self.uncovered)} term(s) of the replayed "
                    "cards (a card changed since the recording): the local ordering is not exactly the "
                    "live one; re-record the set"
                )
            if head is not None and head.get("incomplete"):
                out.append(f"abstract profiles incomplete: {head['incomplete']}")
        return out

    def describe(self) -> dict[str, Any]:
        out: dict[str, Any] = {"mode": self.mode, "privacy": self.privacy, "sources": list(CORE_SOURCES)}
        if self.store is not None:
            out["fixture"] = str(self.store.path)
            out["fixture_recorded"] = self.store.header.get("recorded")
            if self.mode in ("replay", "record-missing"):
                out["fixture_digest"] = self.store.digest()
                replaces = self.store.header.get("replaces")
                if isinstance(replaces, dict) and replaces:
                    # recordings this one replaces on purpose (digest → why): gates.compare_to_baseline
                    out["fixture_replaces"] = {str(k): str(v) for k, v in replaces.items()}
        if self.store is not None and self.mode in ("replay", "record-missing"):
            head = self.store.profile_header
            out["abstract_profiles"] = (
                None
                if head is None
                else {
                    "version": head.get("v"),
                    "vocabulary": len(head.get("vocabulary") or ()),
                    "incomplete": bool(head.get("incomplete")),
                }
            )
            if self.mode == "replay":
                out["abstract_profile_uncovered_terms"] = len(self.uncovered)
        if isinstance(self.transport, RecordMissingTransport):
            out["recorded_missing"] = len(set(self.transport.recorded))
        if self.mode == "replay":
            out["fixture_misses"] = len(self.misses)
            declared = self.not_recorded
            out["fixture_misses_declared"] = len({m for m in self.misses if m in declared})
            out["fixture_misses_undeclared"] = len({m for m in self.misses if m not in declared})
            if self.misses:
                out["fixture_miss_keys"] = self.misses[:20]
            if isinstance(self.transport, ReplayTransport):
                out["synthetic_exchanges_served"] = len(self.transport.synthetic_served)
        return out


def open_literature(
    set_name: str,
    mode: LiteratureMode,
    *,
    scratch: Path,
    privacy: Privacy = "keywords_only",
    fixtures_dir: Path | None = None,
    sanitize: bool = True,
    sources: list[str] | None = None,
    vocabulary: frozenset[str] | None = None,
) -> EvalLiterature:
    """Build the literature service of one eval set (see the module docstring).

    ``sanitize=False`` records responses with their abstracts (scratch fixtures of the novelty
    diagnosis only, never a committed fixture); ``sources`` restricts the enabled services (default:
    all of them). ``vocabulary``: the terms the abstract profiles of a sanitised recording keep
    (default: :func:`set_vocabulary` of the set; a set without idea cards gets no profiles)."""
    store: FixtureStore | None = None
    transport: ReplayTransport | RecordingTransport | None = None
    usage: OpenAlexUsageStore | None = None
    profiles: ProfileSpec | None = None
    path = fixture_path(set_name, privacy, fixtures_dir)
    if mode in ("record", "record-missing") and sanitize:
        terms = set_vocabulary(set_name) if vocabulary is None else vocabulary
        if terms:
            profiles = FixtureStore.load(path).profile_spec(terms)
    if mode == "replay":
        if not path.exists():
            raise FileNotFoundError(
                f"no recorded fixture for {set_name} ({privacy}): {path}. Record it with "
                f"'uv run python evals/run.py {set_name} --record'."
            )
        store = FixtureStore.load(path)
        transport = ReplayTransport(store)
        limiters = RateLimiterRegistry({k: 0.0 for k in RATE_INTERVALS}, backoff_enabled=False)
        sleep, retries = _no_sleep, 0
    elif mode == "record":
        store = FixtureStore.load(path)  # re-recording updates / extends the existing file
        transport = RecordingTransport(store, sanitize=sanitize, profiles=profiles)
        limiters, sleep, retries = None, None, 3
    elif mode == "record-missing":
        store = FixtureStore.load(path)
        transport = RecordMissingTransport(store, sanitize=sanitize, profiles=profiles)
        limiters, sleep, retries = None, None, 3
        usage = _FixtureFirstUsage(scratch / "openalex_usage.json")
    else:
        limiters, sleep, retries = None, None, 3
    client = httpx.AsyncClient(transport=transport, timeout=30.0, follow_redirects=True)
    scratch.mkdir(parents=True, exist_ok=True)
    http = LiteratureHttp(
        client=client,
        mailto=None,
        use_cache=False,
        limiters=limiters,
        sleep=sleep,
        max_retries=retries,
        usage_store=usage or OpenAlexUsageStore(scratch / "openalex_usage.json"),
        # replayed and recorded requests never count as the user's usage today
        service_usage=LiteratureUsageStore(scratch / "literature_usage.json"),
    )
    service = LiteratureService(
        http, LiteratureSettings(sources=list(sources or CORE_SOURCES), external_search=privacy)
    )
    return EvalLiterature(
        service=service,
        mode=mode,
        privacy=privacy,
        set_name=set_name,
        client=client,
        store=store,
        transport=transport,
        profiles=profiles,
    )
