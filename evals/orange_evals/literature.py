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
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from orange_core import __version__ as orange_core_version
from orange_core.literature import LiteratureHttp, LiteratureService, LiteratureSettings, RateLimiterRegistry
from orange_core.literature.http import RATE_INTERVALS, SERVICES, OpenAlexUsageStore

from orange_evals.datasets import EVALS_DIR
from orange_evals.httpfixtures import (
    FixtureStore,
    RecordingTransport,
    RecordMissingTransport,
    ReplayTransport,
)

__all__ = ["FIXTURES_DIR", "EvalLiterature", "LiteratureMode", "Privacy", "fixture_path", "open_literature"]

FIXTURES_DIR = EVALS_DIR / "fixtures" / "http"
LiteratureMode = Literal["live", "record", "record-missing", "replay"]
Privacy = Literal["keywords_only", "full"]


def fixture_path(set_name: str, privacy: Privacy = "keywords_only", directory: Path | None = None) -> Path:
    return (directory or FIXTURES_DIR) / f"{set_name}.{privacy}.jsonl"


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
    extra_header: dict[str, Any] = field(default_factory=dict)

    @property
    def misses(self) -> list[str]:
        return list(self.transport.misses) if isinstance(self.transport, ReplayTransport) else []

    @property
    def http(self) -> LiteratureHttp:
        return self.service.http

    async def aclose(self) -> None:
        await self.service.aclose()
        await self.client.aclose()
        if self.mode == "record" and self.store is not None:
            self.store.save(
                header={
                    "set": self.set_name,
                    "privacy": self.privacy,
                    "orange_core": orange_core_version,
                    "note": "recorded by evals/run.py --record; abstracts and reference lists stripped",
                    **self.extra_header,
                }
            )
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
                self.store.save(header=header)

    def describe(self) -> dict[str, Any]:
        out: dict[str, Any] = {"mode": self.mode, "privacy": self.privacy, "sources": list(SERVICES)}
        if self.store is not None:
            out["fixture"] = str(self.store.path)
            out["fixture_recorded"] = self.store.header.get("recorded")
            if self.mode in ("replay", "record-missing"):
                out["fixture_digest"] = self.store.digest()
        if isinstance(self.transport, RecordMissingTransport):
            out["recorded_missing"] = len(set(self.transport.recorded))
        if self.mode == "replay":
            out["fixture_misses"] = len(self.misses)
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
) -> EvalLiterature:
    """Build the literature service of one eval set (see the module docstring).

    ``sanitize=False`` records responses with their abstracts (scratch fixtures of the novelty
    diagnosis only, never a committed fixture); ``sources`` restricts the enabled services (default:
    all of them)."""
    store: FixtureStore | None = None
    transport: ReplayTransport | RecordingTransport | None = None
    path = fixture_path(set_name, privacy, fixtures_dir)
    if mode == "replay":
        if not path.exists():
            raise FileNotFoundError(
                f"no recorded fixture for {set_name} ({privacy}): {path}. Record it with "
                f"'uv run python evals/run.py {set_name} --record'."
            )
        store = FixtureStore.load(path)
        transport = ReplayTransport(store)
        limiters = RateLimiterRegistry({k: 0.0 for k in RATE_INTERVALS})
        sleep, retries = _no_sleep, 0
    elif mode == "record":
        store = FixtureStore.load(path)  # re-recording updates / extends the existing file
        transport = RecordingTransport(store, sanitize=sanitize)
        limiters, sleep, retries = None, None, 3
    elif mode == "record-missing":
        store = FixtureStore.load(path)
        transport = RecordMissingTransport(store, sanitize=sanitize)
        limiters, sleep, retries = None, None, 3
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
        usage_store=OpenAlexUsageStore(scratch / "openalex_usage.json"),
    )
    service = LiteratureService(
        http, LiteratureSettings(sources=list(sources or SERVICES), external_search=privacy)
    )
    return EvalLiterature(
        service=service,
        mode=mode,
        privacy=privacy,
        set_name=set_name,
        client=client,
        store=store,
        transport=transport,
    )
