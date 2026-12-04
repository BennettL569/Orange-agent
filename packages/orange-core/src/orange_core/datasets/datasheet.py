"""``data/DATASHEET.md``: a generated view of the dataset registry (plan §5.1).

The registry is authoritative (``.orange/events``, slice ``datasets``); this file is rewritten after
every change, in the workspace's ``ui_locale`` (like the generated point views), and says so in its first
line. Edit a dataset with ``orange data edit`` (or the web page); hand edits of this file are overwritten.
"""

from __future__ import annotations

from collections.abc import Sequence

from orange_core.datasets.model import Dataset
from orange_core.i18n import t

__all__ = ["render_datasheet"]


def _size(n: int) -> str:
    value = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{n} B"  # pragma: no cover


def _text(value: str) -> str:
    """One-line Markdown text (no table / heading syntax smuggled in)."""
    return " ".join(value.split()) or "—"


def render_datasheet(datasets: Sequence[Dataset], manifest_sha256: str | None, locale: str) -> str:
    def tr(key: str, **args: object) -> str:
        return t(f"data.datasheet.{key}", locale, **args)

    lines = [
        f"<!-- {tr('generated')} -->",
        f"# {tr('title')}",
        "",
        tr("intro"),
        "",
        f"- **{tr('manifest')}:** `data/MANIFEST.sha256`"
        + (f" (SHA-256 `{manifest_sha256}`)" if manifest_sha256 else f" ({tr('no_manifest')})"),
        "",
    ]
    if not datasets:
        lines += [tr("empty"), ""]
    for ds in sorted(datasets, key=lambda d: d.id):
        kind = t(f"data.kind.{ds.kind}", locale)
        lines += [
            f"## {ds.id} — {_text(ds.name)}",
            "",
            f"- **{tr('kind')}:** {kind}",
            f"- **{tr('path')}:** `{ds.path}`",
            f"- **{tr('source')}:** {_text(ds.source)}",
            f"- **{tr('license')}:** {_text(ds.license) if ds.license_known else tr('license_unknown')}",
            f"- **{tr('version')}:** {_text(ds.version)}",
            f"- **{tr('citation')}:** {_text(ds.citation)}",
            f"- **{tr('files')}:** {ds.files} ({_size(ds.bytes)})",
            f"- **SHA-256:** `{ds.sha256}`",
            f"- **{tr('registered')}:** {ds.created_at.date().isoformat() if ds.created_at else '—'}"
            + (f" ({tr('imported')})" if ds.imported else ""),
            "",
        ]
        if ds.description.strip():
            lines += [f"### {tr('description')}", ""]
            lines += [
                ("    " + line if line.lstrip().startswith(("<!--", "#")) else line)
                for line in ds.description.strip().splitlines()
            ]
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
