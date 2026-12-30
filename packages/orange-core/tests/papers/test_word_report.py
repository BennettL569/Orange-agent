"""What the report of a Word export says: every loss has an entry, and a clean paper has none."""

from __future__ import annotations

from pathlib import Path

import pytest
from orange_core.papers.build import BuildIssue
from orange_core.papers.word import export
from orange_core.papers.worddoc import missing_passages
from orange_core.papers.wordtex import WordSource

from .test_word_pandoc import converted, sample, warned


def missing(tex: str, *paragraphs: str, skipped: tuple[tuple[int, str], ...] = ()) -> list[str]:
    source = WordSource(tex=tex, line_map=[], figures=[], issues=[], counts={})
    return [passage for _, passage in missing_passages(source, paragraphs, skipped)]


def test_a_missing_passage_does_not_change_what_is_searched_next() -> None:
    assert missing("lost words here\n\n98\\textsuperscript{1} and $k$NN stand", "981 and kNN stand") == ["lost words here"]
    assert missing("a table\n\nthe tab", "nothing") == ["table", "the tab"]
    assert missing("same loss\n\nkept\n\nsame loss", "kept") == ["same loss", "same loss"]


def test_what_the_log_names_has_no_second_entry() -> None:
    assert missing("Aa \\unk{some lost words} bb", "Aa bb", skipped=((1, "\\unk{some lost words}"),)) == []
    assert missing("Aa \\unk{some lost words} bb", "Aa bb", skipped=((1, "\\unk{some lo"),)) == ["words"]
    assert missing("\\unk{lost}\n\nlost", "", skipped=((1, "\\unk{lost}"),)) == ["lost"]


@pytest.mark.parametrize("words", ["Привет мир", "Αλφα βητα", "한국어 문장", "日本語"])
def test_words_of_other_scripts_are_missed_too(words: str) -> None:
    assert missing("Before " + words, "Before " + words) == []
    assert missing("Before\n\n" + words, "Before") != []


def test_a_word_right_after_a_footnote_is_not_part_of_it() -> None:
    assert missing("Aa\\footnote{words of a note}following words", "Aafollowing words", "words of a note") == []


def test_accents_written_as_two_characters_are_the_same_letters() -> None:
    assert missing("cafe\u0301 and résumé and pre\\textbf{fix}", "café and re\u0301sume\u0301 and prefix") == []


@pytest.mark.needs_pandoc
def test_an_ordinary_paper_has_no_missing_text(tmp_path: Path) -> None:
    body = (
        "\\thispagestyle{empty}\\linespread{1.5}\\crefname{table}{Tab.}{Tabs.}\\setlist{nosep}\\newcommand{\\jd}[1]{}\n"
        "\\section[Brief title]{A long title} Words\\jd{private remark}.\n"
    )
    warnings, text, _ = converted(tmp_path, body)
    assert not warned(warnings, "text_missing")
    assert "private" not in text + " ".join(str(w) for w in warnings)


@pytest.mark.needs_pandoc
def test_what_word_lost_stands_before_the_other_warnings(tmp_path: Path) -> None:
    prepared = sample(tmp_path, style_body="Aa \\unknownbox{lost} bb.\n")
    prepared.issues = [BuildIssue(severity="warning", stage="citations", code="number_without_source") for _ in range(30)]
    result, _ = export(prepared, timeout_s=60)
    stages = [w.stage for w in result.warnings]
    assert stages[0] == "word" and stages[-30:] == ["citations"] * 30 and "word" not in stages[-30:]
