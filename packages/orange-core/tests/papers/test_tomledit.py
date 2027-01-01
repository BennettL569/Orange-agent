"""``papers.tomledit``: one key of ``paper.toml`` changes, every other byte stays, or nothing changes."""

from __future__ import annotations

import tomllib

import pytest
from orange_core.papers.errors import TomlNotEditable
from orange_core.papers.tomledit import set_value

TEXT = '''# my notes: venue = "old"
id = "W0001"
title = """Graphs
venue = "not this one"
"""   # two lines
"venue" = 'venue/iclr'   # decided in May
points = [
  "P0001",  # the first
  "P0002",
]

# what reviewers asked for
[review]
max_rounds = 3
'''


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize(
    ("table", "key", "value", "old", "new"),
    [
        (None, "venue", "venue/neurips", "'venue/iclr'   #", '"venue/neurips"   #'),
        (None, "title", "A = B # C", '"""Graphs\nvenue = "not this one"\n"""', '"A = B # C"'),
        (None, "points", ["P1", "P2"], '[\n  "P0001",  # the first\n  "P0002",\n]', '["P1", "P2"]'),
        ("review", "max_rounds", 1, "= 3\n", "= 1\n"),
        (None, "template", "own", "]\n\n#", ']\ntemplate = "own"\n\n#'),
        ("review", "panel", 2, "= 3\n", "= 3\npanel = 2\n"),
        ("format", "page_limit", 10, "= 3\n", "= 3\n\n[format]\npage_limit = 10\n"),
    ],
)
def test_one_key_changes_and_every_other_byte_stays(
    newline: str, table: str | None, key: str, value: str | int | list[str], old: str, new: str
) -> None:
    wanted = TEXT.replace(old, new)
    assert wanted != TEXT
    found = set_value(TEXT.replace("\n", newline), table, key, value)
    assert found == wanted.replace("\n", newline)
    data = tomllib.loads(found)
    assert (data[table] if table else data)[key] == value


def test_a_new_top_level_key_comes_before_the_tables_and_their_comments() -> None:
    new = set_value(TEXT, None, "template", "own")
    assert new.index('template = "own"') < new.index("# what reviewers asked for")
    assert set_value("[review]\nmax_rounds = 3\n", None, "venue", "v") == 'venue = "v"\n[review]\nmax_rounds = 3\n'
    assert set_value("", "format", "page_limit", 9) == "\n[format]\npage_limit = 9\n"


def test_removing_a_key_and_the_table_that_it_leaves_empty() -> None:
    text = set_value(set_value(TEXT, "format", "page_limit", 9), "format", "page_limit_counts", "all")
    text += "# the end\n"
    one = set_value(text, "format", "page_limit", None)
    assert one == text.replace("page_limit = 9\n", "")
    assert set_value(one, "format", "page_limit_counts", None) == TEXT + "\n# the end\n"
    assert set_value(TEXT, "format", "page_limit", None) == TEXT == set_value(TEXT, "review", "max_rounds", 3)
    # set and removed again: the file is as it was; an empty line that something else needs stays
    assert set_value(set_value(TEXT, "format", "page_limit", 9), "format", "page_limit", None) == TEXT
    between = "a = 1\n\n[format]\npage_limit = 9\n\n[review]\nmax_rounds = 3\n"
    assert set_value(between, "format", "page_limit", None) == "a = 1\n\n[review]\nmax_rounds = 3\n"
    noted = "a = 1\n\n[format]\n# why: see the call\npage_limit = 9\n"
    assert set_value(noted, "format", "page_limit", None) == "a = 1\n\n# why: see the call\n"
    assert set_value("[format]\npage_limit = 9\n", "format", "page_limit", None) == ""
    assert set_value(TEXT, None, "venue", None) == TEXT.replace("\"venue\" = 'venue/iclr'   # decided in May\n", "")


@pytest.mark.parametrize(
    "text",
    [
        'id = "W0001"\nformat = { page_limit = 9 }\n',  # an inline table
        'id = "W0001"\nformat.page_limit_counts = "all"\n',  # a dotted key
        '[[format]]\npage_limit = 9\n',
    ],
)
def test_a_form_it_does_not_understand_is_refused_with_the_line_to_write(text: str) -> None:
    with pytest.raises(TomlNotEditable) as info:
        set_value(text, "format", "page_limit", 10)
    assert info.value.details == {
        "file": "paper.toml", "line": "[format] page_limit = 10", "action": "set",
    }  # fmt: skip
