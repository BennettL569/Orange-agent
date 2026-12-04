"""Version numbers of Orange releases: a PEP 440 subset, compared without third-party packages.

Accepted: ``N(.N)*`` with an optional pre-release (``aN`` / ``bN`` / ``rcN``; ``alpha``, ``beta``, ``c``,
``pre``, ``preview`` and ``-`` / ``.`` / ``_`` separators are normalized), ``.postN`` and ``.devN``, and a
leading ``v`` (release tags are ``vX.Y.Z``). Anything else is not a version (:func:`parse_version` returns
``None``), so a tag such as ``nightly`` is ignored by the release feed.

Ordering follows PEP 440: ``0.2.0.dev1 < 0.2.0a1 < 0.2.0b1 < 0.2.0rc1 < 0.2.0 < 0.2.0.post1``, and
trailing zeros do not count (``0.2 == 0.2.0``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = ["Version", "parse_version"]

_PRE_LABELS = {
    "a": "a",
    "alpha": "a",
    "b": "b",
    "beta": "b",
    "c": "rc",
    "rc": "rc",
    "pre": "rc",
    "preview": "rc",
}
_PRE_ORDER = {"a": 0, "b": 1, "rc": 2}

_VERSION_RE = re.compile(
    r"""
    ^v?
    (?P<release>\d+(?:\.\d+)*)
    (?:[-_.]?(?P<pre_l>alpha|beta|preview|pre|rc|a|b|c)[-_.]?(?P<pre_n>\d*))?
    (?:[-_.]?post[-_.]?(?P<post>\d*))?
    (?:[-_.]?dev[-_.]?(?P<dev>\d*))?
    $
    """,
    re.IGNORECASE | re.VERBOSE,
)


@dataclass(frozen=True)
class Version:
    """A parsed version; compare with ``<`` / ``==`` (by :attr:`key`, not by text)."""

    text: str
    release: tuple[int, ...]
    pre: tuple[str, int] | None = None
    post: int | None = None
    dev: int | None = None
    key: tuple[object, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        release = list(self.release)
        while len(release) > 1 and release[-1] == 0:
            release.pop()
        if self.pre is None and self.post is None and self.dev is not None:
            pre_key: tuple[int, int] = (-1, 0)  # 1.0.dev1 sorts before 1.0a1
        elif self.pre is None:
            pre_key = (3, 0)
        else:
            pre_key = (_PRE_ORDER[self.pre[0]], self.pre[1])
        post_key = -1 if self.post is None else self.post
        dev_key = float("inf") if self.dev is None else float(self.dev)
        object.__setattr__(self, "key", (tuple(release), pre_key, post_key, dev_key))

    @property
    def is_prerelease(self) -> bool:
        """An alpha, beta, release candidate or development release (only offered on the beta channel)."""
        return self.pre is not None or self.dev is not None

    @property
    def public(self) -> str:
        """Normalized text without the ``v`` (``0.2.0b1``)."""
        text = ".".join(str(n) for n in self.release)
        if self.pre is not None:
            text += f"{self.pre[0]}{self.pre[1]}"
        if self.post is not None:
            text += f".post{self.post}"
        if self.dev is not None:
            text += f".dev{self.dev}"
        return text

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Version) and self.key == other.key

    def __hash__(self) -> int:
        return hash(self.key)

    def __lt__(self, other: Version) -> bool:
        return self.key < other.key

    def __le__(self, other: Version) -> bool:
        return self.key <= other.key

    def __gt__(self, other: Version) -> bool:
        return self.key > other.key

    def __ge__(self, other: Version) -> bool:
        return self.key >= other.key

    def __str__(self) -> str:
        return self.public


def parse_version(text: object) -> Version | None:
    """The version in ``text`` (``"v0.2.0b1"`` → 0.2.0b1), or ``None`` when it is not one."""
    if not isinstance(text, str):
        return None
    match = _VERSION_RE.match(text.strip())
    if match is None:
        return None
    release = tuple(int(part) for part in match.group("release").split("."))
    pre = None
    if match.group("pre_l"):
        pre = (_PRE_LABELS[match.group("pre_l").lower()], int(match.group("pre_n") or 0))
    post = None if match.group("post") is None else int(match.group("post") or 0)
    dev = None if match.group("dev") is None else int(match.group("dev") or 0)
    return Version(text=text.strip(), release=release, pre=pre, post=post, dev=dev)
