"""Layered venue-profile registry (plan §5.4 item 1, D11a).

Layers, lowest to highest priority:

1. ``builtin`` — ``content/kb-venues/**/*.yaml`` (shipped with Orange);
2. ``user`` — ``~/.orange/venues/*.yaml`` (``ORANGE_HOME``);
3. ``workspace`` — ``<workspace>/.orange/venues/*.yaml``.

A profile id defined in a higher layer replaces the lower one entirely; :meth:`VenueRegistry.entry`
records which layer won and which layers it shadowed. A YAML file holds one profile (a mapping) or a
list of profiles. Broken built-in profiles raise :class:`~orange_core.venues.errors.ProfileInvalid`
(they are tested in CI); broken user / workspace files are logged, skipped and listed in
:attr:`VenueRegistry.problems`.

Ids are ``tier/<slug>`` or ``venue/<slug>``; :meth:`VenueRegistry.get` also accepts a bare slug
(``neurips`` → ``venue/neurips``, then ``tier/neurips``) because ``orange.toml`` targets are often
written that way.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from orange_core.venues.errors import ProfileInvalid, VenueNotFound
from orange_core.venues.schema import ProfileKind, VenueProfile, expired_fields

__all__ = [
    "LAYERS",
    "ProfileEntry",
    "VenueRegistry",
    "load_profile_file",
    "validate_profiles",
]

log = logging.getLogger(__name__)

Layer = Literal["builtin", "user", "workspace"]
LAYERS: tuple[Layer, ...] = ("builtin", "user", "workspace")


class ProfileEntry(BaseModel):
    """A loaded profile and where it came from."""

    model_config = ConfigDict(frozen=True)

    profile: VenueProfile
    layer: Layer
    path: str
    shadowed: tuple[Layer, ...] = ()  # lower layers that defined the same id


def _format_validation(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, e['loc'])) or '<root>'}: {e['msg']}" for e in exc.errors(include_url=False)
    )


def load_profile_file(path: Path) -> list[VenueProfile]:
    """Parse one YAML file (a mapping or a list of mappings); raises :class:`ProfileInvalid`."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileInvalid(f"{path}: cannot read ({exc})", details={"path": str(path)}) from exc
    except yaml.YAMLError as exc:
        raise ProfileInvalid(f"{path}: invalid YAML ({exc})", details={"path": str(path)}) from exc
    items = raw if isinstance(raw, list) else [raw]
    profiles: list[VenueProfile] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ProfileInvalid(
                f"{path}: entry {index} must be a mapping", details={"path": str(path), "index": index}
            )
        try:
            profiles.append(VenueProfile.model_validate(item))
        except ValidationError as exc:
            raise ProfileInvalid(
                f"{path}: {_format_validation(exc)}", details={"path": str(path), "index": index}
            ) from exc
    return profiles


def _yaml_files(root: Path, *, recursive: bool) -> list[Path]:
    if not root.is_dir():
        return []
    pattern = "**/*" if recursive else "*"
    files = [p for ext in ("yaml", "yml") for p in root.glob(f"{pattern}.{ext}") if p.is_file()]
    return sorted(files)


class VenueRegistry:
    """Layered lookup of venue / tier profiles.

    ``builtin_root``: ``None`` → ``content/kb-venues``. ``user_root``: ``None`` → ``~/.orange/venues``,
    ``False`` → no user layer. ``workspace_root``: the workspace directory (its ``.orange/venues`` is
    the top layer) or ``None``.
    """

    def __init__(
        self,
        workspace_root: Path | None = None,
        *,
        builtin_root: Path | None = None,
        user_root: Path | Literal[False] | None = None,
    ) -> None:
        self._workspace_root = Path(workspace_root) if workspace_root is not None else None
        self._builtin_root = builtin_root
        self._user_root = user_root
        self._entries: dict[str, ProfileEntry] | None = None
        self.problems: list[str] = []

    @classmethod
    def for_workspace(cls, workspace: object, **kwargs: object) -> VenueRegistry:
        """Registry for an open :class:`~orange_core.workspace.Workspace` (uses ``workspace.root``)."""
        root = getattr(workspace, "root", workspace)
        return cls(Path(str(root)), **kwargs)  # type: ignore[arg-type]

    # --- layers ----------------------------------------------------------------------------------
    def layer_roots(self) -> list[tuple[Layer, Path]]:
        """``(layer, directory)`` pairs from lowest to highest priority (directories may not exist)."""
        roots: list[tuple[Layer, Path]] = []
        if self._builtin_root is not None:
            roots.append(("builtin", Path(self._builtin_root)))
        else:
            from orange_core.resources import venues_root

            roots.append(("builtin", venues_root()))
        if self._user_root is None:
            from orange_core.paths import orange_home

            roots.append(("user", orange_home(create=False) / "venues"))
        elif self._user_root is not False:
            roots.append(("user", Path(self._user_root)))
        if self._workspace_root is not None:
            roots.append(("workspace", self._workspace_root / ".orange" / "venues"))
        return roots

    def _load(self) -> dict[str, ProfileEntry]:
        if self._entries is not None:
            return self._entries
        entries: dict[str, ProfileEntry] = {}
        problems: list[str] = []
        for layer, root in self.layer_roots():
            seen_here: dict[str, str] = {}
            # user / workspace layers: only top-level files (``venues/imports/`` holds rank data)
            for path in _yaml_files(root, recursive=layer == "builtin"):
                # ids of this file are only registered once the whole file is accepted, so a skipped
                # file never makes a later valid file look like a duplicate
                local: dict[str, str] = {}
                try:
                    profiles = load_profile_file(path)
                    for profile in profiles:
                        other = seen_here.get(profile.id) or local.get(profile.id)
                        if other is not None:
                            raise ProfileInvalid(
                                f"{path}: duplicate profile id {profile.id!r} (also in {other})",
                                details={"path": str(path), "id": profile.id},
                            )
                        local[profile.id] = str(path)
                except ProfileInvalid as exc:
                    if layer == "builtin":
                        raise
                    log.warning("ignoring invalid venue profile: %s", exc.message)
                    problems.append(exc.message)
                    continue
                seen_here.update(local)
                for profile in profiles:
                    lower = entries.get(profile.id)
                    shadowed: tuple[Layer, ...] = ()
                    if lower is not None:
                        shadowed = (*lower.shadowed, lower.layer)
                    entries[profile.id] = ProfileEntry(
                        profile=profile, layer=layer, path=str(path), shadowed=shadowed
                    )
        self._entries = entries
        self.problems = problems
        return entries

    def reload(self) -> None:
        """Forget cached profiles (re-read on next access)."""
        self._entries = None

    # --- lookup ----------------------------------------------------------------------------------
    def resolve_id(self, ref: str) -> str:
        """Canonical id for ``ref`` (exact id, or bare slug → ``venue/<slug>`` then ``tier/<slug>``).

        Case-insensitive (profile ids are lower-case by schema). When nothing matches,
        :class:`VenueNotFound` lists ids starting with ``ref`` in ``details["candidates"]`` (e.g.
        ``ccf-a`` → the three ``tier/ccf-a-*`` profiles).
        """
        entries = self._load()
        original = ref
        ref = ref.strip().casefold()
        if ref in entries:
            return ref
        if "/" not in ref:
            for kind in (ProfileKind.VENUE, ProfileKind.TIER):
                candidate = f"{kind.value}/{ref}"
                if candidate in entries:
                    return candidate
        candidates = (
            sorted(i for i in entries if i.startswith(ref) or i.split("/", 1)[1].startswith(ref))
            if ref
            else []
        )
        raise VenueNotFound(
            f"unknown venue profile {original!r}", details={"id": original, "candidates": candidates[:10]}
        )

    def has(self, ref: str) -> bool:
        try:
            self.resolve_id(ref)
        except VenueNotFound:
            return False
        return True

    def entry(self, ref: str) -> ProfileEntry:
        """Profile plus the layer that won; raises :class:`VenueNotFound`."""
        return self._load()[self.resolve_id(ref)]

    def get(self, ref: str) -> VenueProfile:
        """The profile for ``ref``; raises :class:`VenueNotFound`."""
        return self.entry(ref).profile

    def layer_of(self, ref: str) -> Layer:
        return self.entry(ref).layer

    def ids(self) -> list[str]:
        return sorted(self._load())

    def entries(self) -> list[ProfileEntry]:
        entries = self._load()
        return [entries[i] for i in sorted(entries)]

    def list(self, kind: ProfileKind | str | None = None) -> list[VenueProfile]:
        """All profiles sorted by id, optionally only ``tier`` or ``venue`` profiles."""
        wanted = ProfileKind(kind) if kind is not None else None
        return [e.profile for e in self.entries() if wanted is None or e.profile.kind == wanted]

    def search(
        self, text: str, *, kind: ProfileKind | str | None = None, limit: int = 20
    ) -> list[VenueProfile]:
        """Profiles matching ``text`` (case-insensitive), best matches first.

        Scoring: exact id / slug / ISSN > name or system-tier match > all words found in name, scope
        summary or topics. Every whitespace-separated word must occur somewhere for a hit.
        """
        query = text.strip().casefold()
        if not query:
            return self.list(kind)[:limit]
        words = [w for w in re.split(r"\s+", query) if w]
        scored: list[tuple[int, str, VenueProfile]] = []
        for profile in self.list(kind):
            names = [profile.name.en.casefold(), (profile.name.zh or "").casefold()]
            ids = {profile.id.casefold(), profile.slug.casefold()}
            issns = {x.casefold() for x in (profile.issn, profile.eissn) if x}
            ranks = {f"{s}-{r.tier}".casefold() for s, r in profile.systems.items()}
            ranks |= {f"{s} {r.tier}".casefold() for s, r in profile.systems.items()}
            haystack = " ".join(
                [
                    *names,
                    *ids,
                    *issns,
                    *ranks,
                    profile.scope.summary.en.casefold(),
                    (profile.scope.summary.zh or "").casefold(),
                    *(t.casefold() for t in profile.scope.topics),
                    profile.venue_type.value,
                    profile.discipline.value,
                ]
            )
            if query in ids or query in issns:
                score = 100
            elif any(query == n for n in names if n):
                score = 90
            elif query in ranks or any(query in n for n in names if n):
                score = 70
            elif all(w in haystack for w in words):
                score = 40 + sum(10 for w in words if any(w in n for n in names if n))
            else:
                continue
            scored.append((score, profile.id, profile))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [p for _, _, p in scored[:limit]]

    # --- maintenance -----------------------------------------------------------------------------
    def expired(self, now: datetime | date) -> dict[str, list[str]]:
        """``{profile id: [stale fields]}`` for every profile with expired data (§5.21)."""
        out: dict[str, list[str]] = {}
        for profile in self.list():
            fields = expired_fields(profile, now)
            if fields:
                out[profile.id] = fields
        return out


def validate_profiles(root: Path | None = None) -> list[str]:
    """Validate every YAML file under ``root`` (default: built-in ``content/kb-venues``); returns
    problems (empty when all files are valid and ids are unique)."""
    if root is None:
        from orange_core.resources import venues_root

        root = venues_root()
    problems: list[str] = []
    seen: dict[str, Path] = {}
    for path in _yaml_files(root, recursive=True):
        try:
            profiles: Iterable[VenueProfile] = load_profile_file(path)
        except ProfileInvalid as exc:
            problems.append(exc.message)
            continue
        for profile in profiles:
            if profile.id in seen:
                problems.append(f"{path}: duplicate profile id {profile.id!r} (also in {seen[profile.id]})")
            seen[profile.id] = path
    return problems
