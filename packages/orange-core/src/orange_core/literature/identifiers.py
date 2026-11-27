"""Identifier normalisation and canonical work keys.

Canonical keys (see :class:`orange_core.shared_types.WorkRef`) look like ``<scheme>:<value>``:

* ``doi:<lower-cased DOI>`` — e.g. ``doi:10.1016/s0140-6736(97)11096-0``;
* ``arxiv:<id without version>`` — e.g. ``arxiv:1706.03762``, ``arxiv:hep-th/9711200``;
* ``openalex:<W id>`` — e.g. ``openalex:W2626778328``;
* ``dblp:<record key>`` — e.g. ``dblp:conf/nips/VaswaniSPUJGKP17``.

Precedence when a work has several identifiers: DOI > arXiv > OpenAlex > dblp. One exception: the
DataCite DOI that arXiv mints for every preprint (``10.48550/arXiv.<id>``) is an *alias* of the arXiv
id, so it canonicalises to ``arxiv:<id>``. Otherwise the same preprint would get ``doi:`` from
OpenAlex and ``arxiv:`` from the arXiv API.
"""

from __future__ import annotations

import re
from enum import StrEnum
from urllib.parse import unquote

from orange_core.literature.errors import InvalidIdentifier

__all__ = [
    "ARXIV_DOI_PREFIX",
    "KeyScheme",
    "arxiv_doi",
    "arxiv_id_from_doi",
    "canonical_key",
    "is_arxiv_doi",
    "make_key",
    "normalize_arxiv_id",
    "normalize_dblp_key",
    "normalize_doi",
    "normalize_openalex_id",
    "normalize_orcid",
    "parse_identifier",
    "parse_key",
    "split_arxiv_version",
]

ARXIV_DOI_PREFIX = "10.48550/arxiv."


class KeyScheme(StrEnum):
    DOI = "doi"
    ARXIV = "arxiv"
    OPENALEX = "openalex"
    DBLP = "dblp"


# --- DOI ------------------------------------------------------------------------------------

_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_DOI_URL_PREFIXES = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi.org/",
    "dx.doi.org/",
)
_DOI_LABEL_RE = re.compile(r"^(?:doi|DOI|Doi)\s*:\s*")


def normalize_doi(value: str | None) -> str | None:
    """Lower-cased bare DOI (``10.x/y``) or ``None`` when ``value`` is not a DOI.

    Strips ``https://doi.org/``, ``dx.doi.org`` and ``doi:`` prefixes, percent-decodes URL forms and
    trailing citation punctuation (``.``, ``,``, ``;``).
    """
    if not value:
        return None
    text = value.strip()
    lower = text.lower()
    for prefix in _DOI_URL_PREFIXES:
        if lower.startswith(prefix):
            text = unquote(text[len(prefix) :])
            break
    else:
        text = _DOI_LABEL_RE.sub("", text)
    text = text.strip().rstrip(".,;").lower()
    return text if _DOI_RE.match(text) else None


def is_arxiv_doi(doi: str | None) -> bool:
    return bool(doi) and doi.lower().startswith(ARXIV_DOI_PREFIX)  # type: ignore[union-attr]


def arxiv_id_from_doi(doi: str | None) -> str | None:
    """``10.48550/arxiv.1706.03762`` → ``1706.03762`` (``None`` for other DOIs)."""
    norm = normalize_doi(doi)
    if not norm or not norm.startswith(ARXIV_DOI_PREFIX):
        return None
    return normalize_arxiv_id(norm[len(ARXIV_DOI_PREFIX) :])


def arxiv_doi(arxiv_id: str) -> str:
    """The DataCite DOI arXiv assigns to a preprint (lower-cased): ``10.48550/arxiv.<id>``."""
    return ARXIV_DOI_PREFIX + arxiv_id.lower()


# --- arXiv ----------------------------------------------------------------------------------

_ARXIV_NEW_RE = re.compile(r"^((\d{2})(\d{2})\.(\d{4,5}))(v\d+)?$")
#: Old-style ids: ``archive[.SUBJECT-CLASS]/YYMMNNN``. The subject class (``math.GT``,
#: ``cond-mat.str-el``) is not part of the identifier: arXiv's canonical form is ``math/0309136``.
_ARXIV_OLD_RE = re.compile(r"^([a-z][a-z\-]*)(?:\.([a-z][a-z\-]*))?/(\d{7})(v\d+)?$", re.IGNORECASE)
_ARXIV_PREFIX_RE = re.compile(
    r"^(?:arxiv\s*:\s*|(?:https?://)?(?:www\.|export\.)?arxiv\.org/(?:abs|pdf)/)", re.IGNORECASE
)


def split_arxiv_version(value: str) -> tuple[str, int | None] | None:
    """``1706.03762v7`` → ``("1706.03762", 7)``; ``None`` when not an arXiv id."""
    text = value.strip()
    text = _ARXIV_PREFIX_RE.sub("", text)
    if text.lower().startswith(ARXIV_DOI_PREFIX):
        text = text[len(ARXIV_DOI_PREFIX) :]
    if text.lower().endswith(".pdf"):
        text = text[:-4]
    text = text.rstrip("/")
    m = _ARXIV_NEW_RE.match(text)
    if m:
        ident, yy, mm, number, ver = m.groups()
        # YYMM.NNNN until 2014-12, YYMM.NNNNN from 2015-01 (arXiv identifier scheme)
        if not 1 <= int(mm) <= 12 or (len(number) == 5) != (int(yy + mm) >= 1501):
            return None
        return ident, (int(ver[1:]) if ver else None)
    m = _ARXIV_OLD_RE.match(text)
    if m:
        archive, _subject, number, ver = m.groups()
        ident = archive.lower() + "/" + number  # the subject class is dropped (not part of the id)
        return ident, (int(ver[1:]) if ver else None)
    return None


def normalize_arxiv_id(value: str | None, *, keep_version: bool = False) -> str | None:
    """Bare arXiv id (``1706.03762``, ``hep-th/9711200``) or ``None``.

    Accepts ``arXiv:`` prefixes, abs/pdf URLs and the DataCite DOI form; drops the version unless
    ``keep_version``. Old-style ids lose their subject class (``math.GT/0309136`` → ``math/0309136``,
    the form arXiv itself returns), so both spellings get the same key.
    """
    if not value:
        return None
    parsed = split_arxiv_version(value)
    if parsed is None:
        return None
    ident, version = parsed
    if keep_version and version is not None:
        return f"{ident}v{version}"
    return ident


# --- OpenAlex / dblp / ORCID ----------------------------------------------------------------

_OPENALEX_RE = re.compile(r"^(?:https?://(?:api\.)?openalex\.org/(?:works/)?)?([Ww]\d+)$")


def normalize_openalex_id(value: str | None) -> str | None:
    """``https://openalex.org/W2626778328`` / ``w2626778328`` → ``W2626778328``."""
    if not value:
        return None
    m = _OPENALEX_RE.match(value.strip())
    return m.group(1).upper() if m else None


_DBLP_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-.]*(?:/[A-Za-z0-9][A-Za-z0-9_\-.]*)+$")
_DBLP_PREFIX_RE = re.compile(
    r"^(?:https?://)?(?:dblp\.org|dblp\.uni-trier\.de|dblp\.dagstuhl\.de)/rec/(?:bibtex/)?"
)
_DBLP_SUFFIX_RE = re.compile(r"\.(?:html|bib|xml|rdf|nt|ttl)$")


def normalize_dblp_key(value: str | None) -> str | None:
    """``https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17.html`` → ``conf/nips/VaswaniSPUJGKP17``."""
    if not value:
        return None
    text = _DBLP_PREFIX_RE.sub("", value.strip())
    text = _DBLP_SUFFIX_RE.sub("", text)
    return text if _DBLP_KEY_RE.match(text) else None


_ORCID_RE = re.compile(r"(\d{4}-\d{4}-\d{4}-\d{3}[\dX])$", re.IGNORECASE)


def normalize_orcid(value: str | None) -> str | None:
    """``https://orcid.org/0000-0002-7794-2085`` → ``0000-0002-7794-2085``."""
    if not value:
        return None
    m = _ORCID_RE.search(value.strip())
    return m.group(1).upper() if m else None


# --- keys -----------------------------------------------------------------------------------


def make_key(scheme: KeyScheme | str, value: str) -> str:
    """Build a canonical key from a scheme and an (un-normalised) value; raises :class:`InvalidIdentifier`."""
    scheme = KeyScheme(scheme)
    norm = _normalize(scheme, value)
    if norm is None:
        raise InvalidIdentifier(
            f"not a valid {scheme.value} identifier: {value!r}",
            details={"scheme": scheme.value, "value": value},
        )
    if scheme is KeyScheme.DOI:
        arx = arxiv_id_from_doi(norm)
        if arx:
            return f"arxiv:{arx}"
    return f"{scheme.value}:{norm}"


def _normalize(scheme: KeyScheme, value: str) -> str | None:
    if scheme is KeyScheme.DOI:
        return normalize_doi(value)
    if scheme is KeyScheme.ARXIV:
        return normalize_arxiv_id(value)
    if scheme is KeyScheme.OPENALEX:
        return normalize_openalex_id(value)
    return normalize_dblp_key(value)


def canonical_key(
    *, doi: str | None = None, arxiv: str | None = None, openalex: str | None = None, dblp: str | None = None
) -> str | None:
    """Canonical key by precedence DOI > arXiv > OpenAlex > dblp (arXiv DataCite DOIs count as arXiv)."""
    ndoi = normalize_doi(doi)
    narxiv = normalize_arxiv_id(arxiv) or arxiv_id_from_doi(ndoi)
    if ndoi and not is_arxiv_doi(ndoi):
        return f"doi:{ndoi}"
    if narxiv:
        return f"arxiv:{narxiv}"
    if nid := normalize_openalex_id(openalex):
        return f"openalex:{nid}"
    if nkey := normalize_dblp_key(dblp):
        return f"dblp:{nkey}"
    return None


def parse_key(key: str) -> tuple[KeyScheme, str]:
    """Split and normalise a ``scheme:value`` key; raises :class:`InvalidIdentifier`.

    ``doi:10.48550/arXiv.X`` is returned as ``(ARXIV, X)``.
    """
    scheme_text, sep, value = key.strip().partition(":")
    try:
        scheme = KeyScheme(scheme_text.strip().lower())
    except ValueError:
        raise InvalidIdentifier(f"unknown work key scheme in {key!r}", details={"key": key}) from None
    if not sep or not value.strip():
        raise InvalidIdentifier(f"empty work key value in {key!r}", details={"key": key})
    canonical = make_key(scheme, value.strip())
    s, _, v = canonical.partition(":")
    return KeyScheme(s), v


def parse_identifier(text: str) -> tuple[KeyScheme, str] | None:
    """Detect what kind of identifier ``text`` is (key, URL or bare id); ``None`` if unrecognised.

    Order: explicit ``scheme:`` keys, DOI (URLs and bare ``10.x/y``), arXiv, OpenAlex ``W`` ids, dblp keys.
    """
    value = text.strip()
    if not value:
        return None
    scheme_text, sep, rest = value.partition(":")
    if sep and scheme_text.lower() in {s.value for s in KeyScheme} and not rest.startswith("//"):
        try:
            return parse_key(value)
        except InvalidIdentifier:
            return None
    if doi := normalize_doi(value):
        arx = arxiv_id_from_doi(doi)
        return (KeyScheme.ARXIV, arx) if arx else (KeyScheme.DOI, doi)
    if arx := normalize_arxiv_id(value):
        return KeyScheme.ARXIV, arx
    if oa := normalize_openalex_id(value):
        return KeyScheme.OPENALEX, oa
    if "dblp" in value.lower() or value.split("/", 1)[0] in _DBLP_ROOTS:
        if key := normalize_dblp_key(value):
            return KeyScheme.DBLP, key
    return None


_DBLP_ROOTS = frozenset(
    {"conf", "journals", "books", "series", "phd", "reference", "persons", "tr", "ms", "www"}
)
