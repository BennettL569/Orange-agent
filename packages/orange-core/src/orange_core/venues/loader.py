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

Integrity of the built-in layer (plan §5.8 L0, :mod:`~orange_core.venues.manifest`): a built-in file
is loaded only when its SHA-256 matches ``content/kb-venues/SHA256SUMS.json``; a modified or unlisted
file is skipped and listed in :attr:`VenueRegistry.problems` (:attr:`VenueRegistry.integrity` has the
details). Without a manifest the default built-in profiles load but are reported as unverified; an
explicitly passed ``builtin_root`` without a manifest is not checked (tests, tooling).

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
from orange_core.venues.manifest import IntegrityReport, check_integrity, read_manifest
from orange_core.venues.reader import (
    FieldError,
    ProfileReadError,
    describe,
    field_error,
    field_errors,
    number_errors,
    read_bytes,
    strict_load,
)
from orange_core.venues.schema import ProfileKind, VenueProfile, expired_fields

__all__ = [
    "LAYERS",
    "MAX_LAYER_FILES",
    "OWN_LAYERS",
    "BrokenFile",
    "ProfileEntry",
    "VenueRegistry",
    "load_own_file",
    "load_profile_file",
    "validate_profiles",
]

log = logging.getLogger(__name__)

Layer = Literal["builtin", "user", "workspace"]
LAYERS: tuple[Layer, ...] = ("builtin", "user", "workspace")
#: The layers holding the user's own files: strictly read, writable through :mod:`orange_core.venues.own`.
OWN_LAYERS: tuple[Layer, ...] = ("user", "workspace")
#: Profile files read per own layer (the rest is reported).
MAX_LAYER_FILES = 300


class BrokenFile(BaseModel):
    """An own-layer profile file that was skipped, and why (no file content)."""

    model_config = ConfigDict(frozen=True)

    layer: Layer
    file: str
    path: str
    errors: list[FieldError]


class ProfileEntry(BaseModel):
    """A loaded profile and where it came from."""

    model_config = ConfigDict(frozen=True)

    profile: VenueProfile
    layer: Layer
    path: str
    shadowed: tuple[Layer, ...] = ()  # lower layers that defined the same id
    verified: bool | None = None  # built-in file matched SHA256SUMS.json (None: not checked)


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


def load_own_file(path: Path) -> list[VenueProfile]:
    """Parse one file of the user or workspace layer with the strict reader; raises
    :class:`~orange_core.venues.reader.ProfileReadError` (field-level errors, no file content)."""
    return parse_profiles(read_bytes(path))


def parse_profiles(data: bytes | str) -> list[VenueProfile]:
    """The profiles of an own file's content (a mapping or a list of mappings), strictly read."""
    raw = strict_load(data)
    items = raw if isinstance(raw, list) else [raw]
    profiles: list[VenueProfile] = []
    errors: list[FieldError] = []
    for index, item in enumerate(items):
        prefix = f"{index}." if isinstance(raw, list) else ""
        if not isinstance(item, dict):
            errors.append(field_error(prefix.rstrip("."), "not_mapping"))
            continue
        try:
            profile = VenueProfile.model_validate(item)
            found = number_errors(profile.model_dump())
            profiles.append(profile)
        except ValidationError as exc:
            found = field_errors(exc)
        except Exception:  # a validator that trips over an odd value must not stop the other files
            found = [field_error("", "invalid_value")]
        errors.extend(e.model_copy(update={"field": (prefix + e.field).rstrip(".")}) for e in found)
    if errors or not items:
        raise ProfileReadError(errors or [field_error("", "not_mapping")])
    return profiles


def _own_files(root: Path) -> list[Path]:
    """The YAML files directly in an own-layer folder, sorted; never raises."""
    try:
        return _yaml_files(root, recursive=False)
    except OSError:
        return []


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
        self._layers: dict[str, list[ProfileEntry]] = {}  # every definition, highest layer first
        self._loaded_signature: tuple[tuple[str, str, int, int, int], ...] = ()
        self.generation = 0
        """Increased by :meth:`reload`; caches derived from the profiles compare it."""
        self.broken: list[BrokenFile] = []
        self.problems: list[str] = []
        self.integrity: IntegrityReport | None = None  # built-in layer check (None: not checked)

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

    def _load(self, *, quiet: bool = False) -> dict[str, ProfileEntry]:
        if self._entries is not None:
            return self._entries
        entries: dict[str, ProfileEntry] = {}
        signature = self.signature()  # taken first: a change while reading is noticed next time
        problems: list[str] = []
        broken: list[BrokenFile] = []
        layers: dict[str, list[ProfileEntry]] = {}
        integrity: IntegrityReport | None = None

        def skip(layer: Layer, path: Path, errors: list[FieldError]) -> None:
            broken.append(BrokenFile(layer=layer, file=path.name, path=str(path), errors=errors))
            line = f"{path}: {'; '.join(describe(e) for e in errors)}"
            if not quiet:
                log.warning("ignoring invalid venue profile: %s", line)
            problems.append(line)

        for layer, root in self.layer_roots():
            seen_here: dict[str, str] = {}
            verified: set[str] | None = None
            refused: set[str] = set()
            if layer == "builtin":
                integrity, verified, refused, notes = self._check_builtin(root)
                problems.extend(notes)
            # user / workspace layers: only top-level files (``venues/imports/`` holds rank data)
            files = _yaml_files(root, recursive=True) if layer == "builtin" else _own_files(root)
            if layer != "builtin" and len(files) > MAX_LAYER_FILES:
                skip(layer, files[MAX_LAYER_FILES], [field_error("", "too_many_files", limit=MAX_LAYER_FILES)])
                files = files[:MAX_LAYER_FILES]
            for path in files:
                rel = path.relative_to(root).as_posix() if layer == "builtin" else ""
                if rel in refused:
                    continue
                # ids of this file are only registered once the whole file is accepted, so a skipped
                # file never makes a later valid file look like a duplicate
                local: dict[str, str] = {}
                if layer == "builtin":
                    profiles = load_profile_file(path)
                elif layer == "workspace" and not self.inside_workspace(path):
                    skip(layer, path, [field_error("", "file_link")])
                    continue
                else:
                    try:
                        profiles = load_own_file(path)
                    except ProfileReadError as exc:
                        skip(layer, path, exc.errors)
                        continue
                twice = next(
                    (
                        p.id
                        for i, p in enumerate(profiles)
                        if p.id in seen_here or p.id in [q.id for q in profiles[:i]]
                    ),
                    None,
                )
                if twice is not None:
                    other = seen_here.get(twice) or str(path)
                    message = f"{path}: duplicate profile id {twice!r} (also in {other})"
                    if layer == "builtin":
                        raise ProfileInvalid(message, details={"path": str(path), "id": twice})
                    error = field_error("id", "duplicate_id")
                    broken.append(BrokenFile(layer=layer, file=path.name, path=str(path), errors=[error]))
                    if not quiet:
                        log.warning("ignoring invalid venue profile: %s", message)
                    problems.append(message)
                    continue
                local.update({p.id: str(path) for p in profiles})
                seen_here.update(local)
                for profile in profiles:
                    lower = entries.get(profile.id)
                    shadowed: tuple[Layer, ...] = ()
                    if lower is not None:
                        shadowed = (*lower.shadowed, lower.layer)
                    entries[profile.id] = ProfileEntry(
                        profile=profile,
                        layer=layer,
                        path=str(path),
                        shadowed=shadowed,
                        verified=(rel in verified) if verified is not None else None,
                    )
                    layers.setdefault(profile.id, []).insert(0, entries[profile.id])
        self._entries = entries
        self._loaded_signature = signature
        self._layers = layers
        self.broken = broken
        self.problems = problems
        self.integrity = integrity
        return entries

    def _check_builtin(self, root: Path) -> tuple[IntegrityReport | None, set[str] | None, set[str], list[str]]:
        """``(report, verified relpaths | None, refused relpaths, problem lines)`` for the built-in root."""
        manifest = read_manifest(root)
        if manifest is None:
            if self._builtin_root is not None or not root.is_dir():
                return None, None, set(), []  # explicit root (tests, tooling): not checked
            report = IntegrityReport(manifest=False)
            for line in report.problems(root):
                log.warning("%s", line)
            return report, None, set(), report.problems(root)
        report = check_integrity(root, manifest)
        notes = report.problems(root)
        for line in notes:
            log.warning("%s", line)
        return report, set(report.verified), {*report.modified, *report.unlisted}, notes

    def reload(self) -> None:
        """Forget cached profiles (re-read on next access)."""
        self._entries = None
        self.generation += 1

    def refresh(self) -> bool:
        """Reload when the own folders changed since the files were read; returns whether they did."""
        if self._entries is None or self.signature() == self._loaded_signature:
            return False
        self.reload()
        return True

    def load(self, *, quiet: bool = False) -> VenueRegistry:
        """Read the files now (when not already read): :attr:`broken` and :attr:`problems` are current."""
        self._load(quiet=quiet)
        return self

    def layer_root(self, layer: str) -> Path | None:
        """The folder of ``layer`` (``None`` when this registry has no such layer)."""
        return next((root for name, root in self.layer_roots() if name == layer), None)

    def inside_workspace(self, path: Path) -> bool:
        """Whether ``path``, links resolved, stays in the project's profile folder, and the folder itself
        is not reached through a link."""
        root = self.layer_root("workspace")
        if root is None or self._workspace_root is None:
            return False
        try:
            expected = self._workspace_root.resolve() / ".orange" / "venues"
            return root.resolve() == expected and path.resolve().is_relative_to(expected)
        except (OSError, RuntimeError):  # RuntimeError: a link loop
            return False

    def signature(self) -> tuple[tuple[str, str, int, int, int], ...]:
        """``(layer, name, inode, mtime_ns, size)`` of every own profile file: cheap (no reading), and
        different after any change to the folders."""
        out: list[tuple[str, str, int, int, int]] = []
        for layer, root in self.layer_roots():
            if layer == "builtin":
                continue
            for path in _own_files(root):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                out.append((layer, path.name, stat.st_ino, stat.st_mtime_ns, stat.st_size))
        return tuple(out)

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

    def entry(self, ref: str, layer: str | None = None) -> ProfileEntry:
        """Profile plus the layer that won (or the definition of ``layer``); raises
        :class:`VenueNotFound`."""
        winner = self._load()[self.resolve_id(ref)]
        if layer is None:
            return winner
        found = next((e for e in self._layers.get(winner.profile.id, [winner]) if e.layer == layer), None)
        if found is None:
            raise VenueNotFound(
                f"layer {layer!r} does not define {winner.profile.id!r}",
                details={"id": winner.profile.id, "layer": layer},
            )
        return found

    def layers_of(self, ref: str) -> list[ProfileEntry]:
        """Every definition of the id, highest layer first; raises :class:`VenueNotFound`."""
        winner = self.entry(ref)
        return list(self._layers.get(winner.profile.id, [winner]))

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
