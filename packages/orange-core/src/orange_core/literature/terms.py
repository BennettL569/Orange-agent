"""Terms of the local ordering, and the term profile of an abstract (plan §5.5 novelty check).

The local BM25 ordering (:mod:`~orange_core.literature.rerank`) compares a work with the card through
terms: lower-cased words with English stop words and generic academic filler removed, British
spellings in American form, regular plurals folded, hyphenated compounds split, plus every pair of
adjacent terms (``sparse attention``). CJK text becomes character bigrams. :func:`text_terms` and
:func:`with_pairs` are that tokeniser, the one place it is defined.

**What the ordering reads of an abstract** is only its :class:`AbstractProfile`: the abstract's length
in terms, how often each term occurs, and its length in words (an abstract shorter than
:data:`~orange_core.literature.rerank.MIN_ABSTRACT_WORDS` words does not count as one). On this machine
the profile is built from ``Work.abstract`` when the ordering runs (:meth:`AbstractProfile.from_text`,
keys = the terms themselves). A record may instead carry a **stored profile** (``Work.abstract_profile``,
record field :data:`PROFILE_FIELD`): Orange's sanitised eval fixtures do, because the repository must
not hold publisher abstracts (``evals/README.md``), while their replay must order works exactly like the
live run that recorded them. No literature service sends one. A stored profile is

* **salted and hashed**: every key is the first 48 bits of a BLAKE2b hash of the term keyed with a salt
  (:func:`term_key`); the salt travels with the profile (a replay must hash the card's terms), so a
  reader who knows a card term can check how often it occurs, but the profile itself names no word;
* **restricted to a vocabulary**: only terms of the vocabulary it was built for are kept — for an eval
  fixture, the card terms of its set (:func:`~orange_core.literature.rerank.idea_terms`), i.e. text that
  is already in the repository. No other word of the abstract, no word order and no adjacent-word pair
  outside the cards' own phrases is stored, so neither the abstract nor its bag of words can be rebuilt
  from it; ``length`` and ``words`` are counts;
* **bounded like an abstract**: :meth:`AbstractProfile.from_payload` refuses a ``length`` above
  :data:`MAX_PROFILE_LENGTH`, ``words`` above :data:`MAX_PROFILE_WORDS` and more counted occurrences
  than ``length``. The connectors read the field from every response (the replay of a fixture goes
  through them), so a record of a live response could carry one: it may do no more with it than with an
  abstract text (an unbounded ``length`` overflowed the average document length of the ordering, or
  switched off the length normalisation of every other work).

That is exactly sufficient for the ordering: BM25 needs the document length and the frequencies of the
query's terms, nothing else (``docs/dev/NOVELTY-RETRIEVAL.md`` §8). A stored profile whose
:attr:`~AbstractProfile.v` is not :data:`PROFILE_VERSION` (the tokeniser changed since it was written) is
ignored: the record then counts as one without abstract, and the fixture must be rebuilt.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from functools import lru_cache
from itertools import pairwise
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from orange_core.literature._text import CJK_CLASS, LATIN_EXT_CLASS, light_stem, us_spelling
from orange_core.literature.keywords import ACADEMIC_FILLER, ENGLISH_STOP_WORDS

__all__ = [
    "MAX_PROFILE_LENGTH",
    "MAX_PROFILE_TERMS",
    "MAX_PROFILE_WORDS",
    "PROFILE_FIELD",
    "PROFILE_KEY_BYTES",
    "PROFILE_NAMESPACE",
    "PROFILE_VERSION",
    "AbstractProfile",
    "new_salt",
    "term_key",
    "text_terms",
    "with_pairs",
]

#: Version of the tokeniser a stored profile was built with; bump it whenever :func:`text_terms` or
#: :func:`with_pairs` change (stored profiles of another version are ignored).
PROFILE_VERSION = 1
#: Key of a stored profile in a JSON record (OpenAlex work, Crossref message) and local name of the
#: element in an arXiv Atom entry (namespace :data:`PROFILE_NAMESPACE`).
PROFILE_FIELD = "orange_abstract_profile"
PROFILE_NAMESPACE = "urn:x-orange:abstract-profile"
#: Bytes of a hashed key (48 bits: collisions among a few thousand vocabulary terms are negligible).
PROFILE_KEY_BYTES = 6
#: A stored profile with more keys than this is refused (a fixture profile holds a few dozen).
MAX_PROFILE_TERMS = 5000
#: A stored profile claiming a longer abstract than this (terms, as BM25 counts them) or more words
#: than :data:`MAX_PROFILE_WORDS` is refused: the longest abstract of the fixtures has 391 terms and 292
#: words, and an unbounded number would let one record of a live response overflow the average
#: document length (``OverflowError``) or switch off the length normalisation of every other work,
#: which no abstract text a service sends can do.
MAX_PROFILE_LENGTH = 50_000
MAX_PROFILE_WORDS = 50_000

_WORD_RE = re.compile(f"[0-9A-Za-z{LATIN_EXT_CLASS}]+(?:['’][a-z]+)?|[{CJK_CLASS}]+")
_CJK_RE = re.compile(f"^[{CJK_CLASS}]+$")
_SKIP = ENGLISH_STOP_WORDS | ACADEMIC_FILLER
_SALT_RE = re.compile(r"^[0-9a-f]{8,64}$")
_KEY_RE = re.compile(f"^[0-9a-f]{{{2 * PROFILE_KEY_BYTES}}}$")


def text_terms(text: str | None) -> list[str]:
    """Unigrams of ``text`` in order (see the module docstring); CJK runs become character bigrams."""
    out: list[str] = []
    for m in _WORD_RE.finditer(unicodedata.normalize("NFKC", text or "").lower()):
        token = m.group(0)
        if _CJK_RE.match(token):
            out.extend(token[i : i + 2] for i in range(max(1, len(token) - 1)) if len(token) >= 2)
            continue
        token = token.split("'")[0].split("’")[0]
        if len(token) < 2 or token in _SKIP or (token.isdigit() and len(token) < 4):
            continue
        out.append(light_stem(us_spelling(token)))
    return out


def with_pairs(unigrams: Sequence[str]) -> list[str]:
    """``unigrams`` followed by every pair of adjacent unigrams (``"a b"``)."""
    return [*unigrams, *(f"{a} {b}" for a, b in pairwise(unigrams))]


def new_salt() -> str:
    """A fresh random salt (32 hex digits) for the profiles of one recording."""
    import secrets

    return secrets.token_hex(16)


@lru_cache(maxsize=65536)
def term_key(salt: str, term: str) -> str:
    """The stored key of ``term`` under ``salt``: BLAKE2b keyed with the salt, :data:`PROFILE_KEY_BYTES`
    bytes, hex."""
    return hashlib.blake2b(
        term.encode("utf-8"), digest_size=PROFILE_KEY_BYTES, key=salt.encode("ascii")
    ).hexdigest()


class AbstractProfile(BaseModel):
    """What the local ordering reads of one abstract (see the module docstring)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    v: int = PROFILE_VERSION
    """Tokeniser version (:data:`PROFILE_VERSION`)."""
    salt: str | None = None
    """``None``: the keys are the terms themselves (built on this machine from the text, never stored);
    otherwise the keys are :func:`term_key` hashes under this salt."""
    words: int = Field(ge=0)
    """Whitespace-separated words of the abstract (``Work.abstract`` after whitespace clean-up)."""
    length: int = Field(ge=0)
    """Terms of the abstract as BM25 counts them: unigrams plus adjacent pairs (:func:`with_pairs`)."""
    counts: dict[str, int] = Field(default_factory=dict)
    """Key → occurrences, for the kept terms that occur in the abstract."""

    @classmethod
    def from_text(
        cls, text: str | None, *, salt: str | None = None, vocabulary: Collection[str] | None = None
    ) -> AbstractProfile | None:
        """The profile of ``text`` (``None`` for an empty text). ``vocabulary``: keep only these terms
        (``None``: every term — only for profiles that never leave this machine); ``salt``: hash the
        keys (:func:`term_key`), as every stored profile must."""
        if not text or not text.strip():
            return None
        terms = with_pairs(text_terms(text))
        counts = Counter(t for t in terms if vocabulary is None or t in vocabulary)
        if salt is not None:
            counts = Counter({term_key(salt, t): n for t, n in counts.items()})
        return cls(salt=salt, words=len(text.split()), length=len(terms), counts=dict(sorted(counts.items())))

    def count(self, term: str) -> int:
        """Occurrences of ``term`` (0 when it does not occur or was not kept)."""
        return self.counts.get(term if self.salt is None else term_key(self.salt, term), 0)

    def to_payload(self) -> dict[str, Any]:
        """The stored form (:data:`PROFILE_FIELD`); only a salted profile may be stored."""
        if self.salt is None:
            raise ValueError("only a salted (hashed) profile may leave this machine")
        return self.model_dump(mode="json")

    @classmethod
    def from_payload(cls, value: Any) -> AbstractProfile | None:
        """A stored profile, or ``None`` when ``value`` is not a valid one of :data:`PROFILE_VERSION`
        (absent, another version, unhashed keys, too many keys, malformed) or not one an abstract could
        have: ``length`` above :data:`MAX_PROFILE_LENGTH`, ``words`` above :data:`MAX_PROFILE_WORDS`, or
        more counted occurrences than ``length`` (every counted occurrence is one of the abstract's
        terms). So a record of a live response can do no more with a profile than with its abstract."""
        if not isinstance(value, Mapping) or value.get("v") != PROFILE_VERSION:
            return None
        salt, counts = value.get("salt"), value.get("counts")
        if not isinstance(salt, str) or not _SALT_RE.match(salt) or not isinstance(counts, Mapping):
            return None
        if len(counts) > MAX_PROFILE_TERMS or not all(
            isinstance(k, str) and _KEY_RE.match(k) and isinstance(n, int) and not isinstance(n, bool) and n > 0
            for k, n in counts.items()
        ):
            return None
        words, length = value.get("words"), value.get("length")
        for n, cap in ((words, MAX_PROFILE_WORDS), (length, MAX_PROFILE_LENGTH)):
            if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= cap:
                return None
        if sum(counts.values()) > length:
            return None
        try:
            return cls.model_validate(dict(value))
        except ValueError:
            return None
