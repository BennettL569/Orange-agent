from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from orange_core.questions.model import (
    Basis,
    BasisKind,
    InboxSummary,
    Question,
    QuestionStatus,
    normalize_display_id,
    normalize_text,
)
from pydantic import ValidationError


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Which dataset?", "which dataset"),
        ("Which   dataset ?", "which dataset"),
        ("  Which\tdataset？ ", "which dataset"),
        ("用哪个数据集？", "用哪个数据集"),
        ("用哪个数据集。", "用哪个数据集"),
        ("ＡＢＣ", "abc"),  # NFKC full-width
        ("Straße?", "strasse"),  # casefold
    ],
)
def test_normalize_text(a, b):
    assert normalize_text(a) == b


def test_normalize_text_keeps_inner_punctuation():
    assert normalize_text("A? B?") == "a? b"
    assert normalize_text("Use CIFAR-10 or CIFAR-100?") != normalize_text("Use CIFAR-10 or CIFAR-1000?")


@given(st.text(max_size=40))
def test_normalize_text_is_idempotent(text):
    once = normalize_text(text)
    assert normalize_text(once) == once


@pytest.mark.parametrize(
    ("value", "expected"),
    [("Q0003", "Q0003"), ("q0003", "Q0003"), ("Q3", "Q0003"), ("3", "Q0003"), (" Q12345 ", "Q12345")],
)
def test_normalize_display_id(value, expected):
    assert normalize_display_id(value) == expected


@pytest.mark.parametrize("value", ["", "Q", "P0003", "Q-3", "Q0", "0", "abc", "Q3x"])
def test_normalize_display_id_rejects(value):
    with pytest.raises(ValueError):
        normalize_display_id(value)


def test_normalize_display_id_other_prefix():
    assert normalize_display_id("a7", "A") == "A0007"
    with pytest.raises(ValueError):
        normalize_display_id("Q7", "A")


def test_basis_validation():
    b = Basis(kind="paper", ref="  doi:10.1/x  ", quote="  ")
    assert b.kind is BasisKind.PAPER and b.ref == "doi:10.1/x" and b.quote is None
    with pytest.raises(ValidationError):
        Basis(kind="paper", ref="   ")
    with pytest.raises(ValidationError):
        Basis(kind="paper", ref="")
    with pytest.raises(ValidationError):
        Basis(kind="rumour", ref="x")


def test_question_helpers():
    q = Question(id="Q0001", text="Which?", options=["A", "B"])
    assert q.display_id == "Q0001" and q.is_open and q.blocking
    assert q.chosen_option is None and q.to_job_answer() is None
    q.status, q.answer, q.option_index, q.answered_by = QuestionStatus.ANSWERED, "B", 1, "user"
    assert q.chosen_option == "B"
    ans = q.to_job_answer()
    assert ans is not None and (ans.question_id, ans.answer, ans.option_index, ans.answered_by) == (
        "Q0001",
        "B",
        1,
        "user",
    )
    q.option_index = 7
    assert q.chosen_option is None


def test_inbox_summary_non_blocking():
    assert InboxSummary(open=5, open_blocking=2).open_non_blocking == 3
