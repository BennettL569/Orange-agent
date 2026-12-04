"""GROBID: TEI parsing, the container's ``docker run`` (loopback only, hardened), HTTP with
consolidation off (respx, 127.0.0.1), the start-failure back-off and when the KB uses it."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx
from orange_core.components import ComponentManager, GrobidFailed
from orange_core.components.grobid import (
    GrobidService,
    docker_run_argv,
    parse_tei_header,
    parse_tei_references,
    pdf_metadata_source,
)
from orange_core.components.testing import FAKE_DOCKER, FakeRunner, write_install_record
from orange_core.config import AppConfig, ComponentsSection

HEADER_TEI = """<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader>
    <fileDesc>
      <titleStmt><title level="a" type="main">基于深度学习的壳体屈曲预测 / Shell buckling with deep learning</title></titleStmt>
      <sourceDesc>
        <biblStruct>
          <analytic>
            <author><persName><forename type="first">明</forename><surname>李</surname></persName></author>
            <author><persName><forename type="first">Ada</forename><forename type="middle">M</forename>
              <surname>Lovelace</surname></persName></author>
          </analytic>
          <monogr><imprint><date type="published" when="2025-03-01">2025</date></imprint></monogr>
          <idno type="DOI">10.1234/shell.2025.1</idno>
        </biblStruct>
      </sourceDesc>
    </fileDesc>
    <profileDesc><abstract><p>We predict   buckling loads.</p></abstract></profileDesc>
  </teiHeader>
</TEI>
"""

REFERENCES_TEI = """<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><back><div><listBibl>
  <biblStruct>
    <analytic><title level="a">Attention is all you need</title>
      <author><persName><forename>Ashish</forename><surname>Vaswani</surname></persName></author></analytic>
    <monogr><title level="m">NeurIPS</title><imprint><date when="2017"/></imprint></monogr>
    <idno type="arXiv">1706.03762</idno>
    <note type="raw_reference">Vaswani A. et al. Attention is all you need. NeurIPS 2017.</note>
  </biblStruct>
  <biblStruct>
    <monogr><title level="m">有限元方法</title><author><persName><surname>王</surname></persName></author>
      <imprint><date>1999</date></imprint></monogr>
  </biblStruct>
</listBibl></div></back></text></TEI>
"""


def test_parse_header_with_cjk() -> None:
    header = parse_tei_header(HEADER_TEI.encode("utf-8"))
    assert header.title == "基于深度学习的壳体屈曲预测 / Shell buckling with deep learning"
    assert [a.name for a in header.authors] == ["明 李", "Ada M Lovelace"]
    assert header.authors[0].family == "李"
    assert header.year == 2025 and header.doi == "10.1234/shell.2025.1"
    assert header.abstract == "We predict buckling loads."


def test_parse_references() -> None:
    refs = parse_tei_references(REFERENCES_TEI)
    assert len(refs) == 2
    assert refs[0].title == "Attention is all you need" and refs[0].venue == "NeurIPS"
    assert refs[0].year == 2017 and refs[0].arxiv == "1706.03762"
    assert refs[0].raw.startswith("Vaswani A.")
    assert refs[1].title == "有限元方法" and refs[1].authors[0].family == "王" and refs[1].year == 1999


def test_doctype_and_malformed_xml_are_refused() -> None:
    evil = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><TEI xmlns="http://www.tei-c.org/ns/1.0"/>'
    with pytest.raises(GrobidFailed) as exc:
        parse_tei_header(evil)
    assert exc.value.details["reason"] == "doctype"
    with pytest.raises(GrobidFailed):
        parse_tei_header(b"<TEI")


def test_docker_run_binds_loopback_and_drops_privileges() -> None:
    argv = docker_run_argv(
        "/usr/bin/docker", "grobid/grobid:0.9.1-crf@sha256:00", name="n", home_label="h", port=8070
    )
    assert argv[:3] == ["/usr/bin/docker", "run", "-d"]
    assert argv[argv.index("-p") + 1] == "127.0.0.1::8070"
    assert argv[argv.index("--pull") + 1] == "never"
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert argv[argv.index("--security-opt") + 1] == "no-new-privileges"
    assert "--rm" in argv and "orange.component=grobid" in argv
    assert argv[-1] == "grobid/grobid:0.9.1-crf@sha256:00"


@pytest.fixture
def grobid(manager: ComponentManager, runner: FakeRunner) -> GrobidService:
    write_install_record(manager, "grobid")
    runner.responses["docker-port"] = (0, "127.0.0.1:49153\n", "")
    runner.responses["docker-run"] = (0, "c0ffee\n", "")
    return GrobidService(manager)


def test_header_request_with_consolidation_off(
    grobid: GrobidService, runner: FakeRunner, tmp_path: Path
) -> None:
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        alive = router.get("http://127.0.0.1:49153/api/isalive").mock(
            return_value=httpx.Response(200, text="true")
        )
        header = router.post("http://127.0.0.1:49153/api/processHeaderDocument").mock(
            return_value=httpx.Response(200, content=HEADER_TEI.encode("utf-8"))
        )
        refs = router.post("http://127.0.0.1:49153/api/processReferences").mock(
            return_value=httpx.Response(200, content=REFERENCES_TEI.encode("utf-8"))
        )
        result = grobid.header(pdf)
        assert result is not None and result.doi == "10.1234/shell.2025.1"
        assert alive.called
        body = header.calls.last.request.content
        assert b'name="consolidateHeader"' in body and b"\r\n\r\n0\r\n" in body
        assert len(grobid.references(pdf)) == 2
        refs_body = refs.calls.last.request.content
        assert b'name="consolidateCitations"' in refs_body and b'name="includeRawCitations"' in refs_body
    run = runner.find("docker-run").argv
    assert run[0] == FAKE_DOCKER and "127.0.0.1::8070" in run and "--cap-drop" in run
    assert grobid.running
    grobid.stop()
    assert not grobid.running
    assert runner.calls[-1].argv[:3] == [FAKE_DOCKER, "rm", "-f"]


def test_errors_never_fail_header_and_failed_starts_back_off(
    grobid: GrobidService, runner: FakeRunner, tmp_path: Path
) -> None:
    runner.exit_codes["docker-run"] = 125
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    with respx.mock(assert_all_mocked=True, assert_all_called=False):
        assert grobid.header(pdf) is None
        assert grobid.header(pdf) is None
        assert runner.kinds().count("docker-run") == 1  # the second request did not try to start again
        with pytest.raises(GrobidFailed):
            grobid.references(pdf)


def test_pdf_metadata_source_follows_settings(manager: ComponentManager, runner: FakeRunner) -> None:
    assert pdf_metadata_source(AppConfig(), manager) is None  # not installed
    write_install_record(manager, "grobid")
    assert isinstance(pdf_metadata_source(AppConfig(), manager), GrobidService)
    off = AppConfig(components=ComponentsSection(pdf_metadata="off"))
    assert pdf_metadata_source(off, manager) is None
    runner.exit_codes["docker-version"] = 1
    manager.docker_probe.check(fresh=True)
    assert pdf_metadata_source(AppConfig(), manager) is None  # Docker not running
