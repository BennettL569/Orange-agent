"""The files of an official template as its publisher offers it (docs/dev/WRITING.md §5a): untrusted archives and
folders. Nothing here is unpacked, and no TeX runs."""

from __future__ import annotations

import io
import os
import stat
import zipfile
from pathlib import Path

import pytest
from orange_core.errors import OrangeError
from orange_core.papers import templatefiles
from orange_core.papers.errors import TemplateFileType, TemplateTooLarge, TemplateUnsafe
from orange_core.papers.templatefiles import for_upload, read_files, read_folder, read_path, read_zip


def packed(files: dict[str, bytes | str], **info: int) -> bytes:
    """A zip of ``files``; ``info``: attributes of every member (``external_attr``, ``flag_bits``)."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            member = zipfile.ZipInfo(name)
            member.compress_type = zipfile.ZIP_DEFLATED
            for key, value in info.items():
                setattr(member, key, value)
            zf.writestr(member, data)
    return out.getvalue()


@pytest.mark.parametrize(
    ("names", "reason"),
    [
        (["../conf.cls"], "parent"),
        (["kit/../../conf.cls"], "parent"),
        (["/tmp/conf.cls"], "absolute"),
        (["C:/conf.cls"], "drive"),
        (["..\\conf.cls"], "backslash"),
        (["a/conf.cls", "A/CONF.cls"], "case_conflict"),
        (["a/conf.cls", "a/conf.cls"], "duplicate"),
    ],
)
def test_an_archive_with_an_unsafe_name_is_refused_as_a_whole(names: list[str], reason: str) -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf, pytest.warns(UserWarning) if reason == "duplicate" else _nothing():
        for name in ["good.cls", *names]:
            zf.writestr(name, "x")
    with pytest.raises(TemplateUnsafe) as refused:
        read_zip(out.getvalue(), "conf.zip")
    assert refused.value.details["reason"] == reason
    # what a browser names is checked in the same way
    with pytest.raises(TemplateUnsafe):
        read_files([(name, b"x") for name in names], "conf")


class _nothing:
    def __enter__(self) -> None: ...
    def __exit__(self, *_: object) -> None: ...


def test_an_encrypted_archive_and_one_that_declares_too_little_are_refused() -> None:
    data = bytearray(packed({"conf.cls": "x"}))
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        at = data.index(signature)
        data[at + offset] |= 0x1
    with pytest.raises(TemplateUnsafe) as refused:
        read_zip(bytes(data), "conf.zip")
    assert refused.value.details["reason"] == "encrypted"
    # a member whose stated size is wrong
    liar = bytearray(packed({"conf.cls": "%" * 5000}))
    at = liar.index(b"PK\x01\x02")
    liar[at + 24 : at + 28] = (100).to_bytes(4, "little")
    source = read_zip(bytes(liar), "conf.zip")
    with pytest.raises(OrangeError) as wrong:
        source.read("conf.cls")
    assert wrong.value.code in ("papers.template_unsafe", "papers.template_file_type")


def test_bombs_and_too_many_members_are_refused_before_anything_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(TemplateTooLarge):
        read_zip(packed({"conf.cls": b"\0" * 30 * 1024**2}), "conf.zip")
    names = {f"f{n}.txt": "" for n in range(templatefiles.MAX_MEMBERS)}
    assert len(read_zip(packed(names), "conf.zip").unused) == 2000
    with pytest.raises(TemplateTooLarge) as many:
        read_zip(packed({**names, "one-more.txt": ""}), "conf.zip")
    assert many.value.details == {"kind": "members", "limit": 2000, "file": ""}
    with pytest.raises(TemplateTooLarge):
        read_files([(n, None) for n in [*names, "one-more.txt"]], "conf")
    monkeypatch.setattr(templatefiles, "MAX_ZIP_BYTES", 10)
    with pytest.raises(TemplateTooLarge):
        read_zip(packed({"conf.cls": "x"}), "conf.zip")


def test_a_member_that_grows_too_much_and_too_much_in_all(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(TemplateTooLarge) as grows:  # below every limit of a single file
        read_zip(packed({"logo.pdf": b"\0" * 5 * 1024**2}), "conf.zip")
    assert grows.value.details["kind"] == "size"
    source = packed({"a.pdf": os.urandom(3000), "b.pdf": os.urandom(3000)})
    assert len(read_zip(source, "conf.zip").files) == 2
    with monkeypatch.context() as patch, pytest.raises(TemplateTooLarge):
        patch.setattr(templatefiles, "MAX_TOTAL_BYTES", 5000)
        read_zip(source, "conf.zip")
    monkeypatch.setattr(templatefiles, "MAX_TEXT_BYTES", 5000)
    assert len(read_zip(source, "conf.zip").files) == 2
    with pytest.raises(TemplateTooLarge) as text:
        read_files([("a.tex", b"%" * 3000), ("b.cls", b"%" * 3000)], "conf")
    assert text.value.details["kind"] == "text"


def test_a_style_file_over_the_limit_of_the_source_check_is_named() -> None:
    with pytest.raises(TemplateTooLarge) as large:
        read_zip(packed({"kit/conf.cls": os.urandom(2 * 1024**2 + 1)}), "conf.zip")
    assert large.value.details["file"] == "kit/conf.cls"


def test_links_hidden_files_and_what_no_build_can_use_are_left_out(tmp_path: Path) -> None:
    link = (stat.S_IFLNK | 0o777) << 16
    zipped = read_zip(packed({"conf.cls": "/etc/passwd"}, external_attr=link), "conf.zip")
    assert zipped.files == {} and zipped.unused == {"conf.cls": "link"}
    folder = tmp_path / "kit"
    (folder / ".git").mkdir(parents=True)
    (folder / "__MACOSX").mkdir()
    for name in (".git/config", "__MACOSX/conf.cls", ".DS_Store", "conf.cls", "conf.dtx", "logo.eps", "own.otf", "readme.html"):
        (folder / name).write_text("x", encoding="utf-8")
    (tmp_path / "secret.sty").write_text("secret", encoding="utf-8")
    (folder / "linked.sty").symlink_to(tmp_path / "secret.sty")
    (folder / "outside").symlink_to(tmp_path, target_is_directory=True)
    source = read_folder(folder)
    assert list(source.files) == ["conf.cls"] and source.name == "kit"
    assert source.unused == {
        "conf.dtx": "installer", "linked.sty": "link", "logo.eps": "eps", "outside": "link", "own.otf": "font", "readme.html": "other",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("name", "kind"),
    [("s.docx", "word"), ("s.doc", "word_old"), ("s.caj", "caj"), ("s.tar.gz", "archive"), ("s.rar", "archive"), ("s.zip", "damaged")],
)
def test_a_file_that_is_no_template_is_named_as_what_it_is(tmp_path: Path, name: str, kind: str) -> None:
    (tmp_path / name).write_bytes(b"not a zip")
    with pytest.raises(TemplateFileType) as refused:
        read_path(tmp_path / name)
    assert refused.value.details == {"file": name, "kind": kind}
    with pytest.raises(TemplateFileType) as missing:
        read_path(tmp_path / "gone.zip")
    assert missing.value.details["kind"] == "missing"


def test_names_that_an_old_archiver_wrote_in_gb18030() -> None:
    name = "模板/样稿.tex"
    old = name.encode("gb18030")
    data = packed({"A" * len(old): "x"}).replace(b"A" * len(old), old)
    assert list(read_zip(data, "k.zip").files) == [name]


def test_the_command_line_sends_what_a_build_may_need_and_only_names_the_rest() -> None:
    source = read_zip(
        packed({"s.tex": "\\includegraphics{logo}", "logo.pdf": "p", "holiday.jpg": "j", "c.cls": "c", "c.dtx": "d"}), "k.zip"
    )
    assert dict(for_upload(source)) == {"s.tex": b"\\includegraphics{logo}", "c.cls": b"c", "logo.pdf": b"p", "c.dtx": None}
