from __future__ import annotations

import json
import subprocess
import sys
from decimal import Decimal

import pytest
from orange_core import i18n
from orange_core.i18n import Translator, normalize_locale, t
from orange_core.i18n.check import check_catalogs, check_error_codes, main
from orange_core.i18n.icu import (
    ICUSyntaxError,
    MissingArgument,
    argument_names,
    format_message,
    format_number,
    parse,
    plural_category,
)
from orange_core.resources import locales_root

# --- ICU -----------------------------------------------------------------------------------------


def test_simple_arguments():
    assert format_message("Hello {name}!", {"name": "Ada"}) == "Hello Ada!"
    assert format_message("Year {y}", {"y": 2026}) == "Year 2026"  # no grouping for plain args
    assert format_message("{a}{b}", {"a": True, "b": 2.0}) == "true2"
    assert format_message("no placeholders") == "no placeholders"
    assert format_message("") == ""
    assert format_message("{ spaced }", {"spaced": "ok"}) == "ok"


def test_number_formatting():
    assert format_message("{n, number}", {"n": 1234567}) == "1,234,567"
    assert format_message("{n, number}", {"n": 1234.5}) == "1,234.5"
    assert format_message("{n, number}", {"n": 0.12345}) == "0.123"
    assert format_message("{n, number}", {"n": 3.0}) == "3"
    assert format_message("{n, number, integer}", {"n": 2.5}) == "3"  # ties away from zero (Intl)
    assert format_message("{n, number, integer}", {"n": 3.5}) == "4"
    assert format_message("{n, number, percent}", {"n": 0.256}) == "26%"
    assert format_message("¥{amount, number}", {"amount": Decimal("12.50")}) == "¥12.5"
    assert format_message("{n, number}", {"n": "42"}) == "42"
    assert format_number(-1234.5) == "-1,234.5"
    with pytest.raises(TypeError):
        format_message("{n, number}", {"n": "lots"})


def test_plural_english():
    msg = "{count, plural, =0 {no items} one {# item} other {# items}}"
    assert format_message(msg, {"count": 0}) == "no items"
    assert format_message(msg, {"count": 1}) == "1 item"
    assert format_message(msg, {"count": 2}) == "2 items"
    assert format_message(msg, {"count": 1234}) == "1,234 items"
    assert format_message(msg, {"count": 1.5}) == "1.5 items"


def test_plural_chinese_uses_other():
    msg = "{count, plural, =0 {没有条目} one {# 项(one)} other {# 项}}"
    assert format_message(msg, {"count": 1}, "zh-CN") == "1 项"
    assert format_message(msg, {"count": 0}, "zh-CN") == "没有条目"
    assert plural_category(1, "zh-CN") == "other"
    assert plural_category(1, "en") == "one"
    assert plural_category(1, "fr-FR") == "one"


def test_plural_offset_and_exact():
    msg = (
        "{n, plural, offset:1 =0 {nobody} =1 {only {who}} one {{who} and # other} other {{who} and # others}}"
    )
    assert format_message(msg, {"n": 0, "who": "A"}) == "nobody"
    assert format_message(msg, {"n": 1, "who": "A"}) == "only A"
    assert format_message(msg, {"n": 2, "who": "A"}) == "A and 1 other"
    assert format_message(msg, {"n": 5, "who": "A"}) == "A and 4 others"


def test_select_and_nesting():
    msg = (
        "{gender, select, female {{n, plural, one {She has # point} other {She has # points}}} "
        "male {{n, plural, one {He has # point} other {He has # points}}} "
        "other {{n, plural, one {They have # point} other {They have # points}}}}"
    )
    assert format_message(msg, {"gender": "female", "n": 1}) == "She has 1 point"
    assert format_message(msg, {"gender": "male", "n": 3}) == "He has 3 points"
    assert format_message(msg, {"gender": "robot", "n": 2}) == "They have 2 points"
    assert argument_names(msg) == {"gender", "n"}
    assert format_message("{ok, select, true {yes} other {no}}", {"ok": True}) == "yes"


# Expected outputs below were produced by FormatJS intl-messageformat 12.2.1 (the web client's
# formatter, reading the same catalogs) so the CLI and the browser show identical text.
@pytest.mark.parametrize(
    ("pattern", "args", "expected"),
    [
        ("{n, number, integer}", {"n": 2.5}, "3"),
        ("{n, number, integer}", {"n": -2.5}, "-3"),
        ("{n, number}", {"n": 1.0005}, "1.001"),
        ("{n, number}", {"n": 2.0005}, "2.001"),
        ("{n, number}", {"n": 0.0005}, "0.001"),
        ("{n, number, percent}", {"n": 0.125}, "13%"),
        ("{n, number, percent}", {"n": 0.256}, "26%"),
        ("a '|' b", {}, "a '|' b"),
        ("a '| b", {}, "a '| b"),
        ("{n, plural, other {{kind, select, a {# A} other {# other}}}}", {"n": 3, "kind": "a"}, "# A"),
        ("{n, plural, other {{kind, select, a {'#' A} other {X}}}}", {"n": 3, "kind": "a"}, "'#' A"),
        ("{kind, select, a {{n, plural, one {# A} other {# As}}} other {x}}", {"n": 3, "kind": "a"}, "3 As"),
        ("{n, plural, other {'#' is # }}", {"n": 2}, "# is 2 "),
    ],
)
def test_matches_formatjs(pattern, args, expected):
    assert format_message(pattern, args) == expected


def test_pound_inside_select_inside_plural_is_literal_like_icu():
    msg = "{n, plural, other {{kind, select, a {# A} other {# other}}}}"
    assert format_message(msg, {"n": 3, "kind": "a"}) == "# A"
    assert format_message(msg, {"n": 3, "kind": "b"}) == "# other"


def test_check_flags_pound_in_select_nested_in_plural(tmp_path):
    from orange_core.i18n.check import has_literal_pound_under_plural

    assert has_literal_pound_under_plural("{n, plural, other {{g, select, a {# A} other {X}}}}")
    assert not has_literal_pound_under_plural("{n, plural, one {# x} other {'#' x}}")
    assert not has_literal_pound_under_plural("{g, select, a {Issue #1} other {x}}")
    assert not has_literal_pound_under_plural("{g, select, a {{n, plural, other {# x}}} other {x}}")
    for loc in ("en", "zh-CN"):
        (tmp_path / loc).mkdir()
        (tmp_path / loc / "demo.json").write_text(
            json.dumps({"demo.msg": "{n, plural, other {{g, select, a {# A} other {# B}}}}"})
        )
    problems, _ = check_catalogs(tmp_path)
    assert {p.locale for p in problems} == {"en", "zh-CN"}
    assert all("'#'" in p.message for p in problems)


def test_pound_outside_plural_is_literal():
    assert format_message("Issue #{id}", {"id": 7}) == "Issue #7"


def test_apostrophe_escaping():
    assert format_message("It''s {x}", {"x": "fine"}) == "It's fine"
    assert format_message("don't panic") == "don't panic"
    assert format_message("'{literal}' and {x}", {"x": 1}) == "{literal} and 1"
    assert format_message("a '{' b", {}) == "a { b"
    assert format_message("quoted '{a ''b'' c}' end") == "quoted {a 'b' c} end"
    assert format_message("{n, plural, other {'#' is # }}", {"n": 2}) == "# is 2 "
    assert format_message("unterminated '{ quote") == "unterminated { quote"


@pytest.mark.parametrize(
    "bad",
    [
        "{",
        "}",
        "{name",
        "{1bad}",
        "{n, plural, one {x}}",  # no other
        "{n, select, a {x}}",  # no other
        "{n, plural, lots {x} other {y}}",  # bad category
        "{n, plural, one {x} one {y} other {z}}",  # duplicate
        "{n, date}",
        "{n, number, currency}",
        "{n, plural, other {x}",
        "{n, plural, =abc {x} other {y}}",
        "{n plural}",
        "{n, plural, other x}",
    ],
)
def test_syntax_errors(bad):
    with pytest.raises(ICUSyntaxError) as exc:
        parse(bad)
    assert exc.value.position >= 0


def test_deep_nesting_is_rejected():
    msg = "x"
    for _ in range(40):
        msg = "{a, select, other {" + msg + "}}"
    with pytest.raises(ICUSyntaxError):
        parse(msg)


def test_missing_argument_modes():
    with pytest.raises(MissingArgument):
        format_message("Hi {name}")
    assert format_message("Hi {name}", on_missing="keep") == "Hi {name}"
    assert format_message("{n, plural, other {#}}", on_missing="keep") == "{n}"


# --- translator ----------------------------------------------------------------------------------


def test_normalize_locale():
    assert normalize_locale("zh") == "zh-CN"
    assert normalize_locale("zh_CN.UTF-8") == "zh-CN"
    assert normalize_locale("zh-Hans-CN") == "zh-CN"
    assert normalize_locale("zh-Hant") == "zh-TW"
    assert normalize_locale("en_US") == "en"
    assert normalize_locale("EN-gb") == "en"
    assert normalize_locale("pt_br") == "pt-BR"
    assert normalize_locale(None) == "en"
    assert normalize_locale("") == "en"


def test_t_with_bundled_catalogs():
    assert t("common.ok") == "OK"
    assert t("common.ok", "zh-CN") == "确定"
    assert t("common.ok", locale="zh-CN") == "确定"
    assert t("common.count.items", count=3) == "3 items"
    assert t("common.count.items", "zh-CN", count=3) == "3 项"
    assert t("common.count.items", "zh-TW", count=0) == "没有条目"  # zh-TW → zh-CN fallback
    assert t("common.ok", "fr") == "OK"  # → en
    assert t("no.such.key") == "no.such.key"
    assert t("workspace.init.created", name="X") == "Created workspace “X” in {path}."  # missing kept
    assert i18n.error_message("workspace.read_only", "zh-CN").startswith("此工作空间")
    assert i18n.error_message("not_found", "en") == "The requested item was not found."
    assert {"en", "zh-CN"} <= set(i18n.available_locales())


def test_locale_context():
    assert i18n.get_locale() == "en"
    with i18n.use_locale("zh"):
        assert i18n.get_locale() == "zh-CN"
        assert t("common.yes") == "是"
    assert i18n.get_locale() == "en"
    token = i18n.set_locale("zh-CN")
    assert t("common.no") == "否"
    i18n._current_locale.reset(token)
    i18n.set_default_locale("zh_CN")
    try:
        assert t("common.no") == "否"
    finally:
        i18n.set_default_locale("en")


def _write(root, locale, name, data):
    d = root / locale
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_translator_split_namespace_files_and_fallback(tmp_path):
    _write(tmp_path, "en", "errors.json", {"errors.a": "A"})
    _write(tmp_path, "en", "errors.points.json", {"errors.point.bad": "Bad {id}"})
    _write(tmp_path, "zh-CN", "errors.json", {"errors.a": "甲"})
    tr = Translator(tmp_path)
    assert tr.t("errors.point.bad", "zh-CN", id="P0001") == "Bad P0001"  # falls back to en
    assert tr.t("errors.a", "zh-CN") == "甲"
    assert tr.has("errors.a", "en") and not tr.has("errors.zzz", "en")
    assert tr.available_locales() == ["en", "zh-CN"]


def test_translator_rejects_keys_outside_namespace(tmp_path, caplog):
    _write(tmp_path, "en", "common.json", {"points.oops": "x"})
    tr = Translator(tmp_path)
    with pytest.raises(i18n.CatalogError):
        tr.catalog("en")
    assert tr.t("points.oops") == "points.oops"  # t() never raises
    assert "broken" in caplog.text


def test_translator_bad_pattern_falls_back(tmp_path, caplog):
    _write(tmp_path, "en", "common.json", {"common.x": "fine"})
    _write(tmp_path, "zh-CN", "common.json", {"common.x": "{broken"})
    assert Translator(tmp_path).t("common.x", "zh-CN") == "fine"
    assert "cannot format" in caplog.text


# --- catalog check -------------------------------------------------------------------------------


def test_bundled_catalogs_pass_check():
    problems, stats = check_catalogs(locales_root())
    assert problems == [], "\n".join(map(str, problems))
    assert stats["en"] == stats["zh-CN"] > 50


def test_check_reports_every_problem_kind(tmp_path):
    _write(
        tmp_path,
        "en",
        "common.json",
        {
            "common.a": "{n, plural, one {#} other {#}}",
            "common.b": "B",
            "common.c": "{x}",
            "common.r": "{locale}",
        },
    )
    _write(tmp_path, "en", "only_en.json", {"only_en.x": "x"})
    _write(
        tmp_path,
        "zh-CN",
        "common.json",
        {"common.a": "{m, plural, other {#}}", "common.c": "{x", "common.extra": "E"},
    )
    _write(tmp_path, "zh-CN", "only_zh.json", {"only_zh.x": ""})
    problems, _ = check_catalogs(tmp_path)
    text = "\n".join(map(str, problems))
    assert "zh-CN/common.json  common.a: placeholders differ from en: missing ['n'], extra ['m']" in text
    assert "zh-CN/common.json  common.b: missing translation" in text
    assert "zh-CN/common.json  common.c: invalid ICU" in text
    assert "zh-CN/common.json  common.extra: key not present in en" in text
    assert "zh-CN/only_en.json: file missing" in text
    assert "zh-CN/only_zh.json: file not present in en" in text
    assert "en/common.json  common.r: reserved placeholder" in text


def test_error_codes_have_messages():
    problems = check_error_codes(locales_root())
    assert problems == [], "\n".join(map(str, problems))


def test_check_flags_untranslated_identical_messages(tmp_path):
    _write(
        tmp_path,
        "en",
        "common.json",
        {
            "common.save": "Save changes",
            "common.translated": "Save changes",
            "common.short": "OK",
            "common.placeholder_only": "{x} / {y}",
        },
    )
    _write(
        tmp_path,
        "zh-CN",
        "common.json",
        {
            "common.save": "Save changes",
            "common.translated": "保存更改",
            "common.short": "OK",
            "common.placeholder_only": "{x} / {y}",
        },
    )
    for loc in ("en", "zh-CN"):
        _write(tmp_path, loc, "literature.json", {"literature.source.openalex": "OpenAlex"})
    problems, _ = check_catalogs(tmp_path)
    assert [p.key for p in problems] == ["common.save"]
    assert "untranslated" in problems[0].message


def test_looks_untranslated_allow_list():
    from orange_core.i18n.check import looks_untranslated

    assert looks_untranslated("API key", "API key", "cli.provider.col.key")
    assert not looks_untranslated("API key", "API 密钥", "cli.provider.col.key")
    # names that read the same in Chinese: allowed by key, not by text
    assert not looks_untranslated("OpenAlex", "OpenAlex", "literature.source.openalex")
    assert not looks_untranslated("Orange", "Orange", "common.app_name")
    assert not looks_untranslated("English", "English", "common.locale.en")
    assert not looks_untranslated(
        "orange skill diff {name}{scope}", "orange skill diff {name}{scope}", "cli.migrate.skill_cmd_diff"
    )
    assert not looks_untranslated(
        "/home/me/manuscript.pdf", "/home/me/manuscript.pdf", "web.paper.external.path_placeholder"
    )
    assert looks_untranslated("OpenAlex", "OpenAlex", "common.some_label")
    # placeholders do not count as Latin words
    assert not looks_untranslated("{name} / {count}", "{name} / {count}", "common.x")
    assert not looks_untranslated(
        "{n, plural, one {# item} other {# items}}", "{n, plural, one {# item} other {# items}}", "common.x"
    )


def test_check_main_exit_codes(tmp_path, capsys):
    assert main([]) == 0
    assert "i18n check OK" in capsys.readouterr().out
    _write(tmp_path, "en", "common.json", {"common.a": "A"})
    _write(tmp_path, "zh-CN", "common.json", {})
    assert main(["--root", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "FAILED" in out and "common.a: missing translation" in out


def test_check_runs_as_module():
    proc = subprocess.run(
        [sys.executable, "-m", "orange_core.i18n.check"], capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
