from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from orange_core.i18n import t
from orange_core.questions.model import (
    AskPolicy,
    Assumption,
    Basis,
    BasisKind,
    InboxSummary,
    Question,
    QuestionCategory,
    QuestionStatus,
)
from orange_core.questions.render import (
    basis_label,
    blocking_label,
    category_label,
    format_time,
    render_assumption,
    render_inbox,
    render_question,
    render_reminder,
    render_summary,
    status_label,
    waiting_hours,
    why_asked,
)

T0 = datetime(2026, 11, 27, 12, tzinfo=UTC)
LOCALES = ["en", "zh-CN"]


def make_q(**kw) -> Question:
    base = dict(
        id="Q0003",
        text="Which dataset should we use?",
        why="The hypothesis depends on it.",
        options=["CIFAR-10", "ImageNet"],
        category=QuestionCategory.DATASET,
        blocking=True,
        point_id="P0007",
        asked_by="verifier",
        created_at=T0,
    )
    base.update(kw)
    return Question(**base)


@pytest.mark.parametrize("locale", LOCALES)
def test_every_label_is_translated(locale):
    for status in QuestionStatus:
        assert status_label(status, locale) != f"questions.status.{status.value}"
    for cat in QuestionCategory:
        assert category_label(cat, locale) != f"questions.category.{cat.value}"
        assert category_label(cat.value, locale) == category_label(cat, locale)
    for kind in BasisKind:
        assert basis_label(kind, locale) != f"questions.basis.{kind.value}"
    assert blocking_label(True, locale) != blocking_label(False, locale)


def test_labels_en_and_zh():
    assert status_label("open", "en") == "Open" and status_label("open", "zh-CN") == "待回答"
    assert category_label("hypothesis", "zh-CN") == "研究假设"
    assert blocking_label(True, "zh-CN") == "阻塞"


@pytest.mark.parametrize("locale", LOCALES)
def test_render_open_blocking_question(locale):
    out = render_question(make_q(), locale, answer_command='orange answer Q0003 "…"')
    assert out.startswith("Q0003 · [" + blocking_label(True, locale) + "]")
    assert "Which dataset should we use?" in out
    assert t("questions.label.why", locale) in out and "The hypothesis depends on it." in out
    assert " 1. CIFAR-10" in out and " 2. ImageNet" in out
    assert "P0007" in out and "verifier" in out and "2026-11-27 12:00 UTC" in out
    assert t("questions.hint.choose_option", locale) in out
    assert 'orange answer Q0003 "…"' in out
    assert "{" not in out  # no unformatted placeholders


def test_render_answered_question_marks_option():
    q = make_q(status=QuestionStatus.ANSWERED, answer="ImageNet", option_index=1, answered_by="user",
               answered_at=T0 + timedelta(hours=1))  # fmt: skip
    out = render_question(q, "en", answer_command="ignored")
    assert (
        " *2. ImageNet" in out
        and "Answer: ImageNet" in out
        and "Answered by: you · 2026-11-27 13:00 UTC" in out
    )
    assert "ignored" not in out


def test_render_cancelled_question():
    out = render_question(make_q(status=QuestionStatus.CANCELLED, cancel_reason="job cancelled"), "zh-CN")
    assert "取消原因：job cancelled" in out
    out = render_question(make_q(status=QuestionStatus.CANCELLED), "en")
    assert "Cancelled because: —" in out


def test_render_markdown():
    out = render_question(make_q(job_id="J0001", stage="verify"), "en", markdown=True)
    assert out.startswith("### Q0003 · [Blocking] · Dataset · P0007")
    assert "- **Why you are being asked**:" in out and "**Options**:" in out and "1. CIFAR-10" in out
    assert "Job: J0001" in out and "Stage: verify" in out


@pytest.mark.parametrize("locale", LOCALES)
def test_why_asked_variants(locale):
    blocking = why_asked(make_q(), locale)
    assert t("questions.why.waits_point", locale, point="P0007") in blocking
    assert category_label("dataset", locale) in blocking
    job = why_asked(make_q(point_id=None, job_id="J0002"), locale)
    assert t("questions.why.waits_job", locale, job="J0002") in job
    general = why_asked(make_q(point_id=None), locale)
    assert t("questions.why.waits_general", locale) in general
    non_blocking = why_asked(make_q(category=QuestionCategory.WORDING, blocking=False), locale)
    assert non_blocking == t("questions.why.non_blocking", locale, category=category_label("wording", locale))
    strict = why_asked(make_q(category=QuestionCategory.WORDING, ask_policy=AskPolicy.STRICT), locale)
    assert t("questions.why.strict", locale) in strict
    # a category that blocks anyway is explained by the rule, not by the policy
    strict_metric = why_asked(make_q(category=QuestionCategory.METRIC, ask_policy=AskPolicy.STRICT), locale)
    assert t("questions.why.strict", locale) not in strict_metric


#: Plan §5.6: what makes a decision blocking. The blocking text must name all of them.
PLAN_LIST = {
    "en": ["hypothesis", "metric", "dataset", "target venue", "budget", "ethics"],
    "zh-CN": ["假设", "指标", "数据集", "目标期刊", "预算", "伦理"],
}


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize(
    "category",
    [C for C in QuestionCategory if C not in (QuestionCategory.SCOPE, QuestionCategory.OTHER)
     and C.value not in ("wording", "ordering", "default_param")],
)  # fmt: skip
def test_why_blocking_names_the_plan_list(locale, category):
    text = why_asked(make_q(category=category, point_id=None, job_id=None), locale)
    reason = t("questions.why.blocking", locale, category=category_label(category, locale))
    assert text.startswith(reason)
    for word in PLAN_LIST[locale]:
        assert word in reason
    assert category_label(category, locale) in reason


@pytest.mark.parametrize("locale", LOCALES)
def test_why_scope_and_other_have_their_own_reason(locale):
    scope = why_asked(make_q(category=QuestionCategory.SCOPE), locale)
    assert scope.startswith(t("questions.why.scope", locale))
    other = why_asked(make_q(category=QuestionCategory.OTHER), locale)
    assert other.startswith(t("questions.why.other", locale))
    for text in (scope, other):
        assert t("questions.why.blocking", locale, category="x")[:8] not in text


def test_zh_why_text_does_not_say_conclusion():
    """In Orange, 结论 is the card conclusion (推荐做/不建议做), not the hypothesis."""
    for category in QuestionCategory:
        for blocking in (True, False):
            assert "结论" not in why_asked(make_q(category=category, blocking=blocking), "zh-CN")


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("asked_by", ["user", "writer"])
def test_why_non_blocking_is_factual(locale, asked_by):
    """The non-blocking reason makes no claim about a basis search (the user may have asked it)."""
    q = make_q(category=QuestionCategory.WORDING, blocking=False, asked_by=asked_by)
    text = why_asked(q, locale)
    assert text == t("questions.why.non_blocking", locale, category=category_label("wording", locale))
    assert "basis" not in text and "依据" not in text


def test_why_texts_en_and_zh():
    q = make_q(category=QuestionCategory.ETHICS, point_id="P0001")
    assert why_asked(q, "en") == (
        "Orange never guesses anything that could change a research point’s hypothesis, metric, dataset, "
        "target venue, budget or ethics judgement (this one: “Ethics”). Work on P0001 is paused until you answer."
    )
    assert why_asked(q, "zh-CN") == (
        "凡是可能改变研究点的假设、指标、数据集、目标期刊、预算或伦理判断的事项，Orange 都不会替你猜"
        "（本题类别：“伦理”）。在你回答之前，P0001 的工作会暂停。"
    )
    nb = make_q(category=QuestionCategory.ORDERING, blocking=False)
    assert why_asked(nb, "zh-CN") == "这只影响“排序”，以后改起来代价很小；在你考虑期间，工作不会暂停。"


def test_empty_why_uses_rule_text_only():
    out = render_question(make_q(why=""), "en")
    assert "Why you are being asked: Orange never guesses" in out


@pytest.mark.parametrize("locale", LOCALES)
def test_summary_and_inbox(locale):
    assert render_summary(InboxSummary(), locale) == t("questions.inbox.empty", locale)
    line = render_summary(InboxSummary(open=3, open_blocking=2), locale)
    assert "3" in line and "2" in line
    qs = [
        make_q(id="Q0001", category=QuestionCategory.WORDING, blocking=False, options=[]),
        make_q(id="Q0002"),
        make_q(id="Q0010"),
    ]
    out = render_inbox(qs, locale, answer_command="orange answer {id}")
    assert out.startswith(t("questions.inbox.title", locale))
    # blocking questions first, then by number
    assert out.index("Q0002 ·") < out.index("Q0010 ·") < out.index("Q0001 ·")
    assert "orange answer Q0010" in out


def test_summary_en_wording():
    assert render_summary(InboxSummary(open=1, open_blocking=0), "en") == "1 open question (none blocking)"
    assert render_summary(InboxSummary(open=4, open_blocking=1), "en") == "4 open questions (1 blocking)"
    assert (
        render_summary(InboxSummary(open=4, open_blocking=1), "zh-CN") == "4 个待回答的问题（其中 1 个阻塞）"
    )


@pytest.mark.parametrize("locale", LOCALES)
def test_detailed_summary(locale):
    s = InboxSummary(open=2, open_blocking=1, answered=5, cancelled=1, assumptions=3, reminders_due=2)
    out = render_summary(s, locale, detailed=True)
    head, counts, due = out.splitlines()
    assert head == render_summary(s, locale)
    assert counts == t("questions.inbox.counts", locale, answered=5, cancelled=1, assumptions=3)
    assert due == t("questions.inbox.reminders_due", locale, count=2)
    # no reminder line when nothing is due; the empty inbox still shows the history counts
    quiet = render_summary(InboxSummary(answered=1), locale, detailed=True).splitlines()
    assert quiet == [
        t("questions.inbox.empty", locale),
        t("questions.inbox.counts", locale, answered=1, cancelled=0, assumptions=0),
    ]


def test_detailed_summary_text():
    s = InboxSummary(open=1, open_blocking=1, answered=2, cancelled=0, assumptions=1, reminders_due=1)
    assert render_summary(s, "en", detailed=True).splitlines() == [
        "1 open question (1 blocking)",
        "Answered: 2 · Cancelled: 0 · Assumptions recorded: 1",
        "1 question is due for a reminder.",
    ]
    assert render_summary(s, "zh-CN", detailed=True).splitlines() == [
        "1 个待回答的问题（其中 1 个阻塞）",
        "已回答：2 · 已取消：0 · 已记录的非阻塞假设：1",
        "有 1 个问题到了该提醒的时间。",
    ]


def test_inbox_markdown_and_empty():
    assert render_inbox([], "en", markdown=True).startswith("## Inbox\nNo open questions.")


@pytest.mark.parametrize("locale", LOCALES)
def test_reminder(locale):
    now = T0 + timedelta(hours=25)
    qs = [make_q(), make_q(id="Q0004", blocking=False, category=QuestionCategory.ORDERING)]
    out = render_reminder(qs, now, locale)
    assert t("questions.reminder.title", locale, count=2) in out
    assert t("questions.reminder.blocking_note", locale, count=1) in out
    assert "Q0003" in out and "25" in out and "Which dataset should we use?" in out
    assert render_reminder([make_q(status=QuestionStatus.ANSWERED)], now, locale) == ""


def test_reminder_en_text():
    out = render_reminder([make_q()], T0 + timedelta(hours=1, minutes=30), "en")
    assert out.splitlines() == [
        "1 question is still waiting for your answer.",
        "1 of them blocks work.",
        "- Q0003 (Dataset) — waiting for 1 hour: Which dataset should we use?",
    ]


def test_waiting_hours_and_format_time():
    assert waiting_hours(make_q(), T0 + timedelta(hours=12, minutes=59)) == 12
    assert waiting_hours(make_q(), T0 - timedelta(hours=1)) == 0
    assert waiting_hours(make_q(created_at=None), T0) == 0
    # a naive ``now`` is UTC (orange_core.clock convention), not a TypeError
    assert waiting_hours(make_q(), datetime(2026, 11, 28, 1, 30)) == 13
    assert format_time(None) == "" and format_time(T0) == "2026-11-27 12:00 UTC"


@pytest.mark.parametrize("locale", LOCALES)
def test_render_assumption(locale):
    a = Assumption(id="A0002", text="Use lr=3e-4", category=QuestionCategory.DEFAULT_PARAM,
                   basis=Basis(kind="paper", ref="doi:10.1/x", quote="lr = 3e-4"), point_id="P0007",
                   created_at=T0, recorded_by="designer")  # fmt: skip
    out = render_assumption(a, locale)
    assert out.startswith(t("questions.assumption.title", locale, id="A0002"))
    assert "doi:10.1/x" in out and "lr = 3e-4" in out and basis_label("paper", locale) in out
    assert "designer" in out and "P0007" in out
    md = render_assumption(a, locale, markdown=True)
    assert md.startswith("### ") and "- **" in md


def test_zh_layout_uses_chinese_punctuation_and_no_sentence_spaces():
    out = render_question(make_q(why="这决定了假设怎么检验。"), "zh-CN")
    assert "为什么要问你：这决定了假设怎么检验。凡是可能改变研究点的" in out
    assert "（本题类别：“数据集”）。在你回答之前，P0007 的工作会暂停。" in out
    assert "状态：待回答 · 提问者：verifier" in out
