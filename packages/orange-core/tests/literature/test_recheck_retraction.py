"""``LiteratureService.recheck_retraction``: the retraction status and issues of a stored reference's DOI,
the same ones :meth:`verify_reference` records (plan §5.11; ``docs/dev/REFERENCES.md`` §3)."""

from __future__ import annotations

import pytest
from orange_core.literature import Work, WorkIds
from orange_core.literature.errors import InvalidIdentifier, SourceUnavailable
from orange_core.literature.model import Author
from orange_core.literature.service import IssueCode
from orange_core.literature.testing import FakeLiteratureService

RETRACTION_CODES = {IssueCode.RETRACTED, IssueCode.RETRACTION_UNCHECKED, IssueCode.EXPRESSION_OF_CONCERN}


def _work(doi: str, title: str, retracted: bool | None) -> Work:
    return Work(
        ids=WorkIds(doi=doi),
        title=title,
        authors=[Author(family="Curie", given="Marie")],
        year=2020,
        retracted=retracted,
    )


GOOD = _work("10.1000/good", "Radioactivity of thorium compounds", False)
GONE = _work("10.1000/gone", "Fabricated measurements of polonium", True)


@pytest.mark.parametrize("work", [GOOD, GONE], ids=["not_retracted", "retracted"])
async def test_same_answer_as_verification(work: Work) -> None:
    lit = FakeLiteratureService([GOOD, GONE])
    verified = await lit.verify_reference(doi=work.ids.doi)
    status, issues = await lit.recheck_retraction(str(work.ids.doi).upper())
    assert status.retracted is work.retracted
    expected = [(i.code, i.blocking) for i in verified.issues if i.code in RETRACTION_CODES]
    assert [(i.code, i.blocking) for i in issues] == expected
    assert (IssueCode.RETRACTED in [i.code for i in issues]) is bool(work.retracted)


async def test_unknown_failed_and_unchecked_dois() -> None:
    lit = FakeLiteratureService([GOOD])
    status, issues = await lit.recheck_retraction("10.5555/no-retraction-data")
    assert status.retracted is None and status.error is None
    assert [(i.code, i.blocking, i.details["reason"]) for i in issues] == [
        (IssueCode.RETRACTION_UNCHECKED, False, "unknown")
    ]

    down = SourceUnavailable("down")
    failing = FakeLiteratureService([GOOD], failures={"crossref": down, "openalex": down})
    status, issues = await failing.recheck_retraction("10.1000/good")
    assert status.retracted is None and status.error == down.code
    assert [(i.code, i.blocking, i.details["reason"]) for i in issues] == [
        (IssueCode.RETRACTION_UNCHECKED, True, "error")
    ]

    # arXiv DOIs have nothing to check (withdrawals are not retractions of a publication)
    status, issues = await lit.recheck_retraction("10.48550/arXiv.1706.03762")
    assert status.retracted is None and issues == []

    with pytest.raises(InvalidIdentifier):
        await lit.recheck_retraction("not a doi")
