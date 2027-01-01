"""The user's own venue profiles (plan §5.4, §5.21, M2-08): all rules and all writing.

Own profiles are the YAML files of the ``user`` (``~/.orange/venues``) and ``workspace``
(``<project>/.orange/venues``) layers; :class:`~orange_core.venues.loader.VenueRegistry` reads them.
Built-in profiles (``content/``) are never written.

Writing: a file lock, a revision check (the first 16 hex of the SHA-256 of the file's bytes),
validation, an atomic replace, never through a symbolic link. A profile lives in the file that defines
it, else ``<kind>-<slug>.yaml``; ids are checked by the schema, so the path stays in the folder.

Own profiles are untrusted data: :func:`import_text` drops somebody else's "own statement" entries, and
:func:`prompt_view` makes the one-line, length-limited, escaped copy that reaches the models.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import tempfile
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from orange_core.i18n import t
from orange_core.venues.errors import (
    ProfileBuiltin,
    ProfileCollision,
    ProfileConflict,
    ProfileFileLink,
    ProfileInvalid,
    ProfilesBusy,
    ProfileSharedFile,
    VenueNotFound,
)
from orange_core.venues.loader import (
    LAYERS,
    OWN_LAYERS,
    ProfileEntry,
    VenueRegistry,
    parse_profiles,
)
from orange_core.venues.reader import (
    MAX_PROFILE_BYTES,
    FieldError,
    ProfileReadError,
    field_error,
    field_error_text,
    field_errors,
    number_errors,
    read_bytes,
    strict_load,
)
from orange_core.venues.schema import (
    EvidenceBar,
    VenueProfile,
    VenueType,
    expired_fields,
)

__all__ = [
    "OWN_LAYERS",
    "CheckResult",
    "DeleteResult",
    "SaveResult",
    "check_profile",
    "delete_file",
    "delete_profile",
    "draft_blank",
    "draft_copy",
    "draft_openalex",
    "export_text",
    "field_error_text",
    "file_revision",
    "import_text",
    "invalid",
    "profile_digest",
    "prompt_view",
    "read_file",
    "save_file_text",
    "save_profile",
    "suggest_id",
    "unconfirmed_fields",
    "usage",
    "workspace_uses",
]

log = logging.getLogger(__name__)

LOCK_TIMEOUT_S = 10.0
MAX_ID = 80
_FILE_NAME = re.compile(r"^[^/\\\x00]{1,200}\.(yaml|yml)$")
_LOCK_NAME = ".profiles.lock"
_URL = re.compile(r"^https?://\S+$")


# --------------------------------------------------------------------------------------------
# what is confirmed, and the content digest
# --------------------------------------------------------------------------------------------

_PLAIN_FIELDS = (
    "scope",
    "article_types",
    "contribution_types",
    "length",
    "template",
    "languages",
    "review_criteria",
    "evidence_bar",
    "weights",
    "acceptance_rate",
    "review_cycle",
    "author_names",
    "apc",
    "ai_policy",
    "warnings",
)
_BY_SUB_FIELD = frozenset({"length", "evidence_bar", "weights", "apc"})


def _set_sub_fields(value: Any) -> list[str]:
    if isinstance(value, dict):  # weights
        return [str(getattr(k, "value", k)) for k in value]
    defaults = type(value)()
    return [n for n in type(value).model_fields if getattr(value, n) != getattr(defaults, n)]


def _is_url(text: str | None) -> bool:
    return bool(text) and _URL.match(str(text)) is not None


def unconfirmed_fields(profile: VenueProfile) -> list[str]:
    """Fields holding a rule or a number that no source confirms (sorted): a field that is set is
    confirmed by a ``field_provenance`` entry, by an inline web address with a date (``systems.<id>``,
    ``ai_policy``), or — ``length``, ``evidence_bar``, ``weights``, ``apc`` — by an entry for every set
    sub-field."""
    entries = profile.field_provenance
    out: list[str] = []
    for name in _PLAIN_FIELDS:
        value = getattr(profile, name)
        if value is None or value == [] or value == {} or value == "":
            continue
        if name == "evidence_bar" and value == EvidenceBar():
            continue
        if name in entries:
            continue
        if name == "ai_policy" and value.url and value.retrieved_at:
            continue
        if name in _BY_SUB_FIELD:
            subs = _set_sub_fields(value)
            if subs and all(f"{name}.{sub}" in entries for sub in subs):
                continue
        out.append(name)
    for system_id, rank in profile.systems.items():
        key = f"systems.{system_id}"
        if key not in entries and not (_is_url(rank.source) and rank.retrieved_at):
            out.append(key)
    return sorted(out)


def profile_digest(profile: VenueProfile) -> str:
    """16 hex over the content: not the version (a hand edit that forgets it is still noticed), not
    default values (a later schema field with a default changes nothing)."""
    data = profile.model_dump(mode="json", exclude_defaults=True, by_alias=True)
    data.pop("profile_version", None)
    data.pop("schema_version", None)
    text = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------------------------
# limits and the copy that reaches prompts
# --------------------------------------------------------------------------------------------

_LIST_LIMITS = {
    "scope.topics": 50,
    "review_criteria": 20,
    "article_types": 20,
    "contribution_types": 20,
    "length.uncounted_sections": 20,
    "warnings": 10,
    "languages": 20,
    "systems": 30,
    "exemplars": 100,
    "field_provenance": 100,
}


def _text_limit(path: Sequence[str]) -> int:
    """The longest text allowed at ``path`` (list indexes removed)."""
    last = path[-1] if path else ""
    top = path[0] if path else ""
    if top == "id":
        return MAX_ID
    if last in ("url", "source_url") or (last == "source" and top in ("systems", "warnings", "acceptance_rate")):
        return 500
    if top == "scope" and "topics" in path:
        return 120
    if top == "length" and last == "uncounted_sections":
        return 80
    if top == "scope" and "topic_distribution" in path:
        return 120
    if top == "review_criteria":
        return 120 if "name" in path else 500 if last == "description" else 80
    if top == "name":
        return 200
    if top == "contribution_types":
        return 120
    if top == "systems" and last in ("tier", "edition"):
        return 60
    return 2000


def _limit_errors(value: Any, path: tuple[str, ...] = (), shown: tuple[str, ...] = ()) -> Iterator[FieldError]:
    if isinstance(value, dict):
        limit = _LIST_LIMITS.get(".".join(path))
        if limit is not None and len(value) > limit:
            yield field_error(".".join(shown), "too_many", limit=limit)
        for key, item in value.items():
            name = str(key)
            if len(name) > MAX_ID:
                yield field_error(".".join(shown), "too_long", limit=MAX_ID)
                continue
            yield from _limit_errors(item, (*path, name), (*shown, name))
    elif isinstance(value, list):
        limit = _LIST_LIMITS.get(".".join(path), 100)
        if len(value) > limit:
            yield field_error(".".join(shown), "too_many", limit=limit)
        for index, item in enumerate(value):
            yield from _limit_errors(item, path, (*shown, str(index)))
    elif isinstance(value, str):
        limit = _text_limit(path)
        if len(value) > limit:
            yield field_error(".".join(shown), "too_long", limit=limit)


def _clean_view(value: Any, path: tuple[str, ...]) -> Any:
    from orange_core.venues.importers import clean_text

    if isinstance(value, BaseModel):
        return value.model_copy(
            update={
                name: _clean_view(getattr(value, name), (*path, name)) for name in type(value).model_fields
            }
        )
    if isinstance(value, dict):
        limit = _LIST_LIMITS.get(".".join(path), 100)
        return {
            k: _clean_view(v, (*path, str(getattr(k, "value", k)))) for k, v in list(value.items())[:limit]
        }
    if isinstance(value, list):
        return [_clean_view(v, path) for v in value[: _LIST_LIMITS.get(".".join(path), 100)]]
    if isinstance(value, str) and not isinstance(value, Enum):
        return clean_text(value.replace("<", "&lt;"), _text_limit(path))
    return value


def prompt_view(profile: VenueProfile) -> VenueProfile:
    """A copy for prompts: every free text on one line, within the save limits, ``<`` written as
    ``&lt;`` (so it cannot close a data fence). Never stored."""
    return _clean_view(profile, ())


# --------------------------------------------------------------------------------------------
# checking
# --------------------------------------------------------------------------------------------


@dataclass
class CheckResult:
    profile: VenueProfile | None = None
    errors: list[FieldError] = field(default_factory=list)
    unconfirmed_fields: list[str] = field(default_factory=list)
    stale_fields: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def check_profile(data: Any, *, today: date) -> CheckResult:
    """Schema and save limits of a profile given as data; never raises."""
    if not isinstance(data, Mapping):
        return CheckResult(errors=[field_error("", "not_mapping")])
    try:
        profile = VenueProfile.model_validate(data)
        numbers = number_errors(profile.model_dump())
        if numbers:
            return CheckResult(errors=numbers)
        return CheckResult(
            profile=profile,
            errors=list(_limit_errors(profile.model_dump(mode="json", exclude_none=True))),
            unconfirmed_fields=unconfirmed_fields(profile),
            stale_fields=expired_fields(profile, today),
        )
    except ValidationError as exc:
        return CheckResult(errors=field_errors(exc))
    except Exception:
        return CheckResult(errors=[field_error("", "invalid_value")])


def invalid(errors: Sequence[FieldError]) -> ProfileInvalid:
    """The 422 of a profile that cannot be saved (``details.errors``; no file content)."""
    summary = "; ".join(f"{e.field or '<file>'}: {e.message}" for e in errors[:10])
    return ProfileInvalid(
        f"the venue profile is not valid: {summary}",
        details={"errors": [e.model_dump(mode="json") for e in errors]},
    )


# --------------------------------------------------------------------------------------------
# files
# --------------------------------------------------------------------------------------------


def file_revision(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _folder(registry: VenueRegistry, layer: str) -> Path:
    """The folder of an own layer, refused when writing there is not safe."""
    if layer not in OWN_LAYERS:
        raise ProfileBuiltin("built-in venue profiles cannot be changed", details={"layer": layer})
    root = registry.layer_root(layer)
    if root is None:
        from orange_core.errors import ValidationFailed

        raise ValidationFailed("this needs a project (workspace)", details={"layer": layer})
    if layer == "workspace" and not registry.inside_workspace(root):
        raise ProfileFileLink(
            "the project's venue folder is reached through a link", details={"file": ".orange/venues"}
        )
    builtin = registry.layer_root("builtin")
    if builtin is not None and root.resolve().is_relative_to(builtin.resolve()):
        raise ProfileBuiltin("built-in venue profiles cannot be changed", details={"layer": layer})
    return root


def _ignore_lock(project: Path) -> None:
    """The lock file of a project's profile folder stays out of git."""
    from orange_core.workspace import PROFILES_LOCK_GITIGNORE_LINE, ensure_gitignore_line

    path = project / ".gitignore"
    if path.is_symlink():
        return
    try:
        ensure_gitignore_line(path, PROFILES_LOCK_GITIGNORE_LINE)
    except (OSError, ValueError):
        log.warning("cannot add the profile lock file to .gitignore of %s", project, exc_info=True)


@contextmanager
def _locked(root: Path) -> Iterator[None]:
    import filelock

    from orange_core.paths import ensure_private_dir

    ensure_private_dir(root)
    path = root / _LOCK_NAME
    if path.is_symlink():  # taking the lock would open (and truncate) the link's target
        raise ProfileFileLink("the lock file is a link", details={"file": _LOCK_NAME})
    if not path.exists() and root.parent.name == ".orange":
        _ignore_lock(root.parent.parent)
    lock = filelock.FileLock(str(path), timeout=LOCK_TIMEOUT_S)
    try:
        lock.acquire()
    except filelock.Timeout as exc:
        raise ProfilesBusy("another Orange process is changing venue profiles") from exc
    try:
        yield
    finally:
        lock.release()


def _refuse_link(path: Path) -> None:
    if path.is_symlink():
        raise ProfileFileLink(f"{path.name} is a symbolic link", details={"file": path.name})


def _listed(root: Path, name: str) -> Path | None:
    """The YAML file ``name`` of the folder, or ``None``: only a plain name listed there is ever used."""
    if not _FILE_NAME.match(name) or Path(name).name != name:
        return None
    try:
        return next((root / e.name for e in os.scandir(root) if e.name == name), None)
    except OSError:
        return None


def _refuse_other_case(path: Path) -> None:
    """``path`` is not listed under this name, yet exists: on a case-insensitive disk it is another
    file (``Venue-Mine.yaml``), which writing would replace."""
    if os.path.lexists(path):
        raise ProfileConflict(
            "a file of this name already exists", details={"file": path.name, "reason": "file_exists"}
        )


def _existing_bytes(path: Path) -> bytes:
    _refuse_link(path)
    try:
        return read_bytes(path)
    except ProfileReadError as exc:
        raise invalid(exc.errors) from None


def _readable_bytes(registry: VenueRegistry, layer: str, path: Path) -> bytes:
    """What the loader accepts: links in the user layer, in a project only links that stay inside its
    profile folder. Writing and deleting through a link stay refused."""
    if layer == "workspace" and not registry.inside_workspace(path):
        _refuse_link(path)
    try:
        return read_bytes(path)
    except ProfileReadError as exc:
        raise invalid(exc.errors) from None


def _write(path: Path, data: bytes) -> None:
    _refuse_link(path)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".profile-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def read_file(registry: VenueRegistry, layer: str, name: str) -> tuple[str, str, list[FieldError]]:
    """``(text, revision, errors)`` of one profile file of an own layer."""
    root = _folder(registry, layer)
    path = _listed(root, name)
    if path is None:
        raise VenueNotFound(f"no profile file {name!r} in the {layer} layer", details={"file": name})
    data = _readable_bytes(registry, layer, path)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise invalid([field_error("", "file_unreadable")]) from None
    registry.reload()
    registry.load()
    broken = next((b for b in registry.broken if b.layer == layer and b.file == name), None)
    return text, file_revision(data), list(broken.errors) if broken else []


# --------------------------------------------------------------------------------------------
# saving
# --------------------------------------------------------------------------------------------


@dataclass
class SaveResult:
    ids: list[str]
    layer: str
    file: str
    revision: str
    changed: bool
    action: str
    """``created`` | ``updated`` | ``unchanged``."""
    entry: ProfileEntry | None = None
    previous_version: str | None = None
    changes: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    """Per changed id: action and previous version."""


def _plain_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _fill_zh_only(data: dict[str, Any], key: str) -> None:
    value = data.get(key)
    if isinstance(value, Mapping) and not value.get("en") and value.get("zh"):
        data[key] = {**value, "en": value["zh"]}


def _normalise(data: Any) -> Any:
    """What the form and the API may leave out, filled in (module docstring of ``save_profile``)."""
    if not isinstance(data, Mapping):
        return data
    out = copy.deepcopy(dict(data))
    _fill_zh_only(out, "name")
    if isinstance(out.get("scope"), Mapping):
        out["scope"] = dict(out["scope"])
        _fill_zh_only(out["scope"], "summary")
    if out.get("kind") == "tier" and not out.get("disclaimer"):
        out["disclaimer"] = {
            "en": t("venues.profile.own_disclaimer", "en"),
            "zh": t("venues.profile.own_disclaimer", "zh-CN"),
        }
    prov = _plain_dict(out.get("field_provenance"))
    systems = _plain_dict(out.get("systems"))
    for system_id, rank in systems.items():
        entry = prov.get(f"systems.{system_id}")
        if isinstance(entry, Mapping) and isinstance(rank, Mapping):
            systems[system_id] = {
                **rank,
                "source": entry.get("source_url"),
                "retrieved_at": entry.get("retrieved_at"),
            }
    if systems:
        out["systems"] = systems
    policy, entry = out.get("ai_policy"), prov.get("ai_policy")
    if isinstance(policy, Mapping) and isinstance(entry, Mapping):
        out["ai_policy"] = {
            **policy,
            "url": entry.get("source_url"),
            "retrieved_at": entry.get("retrieved_at"),
            "expires_at": entry.get("expires_at"),
        }
    rate, entry = out.get("acceptance_rate"), prov.get("acceptance_rate")
    if isinstance(rate, Mapping) and isinstance(entry, Mapping):
        out["acceptance_rate"] = {**rate, "source": entry.get("source_url")}
    return out


def _schema_version(profile: VenueProfile) -> int:
    length = profile.length
    if profile.author_names or (length is not None and (length.counts or length.uncounted_sections)):
        return 3
    needs = any(p.own_statement for p in profile.field_provenance.values()) or (
        profile.acceptance_rate is not None and profile.acceptance_rate.source is None
    )
    return 2 if needs else 1


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", version))


def _next_version(previous: str | None, today: date) -> str:
    from orange_core.venues.builder import bump_version

    if previous is None:
        return f"{today.year}.{today.month:02d}.0"
    bumped = bump_version(previous, today)
    if _version_key(bumped) > _version_key(previous):
        return bumped
    m = re.match(r"^(.*?)(\d+)$", previous.strip())
    return f"{m.group(1)}{int(m.group(2)) + 1}" if m else f"{previous}.1"


def _yaml_text(profile: VenueProfile) -> str:
    body = yaml.safe_dump(
        profile.model_dump(mode="json", by_alias=True, exclude_none=True),
        sort_keys=False,
        allow_unicode=True,
        width=120,
    )
    return (
        f"# Orange venue profile {profile.id} (your own, not a built-in one).\n"
        "# It belongs in ~/.orange/venues/ (all projects) or <project>/.orange/venues/ (one project).\n"
    ) + body


def _layers_at_or_below(registry: VenueRegistry, ref: str, layer: str) -> list[ProfileEntry]:
    if not registry.has(ref) or registry.resolve_id(ref) != ref:
        return []
    limit = LAYERS.index(layer)  # type: ignore[arg-type]
    return [e for e in registry.layers_of(ref) if LAYERS.index(e.layer) <= limit]


def _collision(ref: str, layers: Sequence[str], **extra: str) -> ProfileCollision:
    return ProfileCollision(
        f"a venue profile {ref} already exists", details={"id": ref, "layers": list(layers), **extra}
    )


def save_profile(
    registry: VenueRegistry,
    layer: str,
    data: Any,
    *,
    expected_revision: str | None,
    replace: bool = False,
    today: date,
) -> SaveResult:
    """Create (``expected_revision=None``) or update one profile of an own layer. Orange sets
    ``profile_version`` (bumped on every change) and ``schema_version``; a tier without a disclaimer
    gets the own-profile one; inline sources follow ``field_provenance``; a Chinese-only name or summary
    is stored as both. An id of the same or a lower layer needs ``replace`` when creating. The same
    content writes nothing."""
    root = _folder(registry, layer)
    try:
        prepared = _normalise(data)
    except RecursionError:
        raise invalid([field_error("", "yaml_too_deep")]) from None
    if isinstance(prepared, dict):
        prepared = {**prepared, "profile_version": "0", "schema_version": 1}
    check = check_profile(prepared, today=today)
    if not check.ok or check.profile is None:
        raise invalid(check.errors)
    profile = check.profile
    with _locked(root):
        registry.reload()
        defined = _layers_at_or_below(registry, profile.id, layer)
        here = next((e for e in defined if e.layer == layer), None)
        path = Path(here.path) if here else root / f"{profile.kind.value}-{profile.slug}.yaml"
        old_bytes: bytes | None = None
        if here is not None or _listed(root, path.name) is not None:
            old_bytes = _existing_bytes(path)
        else:
            _refuse_other_case(path)
        if expected_revision is None:
            if defined and not replace:
                raise _collision(profile.id, [e.layer for e in defined])
            if here is None and old_bytes is not None:
                raise ProfileConflict(
                    "a file of this name already exists", details={"file": path.name, "reason": "file_exists"}
                )
        elif here is None or old_bytes is None or file_revision(old_bytes) != expected_revision:
            raise ProfileConflict(
                "the profile file changed or was removed",
                details={"id": profile.id, "file": path.name, "reason": "changed"},
            )
        if here is not None and old_bytes is not None and len(parse_profiles(old_bytes)) > 1:
            raise ProfileSharedFile("the file holds several profiles", details={"file": path.name})
        previous = here.profile if here else None
        if previous is not None and old_bytes is not None and profile_digest(previous) == profile_digest(profile):
            return SaveResult(
                ids=[profile.id],
                layer=layer,
                file=path.name,
                revision=file_revision(old_bytes),
                changed=False,
                action="unchanged",
                entry=here,
                previous_version=previous.profile_version,
            )
        base = previous or (defined[0].profile if defined else None)
        profile = profile.model_copy(
            update={
                "profile_version": _next_version(base.profile_version if base else None, today),
                "schema_version": _schema_version(profile),
            }
        )
        raw = _yaml_text(profile).encode("utf-8")
        if len(raw) > MAX_PROFILE_BYTES:
            raise invalid([field_error("", "file_too_large", limit=MAX_PROFILE_BYTES)])
        _write(path, raw)
        registry.reload()
        return SaveResult(
            ids=[profile.id],
            layer=layer,
            file=path.name,
            revision=file_revision(raw),
            changed=True,
            action="updated" if previous else "created",
            entry=registry.entry(profile.id, layer),
            previous_version=base.profile_version if base else None,
            changes={profile.id: ("updated", previous.profile_version) if previous else ("created", None)},
        )


def _validated_file(text: str) -> list[VenueProfile]:
    try:
        profiles = parse_profiles(text)
    except ProfileReadError as exc:
        raise invalid(exc.errors) from None
    errors: list[FieldError] = []
    for index, profile in enumerate(profiles):
        prefix = f"{index}." if len(profiles) > 1 else ""
        errors += [
            e.model_copy(update={"field": prefix + e.field})
            for e in _limit_errors(profile.model_dump(mode="json", exclude_none=True))
        ]
    ids = [p.id for p in profiles]
    if len(set(ids)) != len(ids):
        errors.append(field_error("id", "duplicate_id"))
    if errors:
        raise invalid(errors)
    return profiles


def _set_versions(text: str, versions: Mapping[int, str]) -> str:
    """``text`` with a new ``profile_version`` for the profiles at these positions of the file; only those
    values are replaced, so comments and layout stay."""
    node = yaml.compose(text, Loader=yaml.SafeLoader)
    items = node.value if isinstance(node, yaml.SequenceNode) else [node]
    spans: dict[tuple[int, int], str] = {}
    for index, version in versions.items():
        mapping = items[index]
        quoted = "'" + version.replace("'", "''") + "'"
        for key, value in mapping.value:
            if key.value != "profile_version":
                continue
            start, end = value.start_mark.index, value.end_mark.index
            if value.style in ("|", ">"):
                header = text[start:end].splitlines()[0]
                comment = header[header.index("#"):] if "#" in header else ""
                quoted += (" " + comment if comment else "") + ("\n" if text[end - 1] == "\n" else "")
            spans[start, end] = quoted
            break
        else:  # inherited through <<, override it in this mapping only
            mark = mapping.value[0][0].start_mark
            separator = ", " if mapping.flow_style else "\n" + " " * mark.column
            spans[mark.index, mark.index] = "profile_version: " + quoted + separator
    for (start, end), new in sorted(spans.items(), reverse=True):
        text = text[:start] + new + text[end:]
    return text


def save_file_text(
    registry: VenueRegistry,
    layer: str,
    name: str,
    text: str,
    *,
    expected_revision: str | None,
    replace: bool = False,
    today: date,
) -> SaveResult:
    """Save one file of an own layer as text (comments are kept). ids new in the file follow the
    collision rule. When the content of a profile changed but its version did not, only that
    ``profile_version`` value is replaced."""
    root = _folder(registry, layer)
    if not _FILE_NAME.match(name) or Path(name).name != name or name.startswith("."):
        raise invalid([field_error("", "invalid_value")])
    profiles = _validated_file(text)
    ids = [p.id for p in profiles]
    with _locked(root):
        registry.reload()
        path = _listed(root, name)
        old_bytes = _existing_bytes(path) if path is not None else None
        if expected_revision is None:
            if path is not None:
                raise ProfileConflict(
                    "a file of this name already exists", details={"file": name, "reason": "file_exists"}
                )
        elif old_bytes is None or file_revision(old_bytes) != expected_revision:
            raise ProfileConflict("the file changed or was removed", details={"file": name, "reason": "changed"})
        if path is None:
            _refuse_other_case(root / name)
        path = root / name
        try:
            old = {p.id: p for p in parse_profiles(old_bytes)} if old_bytes is not None else {}
        except ProfileReadError:
            old = {}  # a broken file is being repaired
        for ref in ids:
            defined = _layers_at_or_below(registry, ref, layer)
            other = next((e for e in defined if e.layer == layer and Path(e.path).name != name), None)
            if other is not None:  # two files of one folder cannot define the same id
                raise _collision(ref, [layer], reason="same_folder")  # "replace" cannot help
            if ref not in old and defined and not replace:
                raise _collision(ref, [e.layer for e in defined])
        versions: dict[int, str] = {}
        for index, profile in enumerate(profiles):
            previous = old.get(profile.id)
            if (
                previous is not None
                and profile_digest(previous) != profile_digest(profile)
                and previous.profile_version == profile.profile_version
            ):
                versions[index] = _next_version(previous.profile_version, today)
        if versions:
            text = _set_versions(text, versions)
            final = _validated_file(text)
            expected = [p.model_copy(update={"profile_version": versions.get(i, p.profile_version)})
                        for i, p in enumerate(profiles)]
            if final != expected:
                raise invalid([field_error("profile_version", "invalid_value")])
            profiles = final
        raw = text.encode("utf-8")
        if raw == old_bytes:
            return SaveResult(
                ids=ids, layer=layer, file=name, revision=file_revision(raw), changed=False, action="unchanged"
            )
        _write(path, raw)
        registry.reload()
        changes: dict[str, tuple[str, str | None]] = {}
        for profile in profiles:
            previous = old.get(profile.id)
            if previous is None:
                changes[profile.id] = ("created", None)
            elif previous != profile:
                changes[profile.id] = ("updated", previous.profile_version)
        for ref in old.keys() - set(ids):
            changes[ref] = ("deleted", old[ref].profile_version)
        entry = registry.entry(ids[0], layer) if len(ids) == 1 else None
        return SaveResult(
            ids=ids,
            layer=layer,
            file=name,
            revision=file_revision(raw),
            changed=True,
            action="updated" if old else "created",
            entry=entry,
            previous_version=old[ids[0]].profile_version if entry and ids[0] in old else None,
            changes=changes,
        )


# --------------------------------------------------------------------------------------------
# deleting
# --------------------------------------------------------------------------------------------


@dataclass
class DeleteResult:
    ids: list[str]
    layer: str
    file: str
    versions: dict[str, str]


def delete_profile(
    registry: VenueRegistry, layer: str, ref: str, *, expected_revision: str | None = None
) -> DeleteResult:
    root = _folder(registry, layer)
    with _locked(root):
        registry.reload()
        entry = registry.entry(ref, layer)
        path = Path(entry.path)
        data = _existing_bytes(path)
        if expected_revision is not None and file_revision(data) != expected_revision:
            raise ProfileConflict("the profile file changed", details={"file": path.name, "reason": "changed"})
        if len(parse_profiles(data)) > 1:
            raise ProfileSharedFile("the file holds several profiles", details={"file": path.name})
        path.unlink()
        registry.reload()
        return DeleteResult(
            ids=[entry.profile.id],
            layer=layer,
            file=path.name,
            versions={entry.profile.id: entry.profile.profile_version},
        )


def delete_file(registry: VenueRegistry, layer: str, name: str) -> DeleteResult:
    root = _folder(registry, layer)
    with _locked(root):
        path = _listed(root, name)
        if path is None:
            raise VenueNotFound(f"no profile file {name!r} in the {layer} layer", details={"file": name})
        _refuse_link(path)
        try:
            profiles = parse_profiles(read_bytes(path))
        except ProfileReadError:
            profiles = []
        path.unlink()
        registry.reload()
        return DeleteResult(
            ids=[p.id for p in profiles],
            layer=layer,
            file=name,
            versions={p.id: p.profile_version for p in profiles},
        )


# --------------------------------------------------------------------------------------------
# export / import
# --------------------------------------------------------------------------------------------


def export_text(entry: ProfileEntry) -> tuple[str, str]:
    """``(file name, YAML)`` of one profile, to give to somebody else."""
    profile = entry.profile
    return f"{profile.kind.value}-{profile.slug}.yaml", _yaml_text(profile)


def import_text(
    registry: VenueRegistry,
    layer: str,
    text: str,
    *,
    new_id: str | None = None,
    replace: bool = False,
    today: date,
) -> tuple[SaveResult, list[str]]:
    """Take in one profile somebody else wrote: ``(result, fields whose "own statement" was dropped)``.
    Their statement is not the user's (those fields are unconfirmed again); the other sources are kept,
    marked ``verified_by: imported``."""
    try:
        raw = strict_load(text)
    except ProfileReadError as exc:
        raise invalid(exc.errors) from None
    if isinstance(raw, list):
        raise invalid([field_error("", "import_one_profile")])
    if not isinstance(raw, dict):
        raise invalid([field_error("", "not_mapping")])
    if new_id:
        raw = {**raw, "id": new_id, "kind": new_id.split("/", 1)[0]}
    # checked as given first: errors name the fields of the file
    check = check_profile(raw, today=today)
    if not check.ok or check.profile is None:
        raise invalid(check.errors)
    data = check.profile.model_dump(mode="json", by_alias=True)
    dropped: list[str] = []
    kept: dict[str, Any] = {}
    for name, entry in data["field_provenance"].items():
        if entry.get("own_statement"):
            dropped.append(name)
        else:
            kept[name] = {**entry, "verified_by": "imported"}
    data["field_provenance"] = kept
    # a rank "source" that is not a web address is their statement too
    for system_id, rank in data["systems"].items():
        key = f"systems.{system_id}"
        if rank.get("source") and not _is_url(rank["source"]) and key not in kept:
            rank["source"] = None
            dropped.append(key)
    result = save_profile(registry, layer, data, expected_revision=None, replace=replace, today=today)
    return result, sorted(set(dropped))


# --------------------------------------------------------------------------------------------
# drafts (never stored)
# --------------------------------------------------------------------------------------------


def suggest_id(registry: VenueRegistry, kind: str, name: str) -> str:
    """A free id from the name; ``own-<n>`` when the name has no Latin letters or digits."""
    ascii_name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.casefold()).strip("-")[:60].strip("-")
    taken = set(registry.ids())
    if slug and f"{kind}/{slug}" not in taken:
        return f"{kind}/{slug}"
    base = slug or "own"
    n = 2 if slug else 1
    while f"{kind}/{base}-{n}" in taken:
        n += 1
    return f"{kind}/{base}-{n}"


def draft_blank(
    registry: VenueRegistry,
    kind: str,
    name: str,
    *,
    venue_type: str = "journal",
    discipline: str = "general",
) -> dict[str, Any]:
    return {
        "id": suggest_id(registry, kind, name),
        "kind": kind,
        "name": {"en": name},
        "venue_type": venue_type,
        "discipline": discipline,
        "scope": {"summary": {"en": ""}, "topics": []},
        "default_confidence": "low",
    }


def draft_copy(entry: ProfileEntry, new_id: str) -> dict[str, Any]:
    """Every value and source of ``entry`` under ``new_id``."""
    source = entry.profile
    kind = source.kind.value
    if not new_id.startswith(f"{kind}/"):
        raise invalid([field_error("id", "copy_kind_mismatch", kind=kind, prefix=f"{kind}/")])
    data = source.model_dump(mode="json", by_alias=True, exclude_none=True)
    data["id"] = new_id
    data.pop("profile_version", None)
    disclaimer = {}
    for lang, locale in (("en", "en"), ("zh", "zh-CN")):
        own = (
            getattr(source.disclaimer, lang) if source.disclaimer is not None else None
        ) or t("venues.profile.own_disclaimer", locale)
        based = t("venues.profile.based_on", locale, id=source.id, version=source.profile_version)
        disclaimer[lang] = f"{own} {based}"
    data["disclaimer"] = disclaimer
    return data


def _candidate(source: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "openalex_id": str(source.get("id") or "").rsplit("/", 1)[-1],
        "name": str(source.get("display_name") or ""),
        "issn": source.get("issn_l"),
        "publisher": source.get("host_organization_name"),
        "type": source.get("type"),
        "works": source.get("works_count"),
    }


async def draft_openalex(
    registry: VenueRegistry,
    literature: Any,
    *,
    query: str | None = None,
    openalex_id: str | None = None,
    discipline: str = "general",
    like: str | None = None,
    today: date,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """A draft from OpenAlex facts (:func:`~orange_core.venues.builder.draft_profile` without pages or a
    model): ``(profile data, [])``, or ``(None, candidates)`` when the name does not mean exactly one
    source. Only the name / ISSN, then public source ids, are sent."""
    from orange_core.venues.builder import DraftRequest, draft_profile
    from orange_core.venues.schema import normalize_issn, normalize_source_id

    like_profile = registry.get(like) if like else None
    source: Mapping[str, Any] | None = None
    text = (query or "").strip()
    if openalex_id:
        source, _ = await literature.venue_source(normalize_source_id(openalex_id))
    elif normalize_issn(text):
        source, _ = await literature.venue_source(normalize_issn(text))
    elif text:
        found = await literature.venue_candidates(text)
        exact = [c for c in found if str(c.get("display_name") or "").casefold() == text.casefold()]
        if len(exact) != 1:
            return None, [_candidate(c) for c in found]
        source = exact[0]
    if source is None or not source.get("id"):
        return None, []
    name = str(source.get("display_name") or text)
    ref = suggest_id(registry, "venue", name)
    result = await draft_profile(
        DraftRequest(
            profile_id=ref,
            name=name,
            venue_type=VenueType("conference" if source.get("type") == "conference" else "journal"),
            discipline=discipline,
            openalex_id=normalize_source_id(str(source["id"])),
            like=like_profile.id if like_profile else None,
        ),
        literature=literature,
        client=None,
        runtime=None,
        today=today,
        like_profile=like_profile,
    )
    data = result.profile.model_dump(mode="json", by_alias=True, exclude_none=True)
    data.pop("profile_version", None)
    data["disclaimer"] = {
        "en": t("venues.profile.own_disclaimer", "en"),
        "zh": t("venues.profile.own_disclaimer", "zh-CN"),
    }
    return data, []


# --------------------------------------------------------------------------------------------
# usage
# --------------------------------------------------------------------------------------------


def workspace_uses(ws: Any, registry: VenueRegistry) -> dict[str, dict[str, Any]]:
    """Profile id to its uses, including unresolved ids and unsynced edits to paper.toml."""
    import tomllib

    found: dict[str, dict[str, Any]] = {}
    where = {"workspace": ws.id, "workspace_name": ws.config.project.name}

    def resolve(text: str) -> str:
        return registry.resolve_id(text) if registry.has(text) else text.strip().casefold()

    def uses(ref: str) -> dict[str, Any]:
        return found.setdefault(ref, {"targets": [], "points": [], "papers": [], "verdicts": 0})

    for target in ws.config.venues.targets:
        uses(resolve(target.id))["targets"].append({**where, "target": target.id, "priority": str(target.priority)})
    for pid, point in sorted(ws.state.points.points.items()):
        for verdict in point.venue_fit:
            uses(verdict.target_id)["verdicts"] += 1
        if str(point.status) != "archived":
            wanted = (point.primary_venue, point.user_inputs.venue if point.user_inputs else None)
            for ref in {resolve(v) for v in wanted if v}:
                uses(ref)["points"].append({**where, "id": pid, "title": point.title})
    ws_root = ws.root.resolve()
    for pid, paper in sorted(ws.state.papers.items()):
        venue = paper.venue
        toml_path = ws.root / paper.dir / "paper.toml"
        try:
            if (
                not toml_path.is_symlink()
                and not toml_path.parent.is_symlink()
                and toml_path.resolve().is_relative_to(ws_root)
                and toml_path.is_file()
            ):
                parsed = tomllib.loads(toml_path.read_text(encoding="utf-8"))
                raw_venue = parsed.get("venue")
                venue = raw_venue.strip() if isinstance(raw_venue, str) and raw_venue.strip() else None
        except (OSError, UnicodeDecodeError, ValueError):
            pass  # keep the last known venue of an unreadable paper
        if venue:
            uses(resolve(venue))["papers"].append({**where, "id": pid, "title": paper.title})
    return found


def usage(registry: VenueRegistry, ref: str, layer: str | None, workspaces: Sequence[Any]) -> dict[str, Any]:
    """Where ``ref`` is used in ``workspaces`` (each with ``id``, ``workspace``, ``venues``; its points
    and papers are read from the state), and which layer would apply after deleting ``layer``'s
    definition (``falls_back_to``, ``None``: none)."""
    out: dict[str, Any] = {"targets": [], "points": [], "papers": [], "verdicts": 0, "unchecked": []}

    for ow in workspaces:
        found = workspace_uses(ow.workspace, ow.venues).get(ref)
        if found:
            for kind in ("targets", "points", "papers"):
                out[kind].extend(found[kind])
            out["verdicts"] += found["verdicts"]
    remaining = (
        [e.layer for e in registry.layers_of(ref) if e.layer != layer] if registry.has(ref) else []
    )
    out["falls_back_to"] = remaining[0] if remaining else None
    return out
