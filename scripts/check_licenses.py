#!/usr/bin/env python3
"""Dependency license gate (plan D12 "dependencies must be Apache-2.0 compatible", D1' license rules).

    uv run python scripts/check_licenses.py                 # Python (project venv) + web (if installed)
    uv run python scripts/check_licenses.py --only python --json report.json
    python3 scripts/check_licenses.py --only web --require-web   # CI web job (stdlib only)
    python3 scripts/check_licenses.py --self-test                # the policy table's own tests

Sources
  * Python: ``pip-licenses`` (dev dependency group) in JSON mode over the project venv
    (``.venv`` at the repo root unless ``--python`` is given). The SPDX ``License-Expression``
    (PEP 639) wins over the free-form ``License`` field, which wins over trove classifiers.
    Runtime vs dev scope and the "required by" chain come from ``uv export`` (offline, frozen).
    Locked packages that are not installed on this platform (Windows-only, Python-3.11-only) are
    judged from PyPI's JSON metadata for the exact locked version (``--offline`` skips that).
  * Web: ``pnpm --dir web -r licenses list --json`` (needs ``pnpm install`` first); the
    ``--prod`` listing marks runtime packages.
  * Vendored / ported material (``--only vendored``; included with python and all): ``third_party/``,
    ``schemas/third_party/``, ported skills in ``content/skills/``, package folders under
    ``packages/*/src/`` with a LICENSE/NOTICE file (data shipped in a wheel) and any other LICENSE/NOTICE
    file under ``content/`` or ``schemas/`` (plan D1'; see collect_vendored).

Verdicts per package: allow / review / deny (see ALLOWED, REVIEW_RULES, DENY_RULES and
FREEFORM_RULES below). An SPDX ``OR`` takes the best branch, ``AND`` the worst; free-form strings are
also scanned for denied license names. Unknown or unparseable licenses go to the review list.
First-party workspace packages are skipped.

Overrides: ``scripts/license_overrides.toml`` (see apply_override): a ``license`` alone may only
correct metadata that is already allowed; ``decision = "allow"`` + ``reason`` is the human sign-off
needed for anything in review or without metadata; a denied license can't be overridden. Overrides
are pinned to a version (no bare ``*``), so an upgrade forces re-verification; stale or unused
overrides are reported.

Exit status: 0 = no denied license (review items are printed), 1 = denied license found (or review
items with ``--strict``; or a failing ``--self-test``), 2 = the check could not run (missing tool, bad
overrides file). This script only reads; it never changes dependencies.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OVERRIDES = REPO_ROOT / "scripts" / "license_overrides.toml"

ALLOW, REVIEW, UNKNOWN, DENY = "allow", "review", "unknown", "deny"
_RANK = {ALLOW: 0, REVIEW: 1, UNKNOWN: 2, DENY: 3}

# --------------------------------------------------------------------------------------------
# Policy (plan D12 + D1'). Keys are SPDX ids; values are conditions worth printing ("" = none).
# --------------------------------------------------------------------------------------------
ALLOWED: dict[str, str] = {
    "MIT": "",
    "MIT-0": "",
    "MIT-CMU": "",
    "X11": "",
    "Apache-2.0": "",
    "BSD-2-Clause": "",
    "BSD-3-Clause": "",
    "0BSD": "",
    "ISC": "",
    "PSF-2.0": "",
    "Python-2.0": "",
    "Python-2.0.1": "",
    "CNRI-Python": "",  # one layer of the historical Python license stack (e.g. `regex`)
    "HPND": "",
    "BSL-1.0": "",  # Boost Software License (not BUSL)
    "Zlib": "",
    "BlueOak-1.0.0": "",
    "Unlicense": "",
    "CC0-1.0": "",
    "LicenseRef-Public-Domain": "",
    "LicenseRef-BSD": "generic 'BSD License' classifier: some BSD variant",
    "MPL-2.0": "file-level copyleft: fine as an unmodified dependency; edits to MPL files stay MPL",
}

# (regex on the SPDX id with any "+", "-only", "-or-later" suffix removed, reason).
# REVIEW_RULES are checked before DENY_RULES.
REVIEW_RULES: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"^LGPL", re.IGNORECASE),
        "LGPL: acceptable only when dynamically linked (separate shared library / Python import); "
        "never vendor or statically link it",
    ),
    (
        # CC-BY-4.0, CC-BY-SA-4.0 ... (CC-BY-NC is denied below; REVIEW_RULES run first, so exclude it)
        re.compile(r"^CC-BY-(?!NC)", re.IGNORECASE),
        "Creative Commons license: meant for content/data, not code. Fine for a data package (e.g. "
        'caniuse-lite) with attribution kept; sign it off as data with an override (decision = "allow")',
    ),
    (
        re.compile(r"^LPPL-"),
        "LaTeX Project Public License: fine for a font or a TeX file shipped as data; a changed copy has its own "
        "name and says what was changed",
    ),
    (re.compile(r"^LicenseRef-Proprietary$"), "proprietary/other license: read the terms"),
    (re.compile(r"^UNLICENSED$"), "npm 'UNLICENSED' means no permission is granted (proprietary)"),
]

DENY_RULES: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"^AGPL", re.IGNORECASE),
        "AGPL: network copyleft, incompatible with Apache-2.0 distribution",
    ),
    (re.compile(r"^GPL", re.IGNORECASE), "GPL: strong copyleft, incompatible with Apache-2.0 distribution"),
    (re.compile(r"^SSPL", re.IGNORECASE), "SSPL: service copyleft, not OSI-approved"),
    (re.compile(r"^Elastic-", re.IGNORECASE), "Elastic License: source-available, use-restricted"),
    (re.compile(r"^BUSL", re.IGNORECASE), "Business Source License: source-available, use-restricted"),
    (re.compile(r"^FSL-", re.IGNORECASE), "Functional Source License: non-compete, source-available"),
    (re.compile(r"Commons[- ]?Clause", re.IGNORECASE), "Commons Clause: forbids selling"),
    (re.compile(r"^CC-BY-NC", re.IGNORECASE), "Creative Commons NonCommercial"),
    (re.compile(r"NonCommercial", re.IGNORECASE), "non-commercial use only"),
    (re.compile(r"^PolyForm-", re.IGNORECASE), "PolyForm: source-available, use-restricted"),
    # Case-sensitive "RAIL" (OpenRAIL, BigScience-RAIL, CreativeML-OpenRAIL-M ...).
    (re.compile(r"RAIL|(?i:openrail)"), "RAIL-type license: use restrictions pass to downstream users"),
]

# Last resort for free-form strings that are not SPDX ids ("GNU GPL v3", "Affero GPL", "MIT License, GPL",
# "CC BY-NC 4.0"): unanchored keyword search over the raw text. Every matching rule counts and the
# most restrictive one wins, so "LGPL/GPL" is denied. Applied only when nothing else recognised
# the string. (pattern, verdict, reason)
_NOT_A_LETTER = r"(?<![A-Za-z])"
FREEFORM_RULES: list[tuple[re.Pattern[str], str, str]] = [
    (
        re.compile(rf"{_NOT_A_LETTER}AGPL|\bAffero\b", re.IGNORECASE),
        DENY,
        "AGPL (free-form license text): network copyleft, incompatible with Apache-2.0 distribution",
    ),
    (
        re.compile(
            rf"{_NOT_A_LETTER}GPL|GNU\s+General\s+Public|"
            r"(?<!Lesser )(?<!Library )(?<!Affero )\bGeneral\s+Public\s+Licen[cs]e",
            re.IGNORECASE,
        ),
        DENY,
        "GPL (free-form license text): strong copyleft, incompatible with Apache-2.0 distribution",
    ),
    (
        re.compile(rf"{_NOT_A_LETTER}LGPL|\bLesser\s+General\s+Public|\bLibrary\s+General\s+Public", re.I),
        REVIEW,
        "LGPL (free-form license text): acceptable only when dynamically linked; never vendor it",
    ),
    (
        re.compile(rf"{_NOT_A_LETTER}BY[- ]?NC(?![A-Za-z])|\bnon[- ]?commercial\b", re.IGNORECASE),
        DENY,
        "non-commercial license (free-form license text)",
    ),
    (
        re.compile(rf"{_NOT_A_LETTER}SSPL(?![A-Za-z])|Server\s+Side\s+Public\s+License", re.IGNORECASE),
        DENY,
        "SSPL (free-form license text): service copyleft, not OSI-approved",
    ),
    (re.compile(r"\bElastic\s+License\b", re.IGNORECASE), DENY, "Elastic License: source-available"),
    (
        re.compile(rf"{_NOT_A_LETTER}BUSL(?![A-Za-z])|Business\s+Source\s+License", re.IGNORECASE),
        DENY,
        "Business Source License: source-available, use-restricted",
    ),
    (re.compile(r"Commons[- ]?Clause", re.IGNORECASE), DENY, "Commons Clause: forbids selling"),
    (
        re.compile(r"(?i:Responsible\s+AI\s+License|open[- ]?rail)|(?<![A-Za-z])RAIL(?![A-Za-z])"),
        DENY,
        "RAIL-type license (free-form license text): use restrictions pass to downstream users",
    ),
    (re.compile(r"\bPolyForm\b", re.IGNORECASE), DENY, "PolyForm: source-available, use-restricted"),
]
# Phrases that mention a license without applying it ("GPL-compatible", "not GPL").
_FREEFORM_NOISE = re.compile(r"\bGPL[- ]compatible\b|\bcompatible with (the )?GPL\b", re.IGNORECASE)

# Linking exceptions that turn a GPL "deny" into a "review".
LINKING_EXCEPTIONS = {
    "classpath-exception-2.0",
    "gcc-exception-3.1",
    "llvm-exception",
    "openjdk-assembly-exception-1.0",
}

# Free-form license strings / trove classifiers (lower-cased, whitespace collapsed) -> SPDX.
ALIASES: dict[str, str] = {
    "mit": "MIT",
    "mit license": "MIT",
    "the mit license": "MIT",
    "the mit license (mit)": "MIT",
    "mit licence": "MIT",
    "expat": "MIT",
    "mit/x11": "MIT",
    "apache": "Apache-2.0",
    "apache 2": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "apache-2": "Apache-2.0",
    "apache2": "Apache-2.0",
    "apache license": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache license version 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "apache software license 2.0": "Apache-2.0",
    "apache-2.0 license": "Apache-2.0",
    "asl 2.0": "Apache-2.0",
    "bsd": "LicenseRef-BSD",
    "bsd license": "LicenseRef-BSD",
    "bsd-like": "LicenseRef-BSD",
    "bsd 2-clause license": "BSD-2-Clause",
    "bsd 2-clause": "BSD-2-Clause",
    "bsd-2": "BSD-2-Clause",
    "simplified bsd": "BSD-2-Clause",
    "freebsd": "BSD-2-Clause",
    "bsd 3-clause license": "BSD-3-Clause",
    "bsd 3-clause": "BSD-3-Clause",
    "bsd-3": "BSD-3-Clause",
    "new bsd": "BSD-3-Clause",
    "new bsd license": "BSD-3-Clause",
    "modified bsd": "BSD-3-Clause",
    "revised bsd": "BSD-3-Clause",
    "isc": "ISC",
    "isc license": "ISC",
    "isc license (iscl)": "ISC",
    "psf": "PSF-2.0",
    "psf license": "PSF-2.0",
    "psfl": "PSF-2.0",
    "python software foundation license": "PSF-2.0",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "mpl 2.0": "MPL-2.0",
    "mpl2": "MPL-2.0",
    "the unlicense (unlicense)": "Unlicense",
    "the unlicense": "Unlicense",
    "cc0 1.0 universal (cc0 1.0) public domain dedication": "CC0-1.0",
    "cc0": "CC0-1.0",
    "public domain": "LicenseRef-Public-Domain",
    "zlib/libpng license": "Zlib",
    "historical permission notice and disclaimer (hpnd)": "HPND",
    "boost software license 1.0 (bsl-1.0)": "BSL-1.0",
    "other/proprietary license": "LicenseRef-Proprietary",
    "proprietary": "LicenseRef-Proprietary",
    "gnu general public license (gpl)": "GPL",
    "gnu general public license v2 (gplv2)": "GPL-2.0",
    "gnu general public license v2 or later (gplv2+)": "GPL-2.0-or-later",
    "gnu general public license v3 (gplv3)": "GPL-3.0",
    "gnu general public license v3 or later (gplv3+)": "GPL-3.0-or-later",
    "gnu lesser general public license v2 (lgplv2)": "LGPL-2.0",
    "gnu lesser general public license v2 or later (lgplv2+)": "LGPL-2.0-or-later",
    "gnu lesser general public license v3 (lgplv3)": "LGPL-3.0",
    "gnu lesser general public license v3 or later (lgplv3+)": "LGPL-3.0-or-later",
    "gnu library or lesser general public license (lgpl)": "LGPL",
    "gnu affero general public license v3": "AGPL-3.0",
    "gnu affero general public license v3 or later (agplv3+)": "AGPL-3.0-or-later",
    "server side public license": "SSPL-1.0",
    "elastic license 2.0": "Elastic-2.0",
}

# Trove classifier fragments that are not licenses.
NOT_A_LICENSE = {"dfsg approved", "osi approved", "unknown", ""}

_SPDX_TOKEN = re.compile(r"\s*(\(|\)|[A-Za-z0-9.+:\-]+)")
_SPDX_ID = re.compile(r"[A-Za-z0-9.+:\-]+")
_KNOWN_IDS = {k.lower(): k for k in ALLOWED}


# --------------------------------------------------------------------------------------------
# License expression evaluation
# --------------------------------------------------------------------------------------------
@dataclass
class Verdict:
    category: str  # allow | review | unknown | deny
    license: str  # normalized expression (or the raw text when unparseable)
    reasons: list[str] = field(default_factory=list)
    conditions: list[str] = field(default_factory=list)


def _norm_ws(text: str) -> str:
    return " ".join(text.split()).strip()


def _from_license_text(text: str) -> str | None:
    """Best-effort SPDX id for a full license text (package metadata, vendored LICENSE files)."""
    t = text.lower()
    if "commons clause" in t:
        return "LicenseRef-Commons-Clause"
    if "responsible ai license" in t or re.search(r"\bRAIL\b", text) or "openrail" in t:
        return "LicenseRef-RAIL"
    if "noncommercial" in t or "non-commercial" in t:
        return "CC-BY-NC-4.0" if "creative commons" in t else "LicenseRef-NonCommercial"
    if "server side public license" in t:
        return "SSPL-1.0"
    if "elastic license" in t:
        return "Elastic-2.0"
    if "business source license" in t:
        return "BUSL-1.1"
    if "functional source license" in t:
        return "FSL-1.1"
    if "gnu affero general public license" in t:
        return "AGPL-3.0"
    if "gnu lesser general public license" in t or "gnu library general public license" in t:
        return "LGPL"
    if "gnu general public license" in t:
        return "GPL"
    if "permission is hereby granted, free of charge" in t:
        return "MIT"
    if "apache license" in t and "version 2.0" in t:
        return "Apache-2.0"
    if "creative commons attribution-sharealike 3.0 unported" in t or (
        "attribution-sharealike 3.0 unported" in t and "creative commons legal code" in t
    ):
        return "CC-BY-SA-3.0"
    if "latex project public license" in t and "1.3c" in t:  # the GUST Font License, too
        return "LPPL-1.3c"
    if "mozilla public license" in t and "2.0" in t:
        return "MPL-2.0"
    if "redistribution and use in source and binary forms" in t:
        return "BSD-3-Clause" if "neither the name" in t else "BSD-2-Clause"
    if "permission to use, copy, modify, and/or distribute this software" in t:
        return "ISC"
    if "this is free and unencumbered software released into the public domain" in t:
        return "Unlicense"
    return None


def classify_id(lic_id: str) -> Verdict:
    """Verdict for a single license id (already alias-normalized)."""
    canonical = _KNOWN_IDS.get(lic_id.lower(), lic_id)
    if canonical in ALLOWED:
        cond = ALLOWED[canonical]
        return Verdict(ALLOW, canonical, conditions=[f"{canonical}: {cond}"] if cond else [])
    bare = re.sub(r"(\+|-only|-or-later)$", "", canonical)
    verdict: Verdict | None = None
    for pattern, reason in REVIEW_RULES:
        if pattern.search(bare):
            verdict = Verdict(REVIEW, canonical, reasons=[reason])
            break
    if verdict is None:
        for pattern, reason in DENY_RULES:
            if pattern.search(bare):
                verdict = Verdict(DENY, canonical, reasons=[reason])
                break
    # Free-form text rather than one id ("GNU GPL v3", "LGPL/GPL"): the anchored rules above can miss
    # or under-rate it, so the unanchored keyword scan runs too and the stricter verdict wins.
    if verdict is None or not _SPDX_ID.fullmatch(canonical):
        freeform = _freeform_verdict(canonical)
        if freeform is not None and (verdict is None or _RANK[freeform.category] > _RANK[verdict.category]):
            verdict = freeform
    if verdict is not None:
        return verdict
    return Verdict(UNKNOWN, canonical, reasons=[f"unknown license '{canonical}': verify and add an override"])


def _freeform_verdict(text: str) -> Verdict | None:
    """Unanchored keyword search (FREEFORM_RULES) over a string nothing else recognised."""
    cleaned = _FREEFORM_NOISE.sub(" ", text)
    hits = [(cat, reason) for pattern, cat, reason in FREEFORM_RULES if pattern.search(cleaned)]
    if not hits:
        return None
    worst = max(_RANK[cat] for cat, _ in hits)
    category = next(cat for cat, _ in hits if _RANK[cat] == worst)
    return Verdict(category, text, reasons=[reason for cat, reason in hits if cat == category])


def _combine(op: str, items: list[Verdict]) -> Verdict:
    """``OR`` takes the most permissive branch, ``AND`` the most restrictive one."""
    if len(items) == 1:
        return items[0]
    # AND binds tighter than OR, so only an OR operand inside an AND needs parentheses.
    shown = [f"({v.license})" if op == "AND" and " OR " in v.license else v.license for v in items]
    text = f" {op} ".join(shown)
    if op == "OR":
        best = min(items, key=lambda v: _RANK[v.category])
        return Verdict(best.category, text, list(best.reasons), list(best.conditions))
    worst = max(items, key=lambda v: _RANK[v.category])
    return Verdict(
        worst.category,
        text,
        [r for v in items if v.category == worst.category for r in v.reasons],
        [c for v in items for c in v.conditions],
    )


class _ParseError(ValueError):
    pass


def _parse_expression(tokens: list[str]) -> Verdict:
    pos = 0

    def peek() -> str | None:
        return tokens[pos] if pos < len(tokens) else None

    def take() -> str:
        nonlocal pos
        if pos >= len(tokens):
            raise _ParseError("unexpected end")
        tok = tokens[pos]
        pos += 1
        return tok

    def primary() -> Verdict:
        tok = take()
        if tok == "(":
            inner = or_expr()
            if take() != ")":
                raise _ParseError("expected )")
            return inner
        if tok == ")" or tok.upper() in {"AND", "OR", "WITH"}:
            raise _ParseError(f"unexpected {tok}")
        lic_id = ALIASES.get(tok.lower(), tok)
        verdict = classify_id(lic_id)
        nxt = peek()
        if nxt is not None and nxt.upper() == "WITH":
            take()
            exception = take()
            if re.search(r"commons[- ]?clause", exception, flags=re.IGNORECASE):
                return Verdict(
                    DENY, f"{verdict.license} WITH {exception}", ["Commons Clause: forbids selling"]
                )
            if verdict.category == DENY and exception.lower() in LINKING_EXCEPTIONS:
                return Verdict(
                    REVIEW,
                    f"{verdict.license} WITH {exception}",
                    [f"{verdict.license} with linking exception {exception}: check how it is linked"],
                )
            verdict = Verdict(
                verdict.category, f"{verdict.license} WITH {exception}", verdict.reasons, verdict.conditions
            )
        return verdict

    def and_expr() -> Verdict:
        items = [primary()]
        while (tok := peek()) is not None and tok.upper() == "AND":
            take()
            items.append(primary())
        return _combine("AND", items)

    def or_expr() -> Verdict:
        items = [and_expr()]
        while (tok := peek()) is not None and tok.upper() == "OR":
            take()
            items.append(and_expr())
        return _combine("OR", items)

    result = or_expr()
    if pos != len(tokens):
        raise _ParseError(f"trailing tokens {tokens[pos:]}")
    return result


def evaluate(raw: str) -> Verdict:
    """Verdict for a license string: SPDX expression, free-form name, classifier or full text."""
    text = _norm_ws(raw)
    if not text or text.lower() in NOT_A_LICENSE:
        return Verdict(UNKNOWN, "UNKNOWN", ["no license metadata"])
    alias = ALIASES.get(text.lower())
    if alias:
        return classify_id(alias)
    if "\n" in raw.strip() or len(text) > 120:
        guess = _from_license_text(raw)
        if guess:
            verdict = classify_id(guess)
            verdict.reasons.append("detected from the full license text")
            return verdict
    tokens: list[str] = []
    pos = 0
    while pos < len(text):
        m = _SPDX_TOKEN.match(text, pos)
        if not m:
            tokens = []
            break
        tokens.append(m.group(1))
        pos = m.end()
    if tokens:
        try:
            return _parse_expression(tokens)
        except _ParseError:
            pass
    return classify_id(text)  # last resort: deny/review patterns on the raw string


def evaluate_classifiers(raw: str) -> Verdict:
    """pip-licenses joins trove classifiers with '; ' (the 'License ::' prefix already stripped).

    Several license classifiers usually mean a dual license (OR), but may mean parts under different
    licenses (AND). When the readings disagree (e.g. 'MIT License; GPLv2+'), the package goes to review
    instead of being allowed or denied on a guess."""
    parts = [p for p in (_norm_ws(x) for x in raw.split(";")) if p.lower() not in NOT_A_LICENSE]
    if not parts:
        return Verdict(UNKNOWN, "UNKNOWN", ["no license metadata"])
    verdicts = [evaluate(p) for p in parts]
    as_or, as_and = _combine("OR", verdicts), _combine("AND", verdicts)
    if as_or.category == as_and.category:
        return as_and
    return Verdict(
        REVIEW,
        as_or.license,
        [
            f"several license classifiers ({'; '.join(parts)}): {as_or.category} if dual-licensed (OR), "
            f"{as_and.category} if both apply (AND); read the package's LICENSE"
        ],
        as_or.conditions,
    )


# --------------------------------------------------------------------------------------------
# Overrides
# --------------------------------------------------------------------------------------------
@dataclass
class Override:
    ecosystem: str
    package: str
    version: str
    license: str
    source: str
    decision: str | None = None
    reason: str = ""
    verified: str = ""
    note: str = ""
    used: bool = False
    stale: bool = False


_OVERRIDE_KEYS = {
    "ecosystem",
    "package",
    "version",
    "license",
    "source",
    "decision",
    "reason",
    "verified",
    "note",
}


# An override's version: exact, or a glob whose first component is a literal number ("3.3.*", "1.*").
_BOUNDED_VERSION = re.compile(r"^[0-9]+[.\-+a-zA-Z0-9]*(?:[*?][.\-+a-zA-Z0-9*?]*)?$")


def norm_name(ecosystem: str, name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower() if ecosystem == "python" else name


def load_overrides(path: Path) -> list[Override]:
    if not path.exists():
        return []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise SystemExit(_fatal(f"{path}: invalid TOML: {exc}")) from exc
    entries = data.get("override", [])
    unknown_top = set(data) - {"override"}
    if unknown_top:
        raise SystemExit(_fatal(f"{path}: unknown top-level keys {sorted(unknown_top)}"))
    result: list[Override] = []
    for i, entry in enumerate(entries, 1):
        where = f"{path.name} [[override]] #{i}"
        extra = set(entry) - _OVERRIDE_KEYS
        if extra:
            raise SystemExit(_fatal(f"{where}: unknown keys {sorted(extra)}"))
        for key in ("ecosystem", "package", "version", "license", "source"):
            if not str(entry.get(key, "")).strip():
                raise SystemExit(_fatal(f"{where}: '{key}' is required"))
        if entry["ecosystem"] not in {"python", "web"}:
            raise SystemExit(_fatal(f"{where}: ecosystem must be 'python' or 'web'"))
        if not str(entry["source"]).startswith("https://"):
            raise SystemExit(
                _fatal(f"{where}: 'source' must be an https:// URL where the license was verified")
            )
        if not _BOUNDED_VERSION.match(str(entry["version"])):
            raise SystemExit(
                _fatal(
                    f"{where}: version {entry['version']!r} must be exact or a glob with a fixed leading "
                    "component (e.g. '3.3.9' or '3.3.*'), so an upgrade forces re-verification"
                )
            )
        decision = entry.get("decision")
        if decision not in (None, "allow"):
            raise SystemExit(_fatal(f"{where}: decision may only be 'allow'"))
        if decision and not str(entry.get("reason", "")).strip():
            raise SystemExit(_fatal(f"{where}: decision = 'allow' needs a 'reason' (who decided and why)"))
        result.append(
            Override(
                ecosystem=entry["ecosystem"],
                package=norm_name(entry["ecosystem"], entry["package"]),
                version=str(entry["version"]),
                license=str(entry["license"]),
                source=str(entry["source"]),
                decision=decision,
                reason=str(entry.get("reason", "")),
                verified=str(entry.get("verified", "")),
                note=str(entry.get("note", "")),
            )
        )
    return result


def find_override(
    overrides: list[Override], ecosystem: str, name: str, versions: list[str]
) -> tuple[Override | None, Override | None]:
    """(matching override, stale override written for another version of the package)."""
    other_version = None
    for ov in overrides:
        if ov.ecosystem != ecosystem or ov.package != norm_name(ecosystem, name):
            continue
        if any(fnmatch.fnmatchcase(v, ov.version) for v in versions):
            ov.used = True
            return ov, None
        other_version = ov
    if other_version is not None:
        other_version.stale = True  # reported by the caller; not repeated as "matched nothing"
    return None, other_version


# --------------------------------------------------------------------------------------------
# Collection
# --------------------------------------------------------------------------------------------
@dataclass
class Finding:
    ecosystem: str
    name: str
    version: str
    license: str
    category: str  # allow | review | deny  (unknown is folded into review)
    reasons: list[str]
    conditions: list[str]
    scope: str  # runtime | dev | unknown
    source: str  # which metadata field decided (or "override")
    required_by: list[str] = field(default_factory=list)
    metadata_license: str = ""  # what the package metadata says, when an override changed the license


def _fatal(msg: str) -> int:
    print(f"check_licenses: error: {msg}", file=sys.stderr)
    return 2


def _run(cmd: list[str], cwd: Path | None = None, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)


def workspace_members() -> set[str]:
    root = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    globs = root.get("tool", {}).get("uv", {}).get("workspace", {}).get("members", [])
    names: set[str] = set()
    for pattern in globs:
        for d in REPO_ROOT.glob(pattern):
            pp = d / "pyproject.toml"
            if pp.is_file():
                name = tomllib.loads(pp.read_text(encoding="utf-8")).get("project", {}).get("name")
                if name:
                    names.add(norm_name("python", name))
    return names


def _parse_uv_export(text: str) -> dict[str, list[str]]:
    """``uv export`` requirements text -> {normalized name: [required-by...]}."""
    result: dict[str, list[str]] = {}
    current: str | None = None
    in_via = False
    for line in text.splitlines():
        if not line.strip():
            continue
        if not line.startswith((" ", "#")):
            spec = line.strip()
            if spec.startswith("-e "):  # editable workspace member: "-e ./packages/orange-core"
                spec = spec[3:].strip().rstrip("/").rsplit("/", 1)[-1]
            m = re.match(r"^([A-Za-z0-9._-]+)", spec)
            current = norm_name("python", m.group(1)) if m else None
            if current:
                result.setdefault(current, [])
            in_via = False
            continue
        if current is None or not line.startswith(" "):
            continue
        comment = line.strip().lstrip("#").strip()
        if comment.startswith("via"):
            rest = comment[3:].strip()
            in_via = True
            if rest:
                result[current].append(rest)
        elif in_via and comment:
            result[current].append(comment)
    return result


def python_scopes() -> tuple[set[str] | None, dict[str, list[str]]]:
    """(runtime package names or None if uv is unavailable, required-by map)."""
    uv = shutil.which("uv")
    if not uv:
        return None, {}
    base = [
        uv,
        "export",
        "--frozen",
        "--all-packages",
        "--no-hashes",
        "--format",
        "requirements-txt",
        "--no-header",
    ]
    full = _run([*base], cwd=REPO_ROOT, timeout=120)
    runtime = _run([*base, "--no-dev"], cwd=REPO_ROOT, timeout=120)
    if full.returncode != 0 or runtime.returncode != 0:
        return None, {}
    return set(_parse_uv_export(runtime.stdout)), _parse_uv_export(full.stdout)


def default_python() -> str:
    for candidate in (REPO_ROOT / ".venv" / "bin" / "python", REPO_ROOT / ".venv" / "Scripts" / "python.exe"):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def collect_python(
    python: str, overrides: list[Override], notes: list[str], *, pypi: bool = True
) -> list[Finding]:
    probe = _run([python, "-m", "piplicenses", "--version"], timeout=60)
    if probe.returncode != 0:
        raise SystemExit(
            _fatal(
                f"pip-licenses is not installed for {python}; run `uv sync --all-packages` "
                "(it is in the dev dependency group)"
            )
        )
    proc = _run([python, "-m", "piplicenses", "--format=json", "--from=all", "--with-system"], timeout=300)
    if proc.returncode != 0:
        raise SystemExit(_fatal(f"pip-licenses failed: {proc.stderr.strip()[:500]}"))
    rows = json.loads(proc.stdout)
    first_party = workspace_members()
    runtime, via = python_scopes()
    if runtime is None:
        notes.append("python: `uv` not found or `uv export` failed: runtime/dev scope unknown")

    def scope_of(key: str) -> str:
        return "unknown" if runtime is None else ("runtime" if key in runtime else "dev")

    findings: list[Finding] = []
    installed: set[str] = set()
    for row in rows:
        name, version = row["Name"], row["Version"]
        key = norm_name("python", name)
        installed.add(key)
        if key in first_party:
            continue
        ov, stale = find_override(overrides, "python", name, [version])
        if stale:
            notes.append(
                f"python: override for {name} {stale.version} is stale (installed {version}): re-verify"
            )
        findings.append(_judge_python(row, ov, scope_of(key), via.get(key, [])))

    # Packages locked only for other platforms / Python versions (Windows-only, 3.11-only ...) are not
    # installed here: judge them from their PyPI metadata for the exact locked version, so a version
    # bump in uv.lock is re-checked automatically.
    lock = REPO_ROOT / "uv.lock"
    if lock.exists():
        locked = tomllib.loads(lock.read_text(encoding="utf-8")).get("package", [])
        lock_only = sorted(
            (p["name"], str(p.get("version", "?")))
            for p in locked
            if norm_name("python", p["name"]) not in installed
            and norm_name("python", p["name"]) not in first_party
            and not {"editable", "virtual"} & set(p.get("source", {}))
        )
        if lock_only and pypi:
            findings += _collect_lock_only(lock_only, overrides, notes, scope_of, via)
        elif lock_only:
            notes.append(
                f"python: {len(lock_only)} locked package(s) are not installed on this platform and were not "
                f"checked (--offline): {', '.join(f'{n} {v}' for n, v in lock_only)}"
            )
    return findings


PYPI_JSON = "https://pypi.org/pypi/{name}/{version}/json"


def _pypi_row(name: str, version: str, timeout: float = 15.0) -> dict[str, str] | None:
    """pip-licenses-like row from PyPI's JSON API for one exact release; None if it does not exist.
    Raises OSError when PyPI cannot be reached."""
    import urllib.error
    import urllib.parse
    import urllib.request

    url = PYPI_JSON.format(name=urllib.parse.quote(name), version=urllib.parse.quote(version))
    req = urllib.request.Request(
        url, headers={"User-Agent": "orange-license-check", "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # fixed https:// URL
            info = json.load(resp).get("info", {})
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    classifiers = [
        c.split("::")[-1].strip() for c in info.get("classifiers") or [] if c.startswith("License ::")
    ]
    return {
        "Name": str(info.get("name") or name),
        "Version": version,
        "License-Expression": str(info.get("license_expression") or ""),
        "License-Metadata": str(info.get("license") or ""),
        "License-Classifier": "; ".join(classifiers),
    }


def _collect_lock_only(
    lock_only: list[tuple[str, str]],
    overrides: list[Override],
    notes: list[str],
    scope_of: Callable[[str], str],
    via: dict[str, list[str]],
) -> list[Finding]:
    findings: list[Finding] = []
    for i, (name, version) in enumerate(lock_only):
        key = norm_name("python", name)
        try:
            row = _pypi_row(name, version)
        except OSError as exc:  # URLError, timeouts, HTTP 5xx
            rest = ", ".join(f"{n} {v}" for n, v in lock_only[i:])
            notes.append(f"python: PyPI unreachable ({exc}); lock-only package(s) not checked: {rest}")
            break
        scope = scope_of(key)
        ov, stale = find_override(overrides, "python", name, [version])
        if stale:
            notes.append(
                f"python: override for {name} {stale.version} is stale (locked {version}): re-verify"
            )
        if row is None:
            meta = Verdict(UNKNOWN, "UNKNOWN", [f"{name} {version} not found on PyPI"])
            findings.append(_finding("python", name, version, meta, "PyPI", ov, scope, via.get(key, [])))
            continue
        findings.append(_judge_python(row, ov, scope, via.get(key, []), origin="PyPI (not installed here)"))
    return findings


def _python_metadata_verdict(row: dict[str, str]) -> tuple[str, Verdict]:
    """(deciding metadata field, verdict). PEP 639 expression > free-form License field > trove
    classifiers; pip-licenses' mixed "License" key is the fallback for older pip-licenses versions."""
    candidates: list[tuple[str, Verdict]] = []
    for key, judge in (
        ("License-Expression", evaluate),
        ("License-Metadata", evaluate),
        ("License-Classifier", evaluate_classifiers),
        ("License", evaluate),
    ):
        raw = row.get(key)
        if raw and raw.strip().upper() != "UNKNOWN":
            candidates.append((key, judge(raw)))
    known = [(k, v) for k, v in candidates if v.category != UNKNOWN]
    if known:
        source, verdict = known[0]
        conflicts = [(k, v) for k, v in known[1:] if v.category == DENY and verdict.category != DENY]
        if conflicts:
            k, v = conflicts[0]
            verdict = Verdict(
                REVIEW,
                verdict.license,
                [f"conflicting license metadata: {k} says {v.license}"],
                verdict.conditions,
            )
        return source, verdict
    if candidates:
        return candidates[0]
    return "none", Verdict(UNKNOWN, "UNKNOWN", ["no license metadata"])


def _judge_python(
    row: dict[str, str], ov: Override | None, scope: str, required_by: list[str], origin: str = ""
) -> Finding:
    source, meta = _python_metadata_verdict(row)
    if origin:
        source = f"{origin}: {source}"
    return _finding("python", row["Name"], row["Version"], meta, source, ov, scope, required_by)


def apply_override(meta: Verdict, source: str, ov: Override | None) -> tuple[Verdict, str, str]:
    """(verdict, source, metadata license if the override changed it).

    * Metadata DENY stays DENY: a denied license can't be overridden, only replaced.
    * A license set by the override is judged too (an override can't set a denied license).
    * ``decision = "allow"`` (+ reason) is the human sign-off: anything not denied becomes allowed.
    * Without a decision the override may only correct metadata that is already allowed (one
      permissive label for another); relabelling a review/unknown package needs the sign-off.
    """
    if ov is None:
        return meta, source, ""
    if meta.category == DENY:
        note = (
            f"override to '{ov.license}' ignored: the metadata says '{meta.license}' ({source}), and a "
            "denied license can't be overridden; replace the dependency or get the metadata fixed upstream"
        )
        return Verdict(DENY, meta.license, [*meta.reasons, note], meta.conditions), source, ""
    new = evaluate(ov.license)
    ov_source = f"override ({ov.source})"
    shown_meta = meta.license if meta.license != new.license else ""
    if new.category == DENY:
        return Verdict(DENY, new.license, [*new.reasons, "license set by an override"]), ov_source, shown_meta
    if ov.decision == "allow":
        return (
            Verdict(ALLOW, new.license, [f"accepted after review: {ov.reason}"], new.conditions),
            ov_source,
            shown_meta,
        )
    if meta.category == ALLOW:
        return new, ov_source, shown_meta
    note = (
        f"an override relabels it as '{ov.license}' but has no decision = \"allow\" + reason, so it is "
        "not applied (relabelling a review/unknown license needs a human sign-off)"
    )
    return Verdict(REVIEW, meta.license, [*meta.reasons, note], meta.conditions), source, ""


def _finding(
    ecosystem: str,
    name: str,
    version: str,
    meta: Verdict,
    source: str,
    ov: Override | None,
    scope: str,
    required_by: list[str],
) -> Finding:
    verdict, source, metadata_license = apply_override(meta, source, ov)
    category = REVIEW if verdict.category == UNKNOWN else verdict.category
    return Finding(
        ecosystem,
        name,
        version,
        verdict.license,
        category,
        list(verdict.reasons),
        list(verdict.conditions),
        scope,
        source,
        required_by,
        metadata_license,
    )


def collect_web(web_dir: Path, overrides: list[Override], notes: list[str], require: bool) -> list[Finding]:
    pnpm = shutil.which("pnpm")
    problem = None
    if not pnpm:
        problem = "pnpm not found"
    elif not (web_dir / "node_modules").is_dir():
        problem = f"{web_dir}/node_modules missing (run `pnpm --dir web install --frozen-lockfile`)"
    if problem:
        if require:
            raise SystemExit(_fatal(f"web: {problem}"))
        notes.append(f"web: skipped ({problem})")
        return []

    def listing(prod: bool) -> dict[str, list[dict[str, object]]]:
        cmd = [pnpm, "--dir", str(web_dir), "-r", "licenses", "list", "--json"]
        if prod:
            cmd.append("--prod")
        proc = _run(cmd, timeout=300)
        if proc.returncode != 0:
            raise SystemExit(
                _fatal(f"`{' '.join(cmd[1:])}` failed: {(proc.stderr or proc.stdout).strip()[:500]}")
            )
        out = proc.stdout.strip()
        return json.loads(out) if out else {}

    everything = listing(prod=False)
    prod_names = {str(p["name"]) for pkgs in listing(prod=True).values() for p in pkgs}
    first_party: set[str] = set()
    for pj in [web_dir / "package.json", *web_dir.glob("*/package.json")]:
        try:
            first_party.add(json.loads(pj.read_text(encoding="utf-8"))["name"])
        except (OSError, KeyError, json.JSONDecodeError):
            pass

    findings: list[Finding] = []
    for group_license, pkgs in everything.items():
        for pkg in pkgs:
            name = str(pkg["name"])
            if name in first_party:
                continue
            versions = [str(v) for v in pkg.get("versions", [])]  # type: ignore[union-attr]
            raw = str(pkg.get("license") or group_license or "")
            ov, stale = find_override(overrides, "web", name, versions)
            if stale:
                notes.append(
                    f"web: override for {name} {stale.version} is stale (installed {', '.join(versions)})"
                )
            scope = "runtime" if name in prod_names else "dev"
            findings.append(
                _finding(
                    "web", name, ", ".join(versions), evaluate(raw), "package.json license", ov, scope, []
                )
            )
    return findings


VENDORED_LICENSE_FILES = ("LICENSE", "LICENCE", "COPYING")
NOTICE_FILES = ("NOTICE",)
_COMMIT_SHA = re.compile(r"\b[0-9a-f]{40}\b")
_SHA256 = re.compile(r"\b[0-9a-f]{64}\b")
_D1_COPY = "D1': copyleft/restricted code may only be re-implemented, never copied"


def _files_starting(folder: Path, prefixes: tuple[str, ...]) -> list[Path]:
    """Files directly in ``folder`` whose upper-cased name starts with a prefix (LICENSE.txt, NOTICE.md ...)."""
    return sorted(f for f in folder.iterdir() if f.is_file() and f.name.upper().startswith(prefixes))


def _license_file_verdict(path: Path) -> Verdict:
    text = path.read_text(encoding="utf-8", errors="replace")
    guess = _from_license_text(text)
    if guess:
        return classify_id(guess)
    return Verdict(UNKNOWN, "UNKNOWN", [f"unrecognised license text in {path.name}"])


def _sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass
class _Upstream:
    path: Path
    text: str
    commits: set[str]
    license_sha256: set[str]  # sha256 recorded for the upstream LICENSE file


def _read_upstream(path: Path) -> _Upstream:
    text = path.read_text(encoding="utf-8", errors="replace")
    shas = {
        m.group(0)
        for line in text.splitlines()
        if re.search(r"`(LICEN[CS]E|COPYING)[^`]*`", line)
        for m in _SHA256.finditer(line)
    }
    return _Upstream(path, text, set(_COMMIT_SHA.findall(text)), shas)


def _upstream_for(third_party: Path, project: str) -> _Upstream | None:
    """``third_party/<project>/UPSTREAM.md``, project name matched case-insensitively."""
    if not third_party.is_dir():
        return None
    for d in third_party.iterdir():
        if d.is_dir() and d.name.lower() == project.lower() and (d / "UPSTREAM.md").is_file():
            return _read_upstream(d / "UPSTREAM.md")
    return None


def _license_checks(folder: Path, upstream: _Upstream | None, *, what: str) -> tuple[Verdict, list[str]]:
    """Verdict of the LICENSE file in ``folder`` + problems (missing NOTICE note, LICENSE hash mismatch)."""
    lic_files = _files_starting(folder, VENDORED_LICENSE_FILES)
    problems: list[str] = []
    if not lic_files:
        return (
            Verdict(
                DENY,
                "NONE",
                [f"no LICENSE file in {what}: material without its license may not be copied (D1')"],
            ),
            problems,
        )
    verdict = _license_file_verdict(lic_files[0])
    if verdict.category == DENY:
        verdict.reasons.append(_D1_COPY)
    if upstream is not None and upstream.license_sha256:
        digest = _sha256(lic_files[0])
        if digest not in upstream.license_sha256:
            problems.append(
                f"{lic_files[0].name} (sha256 {digest[:12]}...) differs from the upstream LICENSE recorded in "
                f"{_rel(upstream.path)}"
            )
    if verdict.license == "Apache-2.0" and not _files_starting(folder, NOTICE_FILES):
        if upstream is None or "notice" not in upstream.text.lower():
            problems.append(
                "Apache-2.0: keep the upstream NOTICE, or state in UPSTREAM.md that there is none"
            )
    return verdict, problems


def _vendored_finding(rel: str, verdict: Verdict, problems: list[str], source: str) -> Finding:
    if problems and verdict.category in (ALLOW, UNKNOWN):
        verdict = Verdict(REVIEW, verdict.license, verdict.reasons + problems, verdict.conditions)
    elif problems:
        verdict = Verdict(verdict.category, verdict.license, verdict.reasons + problems, verdict.conditions)
    return _finding("vendored", rel, "-", verdict, source, None, "vendored", [])


def _rel(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT)) if path.is_relative_to(REPO_ROOT) else str(path)


def _skill_front_matter(skill_md: Path) -> dict[str, object]:
    text = skill_md.read_text(encoding="utf-8", errors="replace")
    m = re.match(r"^---\s*\n(.*?)\n---\s*(\n|$)", text, flags=re.DOTALL)
    if not m:
        return {}
    block = m.group(1)
    try:
        import yaml  # PyYAML is installed in the project venv; fall back to a regex without it

        data = yaml.safe_load(block)
        return data if isinstance(data, dict) else {}
    except ImportError:
        found: dict[str, object] = {}
        lic = re.search(r"^license:\s*(.+)$", block, flags=re.MULTILINE)
        if lic:
            found["license"] = lic.group(1).strip().strip("\"'")
        src = re.search(r"^\s+source:\s*[\"']?([^\"'\n#]+)", block, flags=re.MULTILINE)
        if src:
            found["metadata"] = {"orange": {"source": src.group(1).strip()}}
        return found
    except Exception:  # malformed YAML: the skill loader reports it; here it just has no source
        return {}


def _collect_ported_skills(skills_dir: Path, third_party: Path) -> list[Finding]:
    """content/skills/<skill>/ whose SKILL.md says ``metadata.orange.source: "<Project>@<commit>"`` is a
    port: it needs the upstream LICENSE next to it and a matching third_party/<Project>/UPSTREAM.md."""
    findings: list[Finding] = []
    if not skills_dir.is_dir():
        return findings
    for skill in sorted(d for d in skills_dir.iterdir() if d.is_dir() and (d / "SKILL.md").is_file()):
        fm = _skill_front_matter(skill / "SKILL.md")
        meta = fm.get("metadata")
        orange = meta.get("orange") if isinstance(meta, dict) else None
        source = str(orange.get("source") or "").strip() if isinstance(orange, dict) else ""
        declared = str(fm.get("license") or "").strip()
        license_files = _files_starting(skill, VENDORED_LICENSE_FILES + NOTICE_FILES)
        if not source:
            if license_files:
                found = _license_file_verdict(license_files[0])
                if found.category == DENY:
                    found.reasons.append(_D1_COPY)
                else:
                    found = Verdict(REVIEW, found.license, [], found.conditions)
                no_source = (
                    "has a LICENSE/NOTICE file but no metadata.orange.source: record where it came from"
                )
                findings.append(_vendored_finding(_rel(skill), found, [no_source], "SKILL.md"))
            continue
        project, _, commit = source.partition("@")
        upstream = _upstream_for(third_party, project.strip())
        verdict, problems = _license_checks(skill, upstream, what=f"ported skill {skill.name}")
        if upstream is None:
            problems.append(
                f"metadata.orange.source is {source!r} but third_party/{project}/UPSTREAM.md is missing"
            )
        elif not commit or commit.strip() not in upstream.commits:
            problems.append(
                f"source commit {commit or '(none)'} is not the commit recorded in {_rel(upstream.path)}"
            )
        if declared:
            stated = evaluate(declared.split("(")[0].strip() or declared)
            if stated.category == DENY:
                verdict = Verdict(DENY, stated.license, [*stated.reasons, _D1_COPY])
        findings.append(_vendored_finding(_rel(skill), verdict, problems, f"ported from {source}"))
    return findings


def collect_vendored(third_party: Path, notes: list[str]) -> list[Finding]:
    """Plan D1': material copied from other projects must come from a permissively licensed project,
    keep its LICENSE (and NOTICE for Apache) and record the upstream commit. Checked locations:

    * ``third_party/<project>/``: LICENSE + UPSTREAM.md (full commit; LICENSE sha256 if recorded);
    * ``schemas/third_party/<project>/``: LICENSE + a matching ``third_party/<project>/UPSTREAM.md``;
    * ``content/skills/<skill>/`` with ``metadata.orange.source``: LICENSE + matching UPSTREAM.md;
    * a folder under ``packages/<package>/src/`` holding a LICENSE*/COPYING*/NOTICE* file (third-party
      data shipped inside a wheel, e.g. ``orange_core/pdftext/data/mapping-resources-pdf/``): its own
      LICENSE (same rules) and a matching ``third_party/<folder name>/UPSTREAM.md`` with the commit;
    * any other LICENSE*/NOTICE* file under ``content/`` or ``schemas/`` (third-party data such as
      ``content/catalog/NOTICE.md``): its license text must be allowed.
    """
    findings: list[Finding] = []
    seen: set[Path] = set()
    if third_party.is_dir():
        for project in sorted(p for p in third_party.iterdir() if p.is_dir() and not p.name.startswith(".")):
            seen.add(project)
            up_path = project / "UPSTREAM.md"
            upstream = _read_upstream(up_path) if up_path.is_file() else None
            verdict, problems = _license_checks(project, upstream, what=project.name)
            if upstream is None:
                problems.append("no UPSTREAM.md recording source, upstream commit and license (D1')")
            elif not upstream.commits:
                problems.append("UPSTREAM.md does not record a full 40-hex upstream commit")
            findings.append(_vendored_finding(_rel(project), verdict, problems, "LICENSE file"))

    root = third_party.parent
    schemas_tp = root / "schemas" / "third_party"
    if schemas_tp.is_dir():
        for project in sorted(p for p in schemas_tp.iterdir() if p.is_dir() and not p.name.startswith(".")):
            seen.add(project)
            upstream = _upstream_for(third_party, project.name)
            verdict, problems = _license_checks(project, upstream, what=_rel(project))
            if upstream is None:
                problems.append(f"no matching third_party/{project.name}/UPSTREAM.md (D1')")
            findings.append(_vendored_finding(_rel(project), verdict, problems, "LICENSE file"))

    # Third-party data inside a wheel: a package folder with a license file
    packages_dir = root / "packages"
    folders: set[Path] = set()
    if packages_dir.is_dir():
        for path in packages_dir.glob("*/src/**/*"):
            if path.is_file() and "__pycache__" not in path.parts and path.name.upper().startswith(
                VENDORED_LICENSE_FILES + NOTICE_FILES
            ):
                folders.add(path.parent)
    for folder in sorted(folders):
        seen.add(folder)
        upstream = _upstream_for(third_party, folder.name)
        verdict, problems = _license_checks(folder, upstream, what=_rel(folder))
        if upstream is None:
            problems.append(f"no matching third_party/{folder.name}/UPSTREAM.md (D1')")
        elif not upstream.commits:
            problems.append(f"{_rel(upstream.path)} does not record a full 40-hex upstream commit")
        findings.append(_vendored_finding(_rel(folder), verdict, problems, "LICENSE file (package data)"))

    skills_dir = root / "content" / "skills"
    findings += _collect_ported_skills(skills_dir, third_party)
    if skills_dir.is_dir():
        seen.update(d for d in skills_dir.iterdir() if d.is_dir() and (d / "SKILL.md").is_file())

    # Any other license / notice file under content/ or schemas/ marks third-party material.
    for top in (root / "content", root / "schemas"):
        if not top.is_dir():
            continue
        for path in sorted(top.rglob("*")):
            if not path.is_file() or not path.name.upper().startswith(VENDORED_LICENSE_FILES + NOTICE_FILES):
                continue
            if any(parent in seen for parent in path.parents):
                continue
            verdict = _license_file_verdict(path)
            if verdict.category == DENY:
                verdict.reasons.append(_D1_COPY)
            findings.append(_vendored_finding(_rel(path), verdict, [], "license/notice file"))
    if not findings:
        notes.append("vendored: no third-party material found (third_party/, schemas/third_party/, content/)")
    return findings


# --------------------------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------------------------
def _line(f: Finding) -> str:
    via = (
        f"  (via {', '.join(f.required_by[:3])}{', ...' if len(f.required_by) > 3 else ''})"
        if f.required_by
        else ""
    )
    why = "; ".join(f.reasons)
    lic = f"{f.license}; metadata: {f.metadata_license}" if f.metadata_license else f.license
    return f"  {f.ecosystem:6} {f.name} {f.version}  [{lic}]  {f.scope}  -- {why}{via}"


def _gh_escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def report(
    findings: list[Finding],
    notes: list[str],
    overrides: list[Override],
    verbose: bool,
    strict: bool,
    checked: set[str],
) -> int:
    denied = sorted((f for f in findings if f.category == DENY), key=lambda f: (f.ecosystem, f.name.lower()))
    review = sorted(
        (f for f in findings if f.category == REVIEW), key=lambda f: (f.ecosystem, f.name.lower())
    )
    conditional = sorted(
        (f for f in findings if f.category == ALLOW and f.conditions),
        key=lambda f: (f.ecosystem, f.name.lower()),
    )
    per_eco = Counter(f.ecosystem for f in findings)
    print("License check (plan D12: dependencies must be Apache-2.0 compatible)")
    for eco in ("python", "web", "vendored"):
        if per_eco.get(eco):
            counts = Counter(f.license for f in findings if f.ecosystem == eco)
            top = ", ".join(f"{lic} {n}" for lic, n in counts.most_common(12))
            what = "ported/third-party locations" if eco == "vendored" else "third-party packages"
            print(f"  {eco}: {per_eco[eco]} {what} ({top}{', ...' if len(counts) > 12 else ''})")
    for note in notes:
        print(f"  note: {note}")
    for ov in overrides:
        if ov.ecosystem in checked and not ov.used and not ov.stale:
            print(
                f"  note: override for {ov.ecosystem} package {ov.package} {ov.version} matched nothing (stale?)"
            )

    print(f"\nDENIED ({len(denied)})")
    for f in denied:
        print(_line(f))
    print(f"\nREVIEW ({len(review)}) - unknown licenses and licenses with conditions a human must check")
    for f in review:
        print(_line(f))
    if verbose:
        print(f"\nALLOWED WITH CONDITIONS ({len(conditional)})")
        for f in conditional:
            print(
                f"  {f.ecosystem:6} {f.name} {f.version}  [{f.license}]  {f.scope}  -- {'; '.join(f.conditions)}"
            )
    else:
        kinds = Counter(c.split(":")[0] for f in conditional for c in f.conditions)
        if kinds:
            print(
                f"\nallowed with conditions: {', '.join(f'{k} x{n}' for k, n in kinds.items())} (-v to list)"
            )

    failed = bool(denied) or (strict and bool(review))
    verdict = "FAIL" if failed else "OK"
    print(
        f"\nResult: {verdict} - {len(denied)} denied, {len(review)} to review{' (strict)' if strict else ''}"
    )

    if os.environ.get("GITHUB_ACTIONS") == "true":
        for f in denied:
            print(f"::error title=License denied::{_gh_escape(_line(f).strip())}")
        for f in review:
            print(f"::warning title=License review::{_gh_escape(_line(f).strip())}")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as fh:
                ecos = "+".join(sorted(per_eco)) or "none"
                fh.write(f"### License check ({ecos}): {verdict}\n\n")
                fh.write(f"{len(findings)} packages, {len(denied)} denied, {len(review)} to review.\n\n")
                if denied or review:
                    fh.write(
                        "| verdict | ecosystem | package | version | license | scope | why |\n|---|---|---|---|---|---|---|\n"
                    )
                    for f in denied + review:
                        why = "; ".join(f.reasons).replace("|", "/")
                        fh.write(
                            f"| {f.category} | {f.ecosystem} | {f.name} | {f.version} | `{f.license}` | {f.scope} | {why} |\n"
                        )
                    fh.write("\n")
    return 1 if failed else 0


# --------------------------------------------------------------------------------------------
# Self-test (run in CI and by scripts/check_all.sh): the policy table must keep doing what it says.
# --------------------------------------------------------------------------------------------
EVALUATE_CASES: list[tuple[str, str]] = [
    # SPDX ids and expressions
    ("MIT", ALLOW),
    ("Apache-2.0 OR GPL-2.0-only", ALLOW),
    ("MIT AND GPL-3.0-or-later", DENY),
    ("(MIT OR Apache-2.0) AND BSD-3-Clause", ALLOW),
    ("MPL-2.0", ALLOW),
    ("GPL-3.0-only", DENY),
    ("GPL-2.0-only WITH Classpath-exception-2.0", REVIEW),
    ("LGPL-3.0-only", REVIEW),
    ("AGPL-3.0-or-later", DENY),
    ("SSPL-1.0", DENY),
    ("Elastic-2.0", DENY),
    ("BUSL-1.1", DENY),
    ("Apache-2.0 WITH Commons-Clause", DENY),
    ("CC-BY-NC-4.0", DENY),
    ("CC-BY-NC-SA-4.0", DENY),
    ("CC-BY-4.0", REVIEW),
    ("CC-BY-SA-4.0", REVIEW),
    ("LPPL-1.3c", REVIEW),
    ("Creative Commons Legal Code\n\nAttribution-ShareAlike 3.0 Unported\n\nLicense", REVIEW),
    ("CC0-1.0", ALLOW),
    ("OpenRAIL-M", DENY),
    ("UNLICENSED", REVIEW),
    ("SEE LICENSE IN LICENSE.md", UNKNOWN),
    ("", UNKNOWN),
    # free-form names and classifiers
    ("MIT License", ALLOW),
    ("BSD License", ALLOW),
    ("Apache Software License", ALLOW),
    ("GNU General Public License v3 (GPLv3)", DENY),
    ("GNU Lesser General Public License v3 (LGPLv3)", REVIEW),
    # free-form spellings that are not SPDX ids (unanchored fallback)
    ("GNU GPL v3", DENY),
    ("GNU AGPL v3", DENY),
    ("Affero GPL", DENY),
    ("MIT License, GPL", DENY),
    ("GPLv2+", DENY),
    ("GNU LGPL v2.1", REVIEW),
    ("LGPL/GPL", DENY),  # free-form: the worst keyword wins
    ("LGPL or GPL", REVIEW),  # parses as the SPDX expression "LGPL OR GPL": the better branch
    ("CC BY-NC 4.0", DENY),
    ("Creative Commons Attribution-NonCommercial 4.0", DENY),
    ("free for non-commercial use", DENY),
    ("Server Side Public License v1", DENY),
    ("Business Source License 1.1", DENY),
    ("BigScience RAIL License v1.0", DENY),
    ("PolyForm Noncommercial 1.0.0", DENY),
    ("Python Software Foundation License (GPL-compatible)", UNKNOWN),
    ("Dual License", UNKNOWN),
]

LICENSE_TEXT_CASES: list[tuple[str, str]] = [
    (
        "The styles are distributed under the **Creative Commons Attribution-ShareAlike 3.0 Unported**\n"
        "license. The legal code is kept in `third_party/csl-styles/LICENSE`.",
        "CC-BY-SA-3.0",
    ),
    (
        "This work may be distributed and/or modified under the conditions\n% of the LaTeX Project Public License, "
        "either version 1.3c of this license or any later version.",
        "LPPL-1.3c",
    ),
]

CLASSIFIER_CASES: list[tuple[str, str]] = [
    ("MIT License", ALLOW),
    ("MIT License; Apache Software License", ALLOW),
    (
        "MIT License; GNU General Public License v2 or later (GPLv2+)",
        REVIEW,
    ),  # dual or mixed: a human reads it
    ("GNU General Public License v3 (GPLv3); GNU Affero General Public License v3", DENY),
    ("OSI Approved; UNKNOWN", UNKNOWN),
]


def _ov(license_: str, decision: str | None = None) -> Override:
    return Override("python", "pkg", "1.0", license_, "https://example.org/LICENSE", decision, "test")


# (metadata expression, override, expected category after the override)
OVERRIDE_CASES: list[tuple[str, Override | None, str]] = [
    ("", _ov("MIT"), REVIEW),  # missing metadata: relabel needs decision = "allow"
    ("", _ov("MIT", "allow"), ALLOW),
    ("BSD License", _ov("BSD-3-Clause"), ALLOW),  # permissive -> more precise permissive
    ("LGPL-3.0-only", _ov("MIT"), REVIEW),  # can't launder a review license by relabelling it
    ("LGPL-3.0-only", _ov("LGPL-3.0-only", "allow"), ALLOW),  # human sign-off
    ("CC-BY-4.0", _ov("CC-BY-4.0", "allow"), ALLOW),  # data package signed off
    ("GPL-3.0-only", _ov("MIT"), DENY),  # denied metadata can't be overridden
    ("GPL-3.0-only", _ov("MIT", "allow"), DENY),
    ("MIT", _ov("GPL-3.0-only", "allow"), DENY),  # an override can't set a denied license
]

VERSION_CASES: list[tuple[str, bool]] = [
    ("3.3.9", True),
    ("3.3.*", True),
    ("1.0.30001828", True),
    ("2.0.0rc1", True),
    ("*", False),
    ("*.1", False),
    ("", False),
]


def _self_test_vendored(tmp: Path) -> tuple[int, list[str]]:
    """Builds a fake repo layout and checks the D1' rules on it."""
    apache = "Apache License\nVersion 2.0, January 2004\nhttp://www.apache.org/licenses/\n"
    mit = "MIT License\n\nPermission is hereby granted, free of charge, to any person obtaining a copy\n"
    commit = "a" * 40
    import hashlib

    good_sha = hashlib.sha256(apache.encode()).hexdigest()
    tp = tmp / "third_party"
    for name in ("Good", "Changed"):
        (tp / name).mkdir(parents=True)
        (tp / name / "UPSTREAM.md").write_text(
            f"| Commit | `{commit}` |\n| `LICENSE` | `{good_sha}` |\n| NOTICE | none |\n", encoding="utf-8"
        )
    (tp / "Good" / "LICENSE").write_text(apache, encoding="utf-8")
    (tp / "Changed" / "LICENSE").write_text(apache + "edited\n", encoding="utf-8")
    (tp / "NoLicense").mkdir()
    (tp / "NoLicense" / "UPSTREAM.md").write_text(f"`{commit}`", encoding="utf-8")

    schemas = tmp / "schemas" / "third_party"
    (schemas / "good").mkdir(parents=True)
    (schemas / "good" / "LICENSE").write_text(apache, encoding="utf-8")
    (schemas / "orphan").mkdir()
    (schemas / "orphan" / "LICENSE").write_text(apache, encoding="utf-8")

    skills = tmp / "content" / "skills"

    def skill(name: str, source: str | None, license_text: str | None, declared: str = "") -> None:
        d = skills / name
        d.mkdir(parents=True)
        meta = f'metadata:\n  orange:\n    source: "{source}"\n' if source else ""
        lic = f"license: {declared}\n" if declared else ""
        (d / "SKILL.md").write_text(f"---\nname: {name}\n{lic}{meta}---\n\n# {name}\n", encoding="utf-8")
        if license_text is not None:
            (d / "LICENSE.txt").write_text(license_text, encoding="utf-8")

    skill("port-ok", f"Good@{commit}", apache)
    skill("port-no-license", f"Good@{commit}", None)
    skill("port-wrong-commit", f"Good@{'b' * 40}", apache)
    skill("port-unknown-upstream", f"Elsewhere@{commit}", apache)
    skill("port-nc", f"Good@{commit}", apache, declared="CC BY-NC 4.0")
    skill("own", None, None)
    skill("own-with-license", None, mit)
    skill("own-with-gpl", None, "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n")
    (tmp / "content" / "catalog").mkdir(parents=True)
    (tmp / "content" / "catalog" / "NOTICE.md").write_text("Data under the MIT License.\n\n" + mit, "utf-8")
    (tmp / "content" / "models").mkdir(parents=True)
    (tmp / "content" / "models" / "LICENSE").write_text(
        "BigScience RAIL License v1.0\nResponsible AI License with use-based restrictions\n", "utf-8"
    )

    data = tmp / "packages" / "demo" / "src" / "demo_pkg" / "data"
    bsd = ("Copyright 2019 Example. All rights reserved.\n\nRedistribution and use in source and binary forms, "
           "with or without modification, are permitted ... Neither the name of Example nor ...\n")  # fmt: skip
    for name in ("good", "orphan"):
        (data / name).mkdir(parents=True)
        (data / name / "LICENSE.txt").write_text(apache if name == "good" else bsd, encoding="utf-8")
        (data / name / "table.bin").write_bytes(b"\0")
    (data / "nolicense").mkdir()
    (data / "nolicense" / "NOTICE.md").write_text("Data from somewhere.\n", encoding="utf-8")

    got = {Path(f.name).relative_to(tmp).as_posix(): f.category for f in collect_vendored(tp, [])}
    expected = {
        "third_party/Good": ALLOW,
        "third_party/Changed": REVIEW,  # LICENSE differs from the sha256 recorded in UPSTREAM.md
        "third_party/NoLicense": DENY,
        "schemas/third_party/good": ALLOW,
        "schemas/third_party/orphan": REVIEW,  # no third_party/orphan/UPSTREAM.md
        "content/skills/port-ok": ALLOW,
        "content/skills/port-no-license": DENY,
        "content/skills/port-wrong-commit": REVIEW,
        "content/skills/port-unknown-upstream": REVIEW,
        "content/skills/port-nc": DENY,
        "content/skills/own-with-license": REVIEW,
        "content/skills/own-with-gpl": DENY,
        "content/catalog/NOTICE.md": ALLOW,
        "content/models/LICENSE": DENY,
        "packages/demo/src/demo_pkg/data/good": ALLOW,  # third_party/Good/UPSTREAM.md, LICENSE sha256 matches
        "packages/demo/src/demo_pkg/data/orphan": REVIEW,  # no third_party/orphan/UPSTREAM.md
        "packages/demo/src/demo_pkg/data/nolicense": DENY,  # a NOTICE but no LICENSE
    }
    errors = [
        f"vendored {name}: expected {cat}, got {got.get(name, 'nothing')}"
        for name, cat in expected.items()
        if got.get(name) != cat
    ]
    errors += [
        f"vendored {name}: unexpected finding ({cat})" for name, cat in got.items() if name not in expected
    ]
    return len(expected), errors


def self_test() -> int:
    import tempfile

    errors: list[str] = []
    for raw, want in EVALUATE_CASES:
        got = evaluate(raw).category
        if got != want:
            errors.append(f"evaluate({raw!r}) = {got}, expected {want}")
    for raw, want in LICENSE_TEXT_CASES:
        got = _from_license_text(raw)
        if got != want:
            errors.append(f"license text {raw!r} = {got}, expected {want}")
    for raw, want in CLASSIFIER_CASES:
        got = evaluate_classifiers(raw).category
        if got != want:
            errors.append(f"evaluate_classifiers({raw!r}) = {got}, expected {want}")
    for meta_raw, ov, want in OVERRIDE_CASES:
        verdict, _, _ = apply_override(evaluate(meta_raw), "test", ov)
        got = REVIEW if verdict.category == UNKNOWN else verdict.category
        if got != want:
            errors.append(
                f"override {ov and (ov.license, ov.decision)} on {meta_raw!r} = {got}, expected {want}"
            )
    for version, ok in VERSION_CASES:
        if bool(_BOUNDED_VERSION.match(version)) != ok:
            errors.append(f"override version {version!r}: accepted={not ok}, expected accepted={ok}")
    with tempfile.TemporaryDirectory(prefix="check-licenses-") as tmp:
        n_vendored, vendored_errors = _self_test_vendored(Path(tmp).resolve())
    errors += vendored_errors
    total = (
        len(EVALUATE_CASES)
        + len(LICENSE_TEXT_CASES)
        + len(CLASSIFIER_CASES)
        + len(OVERRIDE_CASES)
        + len(VERSION_CASES)
        + n_vendored
    )
    for e in errors:
        print(f"FAIL {e}")
    print(f"check_licenses self-test: {total - len(errors)}/{total} passed")
    return 1 if errors else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="check_licenses.py", description=__doc__.splitlines()[0])
    parser.add_argument("--only", choices=("all", "python", "web", "vendored"), default="all")
    parser.add_argument("--python", default=None, help="Python of the env to inspect (default: repo .venv)")
    parser.add_argument("--web-dir", type=Path, default=REPO_ROOT / "web")
    parser.add_argument(
        "--require-web", action="store_true", help="fail (exit 2) if the web deps cannot be listed"
    )
    parser.add_argument("--overrides", type=Path, default=DEFAULT_OVERRIDES)
    parser.add_argument("--strict", action="store_true", help="also exit 1 when packages need review")
    parser.add_argument("--json", type=Path, default=None, help="write the full machine-readable report here")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="do not query PyPI for locked packages that are not installed on this platform",
    )
    parser.add_argument("--self-test", action="store_true", help="run the checker's own test table and exit")
    parser.add_argument("-v", "--verbose", action="store_true")
    ns = parser.parse_args(argv)
    if ns.self_test:
        return self_test()

    overrides = load_overrides(ns.overrides)
    notes: list[str] = []
    findings: list[Finding] = []
    if ns.only in ("all", "python"):
        findings += collect_python(ns.python or default_python(), overrides, notes, pypi=not ns.offline)
    if ns.only in ("all", "python", "vendored"):
        findings += collect_vendored(REPO_ROOT / "third_party", notes)
    if ns.only in ("all", "web"):
        findings += collect_web(
            ns.web_dir.resolve(), overrides, notes, require=ns.require_web or ns.only == "web"
        )

    checked = {"python"} if ns.only in ("all", "python") else set()
    if ns.only in ("all", "web") and not any(n.startswith("web: skipped") for n in notes):
        checked.add("web")
    status = report(findings, notes, overrides, ns.verbose, ns.strict, checked)
    if ns.json:
        ns.json.parent.mkdir(parents=True, exist_ok=True)
        ns.json.write_text(
            json.dumps(
                {
                    "status": "fail" if status else "ok",
                    "notes": notes,
                    "packages": [asdict(f) for f in findings],
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
    return status


if __name__ == "__main__":
    sys.exit(main())
