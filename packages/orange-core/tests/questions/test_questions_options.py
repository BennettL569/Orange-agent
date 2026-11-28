"""Contract (d): question options never carry numbering prefixes ("1. ..."); clients number them."""

from __future__ import annotations

import pytest
from orange_core.events import Actor
from orange_core.questions import QuestionService, strip_numbering
from orange_core.runtime_api import NeedsInput, QuestionCategory
from orange_core.workspace import Workspace


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (["1. CIFAR-10", "2. ImageNet"], ["CIFAR-10", "ImageNet"]),
        (["1) A", "2) B", "3) C"], ["A", "B", "C"]),
        (["(1) A", "(2)B"], ["A", "B"]),
        (["1: A", "2: B"], ["A", "B"]),
        (["1、数据集 A", "2、数据集 B"], ["数据集 A", "数据集 B"]),
        (["1. Only one"], ["Only one"]),
        # not a consistent 1..n numbering: options that merely start with a number stay as they are
        (["3D shape priors", "2. Bundesliga"], ["3D shape priors", "2. Bundesliga"]),
        (["2. B", "1. A"], ["2. B", "1. A"]),
        (["2.5D reconstruction", "1. A"], ["2.5D reconstruction", "1. A"]),
        (["1:1 ratio"], ["1:1 ratio"]),
        (["A", "B"], ["A", "B"]),
        ([], []),
    ],
)
def test_strip_numbering(options: list[str], expected: list[str]) -> None:
    assert strip_numbering(options) == expected


def test_asked_options_are_stored_without_numbering(workspace: Workspace) -> None:
    qs = QuestionService(workspace)
    q = qs.ask(
        "Which dataset should the baseline use?",
        "It changes the hypothesis test.",
        options=[" 1. CIFAR-10", "2. ImageNet", "", "3. CIFAR-10"],
        category="dataset",
        asked_by="verifier",
    )
    assert q.options == ["CIFAR-10", "ImageNet"]
    # answering with the option text (what a client shows) selects it
    answered = qs.answer(q.id, "ImageNet", actor=Actor.user("web"))
    assert answered.option_index == 1


def test_needs_input_options_are_stored_without_numbering(workspace: Workspace) -> None:
    qs = QuestionService(workspace)
    q = qs.from_needs_input(
        NeedsInput(
            question="Which metric matters most?",
            why="It decides the validation experiment.",
            options=["1. Accuracy", "2. F1"],
            category=QuestionCategory.METRIC,
        ),
        asked_by="verifier",
    )
    assert q.options == ["Accuracy", "F1"]
