"""Files of a new paper: ``paper.toml``, ``outline.md`` and one file per section, in the paper's
language (``docs/dev/WRITING.md`` §1). All of them are the user's to edit afterwards."""

from __future__ import annotations

import tomli_w

from orange_core.i18n import t
from orange_core.papers.model import PaperToml

__all__ = ["outline_md", "paper_toml_text", "section_file", "section_title"]


def section_title(name: str, language: str) -> str:
    """Heading of a section in the paper's language (the file name for unknown names)."""
    key = f"papers.section.{name}"
    text = t(key, language)
    return name.replace("-", " ").capitalize() if text == key else text


def paper_toml_text(toml: PaperToml) -> str:
    data = toml.model_dump(mode="python", exclude_none=True)
    for table in ("values", "disclosure", "format"):
        if not data.get(table):
            data.pop(table, None)
    header = t("papers.scaffold.toml_header", toml.paper_language, paper=toml.id)
    lines = "".join(f"# {line}\n" if line else "#\n" for line in header.splitlines())
    return lines + "\n" + tomli_w.dumps(data)


def section_file(paper_id: str, name: str, language: str) -> str:
    title = section_title(name, language)
    comment = t(
        "papers.scaffold.section_comment",
        language,
        paper=paper_id,
        section=title,
        language=t(f"papers.language.{language}", language),
        cite="[@citekey]",
        value="\\ov{key}",
        raw="\\orangeraw{…}",
    )
    lines = [f"% {line}" for line in comment.splitlines()]
    body = [*lines]
    if name != "abstract":
        body.append(f"\\section{{{title}}}\\label{{sec:{name}}}")
    body.append("")
    body.append(f"\\todo{{{t('papers.scaffold.todo', language, section=title)}}}")
    return "\n".join(body) + "\n"


def outline_md(toml: PaperToml) -> str:
    lang = toml.paper_language
    out = [
        f"# {t('papers.outline.title', lang, title=toml.title)}",
        "",
        t("papers.outline.intro", lang, paper=toml.id, type=t(f"papers.type.{toml.type.value}", lang)),
        "",
    ]
    for name in [*toml.sections, *toml.appendix]:
        out += [
            f"## {section_title(name, lang)}",
            "",
            f"- {t('papers.outline.message', lang)}",
            f"- {t('papers.outline.evidence', lang)}",
            "",
        ]
    return "\n".join(out)
