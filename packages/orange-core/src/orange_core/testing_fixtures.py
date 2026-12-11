"""Pytest plugin with Orange's shared fixtures (enabled by the repository's root ``conftest.py``).

Every test automatically runs isolated (autouse ``_orange_isolation``):

* ``ORANGE_HOME`` points to a fresh temporary directory — nothing touches the real ``~/.orange``;
* ``ORANGE_SECRETS_BACKEND=memory`` and all ``ORANGE_SECRET_*`` variables are cleared — the real
  keyring is never used;
* ``ORANGE_STRICT_REDUCERS=1`` — a reducer exception fails the test instead of being logged;
* ``ORANGE_STRICT_EVENT_PAYLOADS=1`` — ``EventStore.append`` validates every event's ``data`` against
  its registered payload model (:mod:`orange_core.events.payloads`), so the suite checks that the
  models accept what the code really writes, except for tests that opt out explicitly with
  ``monkeypatch.delenv`` (store-mechanics and reducer-robustness tests; ``grep ORANGE_STRICT_EVENT_PAYLOADS``
  lists them);
* ``ORANGE_DOCKER=off`` and ``ORANGE_UV=off`` — optional components never run the real ``docker`` /
  ``uv`` (tests inject a fake command runner), and their workers and managers are reset afterwards;
* the clock override and the i18n locale are reset afterwards.

Fixtures: ``orange_home`` (Path), ``workspace`` (a fresh :class:`~orange_core.workspace.Workspace`,
git disabled), ``fake_runtime`` (empty :class:`~orange_core.testing.FakeRuntime`; add handlers with
``set_handler``), ``secret_store`` (:class:`~orange_core.secrets.SecretStore` on a fresh memory backend).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from orange_core.testing import FakeRuntime

if TYPE_CHECKING:
    from orange_core.secrets import SecretStore
    from orange_core.workspace import Workspace


@pytest.fixture(autouse=True)
def _orange_isolation(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    home = tmp_path_factory.mktemp("orange_home")
    monkeypatch.setenv("ORANGE_HOME", str(home))
    monkeypatch.setenv("ORANGE_SECRETS_BACKEND", "memory")
    monkeypatch.setenv("ORANGE_STRICT_REDUCERS", "1")
    monkeypatch.setenv("ORANGE_STRICT_EVENT_PAYLOADS", "1")
    monkeypatch.setenv("ORANGE_DOCKER", "off")
    monkeypatch.setenv("ORANGE_UV", "off")
    # update checks read a local file that does not exist unless a test writes it: never the network
    monkeypatch.setenv("ORANGE_UPDATE_FEED", str(home / "test-release-feed.json"))
    for name in list(os.environ):
        if name.startswith("ORANGE_SECRET_") or name == "ORANGE_SECRETS_PASSPHRASE":
            monkeypatch.delenv(name, raising=False)
    from orange_core.secrets import MemoryBackend

    MemoryBackend.reset_shared()
    yield home
    from orange_core import i18n
    from orange_core.clock import set_clock
    from orange_core.components import set_default_manager, shutdown_all
    from orange_core.components.pdf import reset_tier1_breakers

    set_clock(None)
    i18n.set_locale(None)
    MemoryBackend.reset_shared()
    shutdown_all()
    set_default_manager(None)
    reset_tier1_breakers()


@pytest.fixture
def orange_home(_orange_isolation: Path) -> Path:
    """The temporary ``ORANGE_HOME`` of this test."""
    return _orange_isolation


@pytest.fixture
def workspace(tmp_path: Path, orange_home: Path) -> Iterator[Workspace]:
    """A freshly initialised workspace in ``tmp_path / "ws"`` (no git, strict reducers)."""
    from orange_core.workspace import init_workspace

    ws = init_workspace(tmp_path / "ws", name="Test workspace", git=False, strict_reducers=True)
    try:
        yield ws
    finally:
        ws.close()


@pytest.fixture
def fake_runtime() -> FakeRuntime:
    return FakeRuntime()


@pytest.fixture
def secret_store() -> SecretStore:
    from orange_core.secrets import MemoryBackend, SecretStore

    return SecretStore(MemoryBackend())
