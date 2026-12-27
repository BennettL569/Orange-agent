from __future__ import annotations

import hashlib
import textwrap

import pytest
from orange_core.prompts import (
    MissingPromptVariable,
    PromptInvalid,
    PromptNotFound,
    PromptRegistry,
    UnexpectedPromptVariable,
    language_instruction,
    parse_prompt_file,
)
from orange_core.resources import prompts_root


def write_prompt(root, role, name, *, id_, version=1, variables=("text",), body="Say {{ text }}.", extra=""):
    path = root / role / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    vars_yaml = "[" + ", ".join(variables) + "]"
    path.write_text(
        f"---\nid: {id_}\nversion: {version}\nrole: {role}\ndescription: test\nvariables: {vars_yaml}\n{extra}---\n{body}\n",
        encoding="utf-8",
    )
    return path


def test_builtin_example_prompt_renders():
    reg = PromptRegistry(user_root=False)
    assert "_examples.echo" in reg.ids()
    tpl = reg.get("_examples.echo")
    assert tpl.version == 1 and tpl.role == "_examples" and tpl.layer == "builtin"
    rendered = reg.render("_examples.echo", text="hello world")
    assert rendered.text.rstrip().endswith("hello world")
    assert "{{" not in rendered.text
    body_hash = hashlib.sha256(tpl.body.encode()).hexdigest()[:8]
    assert rendered.ref == f"_examples.echo@1#{body_hash}"
    assert tpl.ref == rendered.ref
    assert (prompts_root() / "_examples" / "echo.md").is_file()


def test_render_requires_exact_variables():
    reg = PromptRegistry(user_root=False)
    with pytest.raises(MissingPromptVariable) as exc:
        reg.render("_examples.echo")
    assert exc.value.code == "prompts.missing_variable"
    with pytest.raises(UnexpectedPromptVariable) as exc2:
        reg.render("_examples.echo", text="x", extra="y")
    assert exc2.value.code == "prompts.unexpected_variable"
    with pytest.raises(PromptNotFound):
        reg.render("nope.nope")


def test_values_are_not_reinterpreted(tmp_path):
    write_prompt(tmp_path, "r", "p", id_="r.p", variables=("a", "b"), body="{{a}}|{{ b }}")
    reg = PromptRegistry(user_root=False, builtin_root=tmp_path)
    assert reg.render("r.p", a="{{ b }}", b=3).text == "{{ b }}|3\n"


def test_hash_changes_with_body_not_with_metadata(tmp_path):
    p = write_prompt(tmp_path, "r", "p", id_="r.p", body="Body {{ text }}")
    ref1 = parse_prompt_file(p).ref
    write_prompt(tmp_path, "r", "p", id_="r.p", body="Body {{ text }}", extra="rubric_version: 3\n")
    tpl = parse_prompt_file(p)
    assert tpl.ref == ref1 and tpl.rubric_version == 3
    write_prompt(tmp_path, "r", "p", id_="r.p", version=2, body="Changed body {{ text }}")
    ref3 = parse_prompt_file(p).ref
    assert ref3.startswith("r.p@2#") and ref3.split("#")[1] != ref1.split("#")[1]


def test_layering_workspace_over_user_over_builtin(tmp_path):
    builtin, user, ws = tmp_path / "builtin", tmp_path / "user", tmp_path / "ws"
    write_prompt(builtin, "r", "p", id_="r.p", body="builtin {{ text }}")
    write_prompt(builtin, "r", "q", id_="r.q", body="builtin q {{ text }}")
    write_prompt(user, "r", "p", id_="r.p", version=2, body="user {{ text }}")
    write_prompt(ws, "r", "p", id_="r.p", version=3, body="ws {{ text }}")
    reg = PromptRegistry([ws], user_root=user, builtin_root=builtin)
    assert reg.render("r.p", text="x").text == "ws x\n"
    assert reg.get("r.p").layer == "extra0"
    assert reg.render("r.q", text="x").text == "builtin q x\n"
    reg2 = PromptRegistry(user_root=user, builtin_root=builtin)
    assert reg2.render("r.p", text="x").text == "user x\n"
    first, second = tmp_path / "first", tmp_path / "second"
    write_prompt(first, "r", "p", id_="r.p", body="first {{ text }}")
    write_prompt(second, "r", "p", id_="r.p", body="second {{ text }}")
    reg3 = PromptRegistry([first, second], user_root=False, builtin_root=builtin)
    assert reg3.render("r.p", text="x").text == "first x\n"
    assert [t.id for t in reg3.templates()] == ["r.p", "r.q"]


def test_user_layer_defaults_to_orange_home(orange_home, tmp_path):
    write_prompt(
        orange_home / "prompts", "_examples", "echo", id_="_examples.echo", version=9, body="mine {{ text }}"
    )
    reg = PromptRegistry()
    assert reg.get("_examples.echo").version == 9
    assert reg.get("_examples.echo").layer == "user"
    reg_ws = PromptRegistry.for_workspace(tmp_path / "nonexistent")
    assert reg_ws.get("_examples.echo").version == 9


def test_invalid_override_is_skipped_but_builtin_raises(tmp_path):
    builtin, ws = tmp_path / "builtin", tmp_path / "ws"
    write_prompt(builtin, "r", "p", id_="r.p")
    (ws / "r").mkdir(parents=True)
    (ws / "r" / "broken.md").write_text("no front matter")
    reg = PromptRegistry([ws], user_root=False, builtin_root=builtin)
    assert reg.render("r.p", text="1").text == "Say 1.\n"
    assert len(reg.problems) == 1 and "front matter" in reg.problems[0]
    (builtin / "r" / "broken.md").write_text("---\nid: r.b\n---\nx")
    with pytest.raises(PromptInvalid):
        PromptRegistry(user_root=False, builtin_root=builtin).ids()


def test_override_must_keep_variables_and_role(tmp_path, caplog):
    builtin, user, ws = tmp_path / "builtin", tmp_path / "user", tmp_path / "ws"
    write_prompt(builtin, "r", "p", id_="r.p", variables=("text",), body="builtin {{ text }}")
    # user override adds a variable the calling code never passes → would break every render
    write_prompt(
        user, "r", "p", id_="r.p", version=2, variables=("text", "tone"), body="{{ tone }} {{ text }}"
    )
    # workspace override drops the variable
    write_prompt(ws, "r", "p", id_="r.p", version=3, variables=(), body="no variables")
    # an override with the same id under another role
    write_prompt(ws, "s", "p", id_="r.p", version=4, body="other role {{ text }}")
    reg = PromptRegistry([ws], user_root=user, builtin_root=builtin)
    assert reg.render("r.p", text="x").text == "builtin x\n"
    assert reg.get("r.p").layer == "builtin"
    assert len(reg.problems) == 3
    assert all("must keep role" in problem for problem in reg.problems)
    assert "ignoring invalid prompt override" in caplog.text
    # a compatible override still wins
    write_prompt(user, "r", "p", id_="r.p", version=2, variables=("text",), body="user {{ text }}")
    reg2 = PromptRegistry(user_root=user, builtin_root=builtin)
    assert reg2.render("r.p", text="x").text == "user x\n"
    assert reg2.problems == []


@pytest.mark.parametrize(
    ("content", "msg"),
    [
        ("no front matter", "front matter"),
        ("---\nid: [unclosed\n---\nbody", "invalid YAML"),
        ("---\n- a\n- b\n---\nbody", "mapping"),
        ("---\nid: r.p\nversion: one\nrole: r\n---\nbody", "version"),
        ("---\nid: r.p\nversion: true\nrole: r\n---\nbody", "version"),
        ("---\nid: r.p\nversion: 1\nrole: other\n---\nbody", "does not match its directory"),
        ("---\nid: r.p\nversion: 1\nrole: r\nvariables: [a]\n---\nno vars", "do not match placeholders"),
        ("---\nid: r.p\nversion: 1\nrole: r\n---\n{{ undeclared }}", "do not match placeholders"),
        ("---\nid: r.p\nversion: 1\nrole: r\nvariables: [a, a]\n---\n{{ a }}", "duplicate"),
        ("---\nid: 'bad id!'\nversion: 1\nrole: r\n---\nx", "invalid prompt id"),
    ],
)
def test_parse_errors(tmp_path, content, msg):
    path = tmp_path / "r" / "p.md"
    path.parent.mkdir()
    path.write_text(textwrap.dedent(content))
    with pytest.raises(PromptInvalid, match=msg):
        parse_prompt_file(path, role_dir="r")


def test_duplicate_ids_in_one_layer(tmp_path):
    write_prompt(tmp_path, "r", "a", id_="r.same")
    write_prompt(tmp_path, "r", "b", id_="r.same")
    with pytest.raises(PromptInvalid, match="duplicate prompt id"):
        PromptRegistry(user_root=False, builtin_root=tmp_path).ids()


def test_reload_picks_up_changes(tmp_path):
    write_prompt(tmp_path, "r", "p", id_="r.p", body="v1 {{ text }}")
    reg = PromptRegistry(user_root=False, builtin_root=tmp_path)
    assert reg.render("r.p", text="x").text == "v1 x\n"
    write_prompt(tmp_path, "r", "p", id_="r.p", version=2, body="v2 {{ text }}")
    assert reg.render("r.p", text="x").text == "v1 x\n"  # cached
    reg.reload()
    assert reg.render("r.p", text="x").text == "v2 x\n"


def test_language_instruction():
    zh = language_instruction("zh-CN")
    assert "Simplified Chinese" in zh and "JSON keys" in zh and "enum values" in zh
    assert language_instruction("zh") == zh
    en = language_instruction("en")
    assert "in English" in en and "JSON keys" in en
    assert "Japanese" in language_instruction("ja")
    assert "xx-YY" in language_instruction("xx_yy")
    assert zh.isascii() is False  # includes the native name 简体中文
    # a straight quote in CJK text often ends the JSON string early
    assert "“ ”" in zh and "“ ”" in language_instruction("ja") and "“ ”" not in en
