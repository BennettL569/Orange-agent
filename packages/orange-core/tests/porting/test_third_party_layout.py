"""Porting procedure (plan D1′): every ``third_party/<project>/`` carries the upstream license, an
upstream record and a change log, and every project is indexed in ``docs/porting/README.md``."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
THIRD_PARTY = REPO / "third_party"
PORTING_DOCS = REPO / "docs" / "porting"

PROJECTS = sorted(p.name for p in THIRD_PARTY.iterdir() if p.is_dir()) if THIRD_PARTY.is_dir() else []


def test_known_ports_are_present() -> None:
    assert {"EvoSkills", "AI-Scientist-v3"} <= set(PROJECTS)


@pytest.mark.parametrize("project", PROJECTS)
def test_project_has_license_upstream_and_changes(project: str) -> None:
    folder = THIRD_PARTY / project
    for name in ("LICENSE", "UPSTREAM.md", "CHANGES.md"):
        path = folder / name
        assert path.is_file() and path.read_text(encoding="utf-8").strip(), (
            f"{project}/{name} missing or empty"
        )
    upstream = (folder / "UPSTREAM.md").read_text(encoding="utf-8")
    assert re.search(r"\| Repository \| https://\S+ \|", upstream), "repository URL"
    commit = re.search(r"\| Commit \| `([0-9a-f]{40})` \|", upstream)
    assert commit, "pinned 40-hex upstream commit"
    assert re.search(r"\| Retrieved \| \d{4}-\d{2}-\d{2}", upstream), "retrieval date"
    assert re.search(r"\| License \| \S", upstream) and re.search(r"\| NOTICE \| \S", upstream)
    changes = (folder / "CHANGES.md").read_text(encoding="utf-8")
    assert commit.group(1) in changes
    license_text = (folder / "LICENSE").read_text(encoding="utf-8")
    if "Apache License" in license_text:
        assert "Version 2.0" in license_text
        # Apache-2.0 §4(d): a NOTICE file of the upstream must travel with the port
        if "NOTICE | none" not in upstream:
            assert (folder / "NOTICE").is_file(), f"{project}: upstream NOTICE must be kept"


@pytest.mark.parametrize("project", PROJECTS)
def test_project_is_indexed_with_a_porting_note(project: str) -> None:
    index = (PORTING_DOCS / "README.md").read_text(encoding="utf-8")
    assert f"`third_party/{project}/`" in index
    notes = [p for p in PORTING_DOCS.glob("*.md") if p.name != "README.md"]
    assert any(f"third_party/{project}/" in p.read_text(encoding="utf-8") for p in notes), project


def test_index_lists_reference_rebuilds_and_rules() -> None:
    index = (PORTING_DOCS / "README.md").read_text(encoding="utf-8")
    for source in ("OpenCode", "DeepScientist", "DeerFlow", "AgentScope", "Hermes"):
        rows = [line for line in index.splitlines() if line.startswith("|") and source in line]
        assert any("reference rebuild — no code copied" in row for row in rows), source
    for heading in ("## License rules", "## Porting procedure", "## Index"):
        assert heading in index


# --- provenance of everything that ships: skills under content/skills, schemas under schemas/ ------

SCHEMAS_THIRD_PARTY = REPO / "schemas" / "third_party"
_SOURCE = re.compile(r"^(?P<project>[A-Za-z0-9._-]+)@(?P<sha>[0-9a-f]{40})$")
_COPIED_MARKERS = re.compile(r"\b(Ported from|Adapted from|Copied from)\b|移植自")


def _upstream_commit(project: str) -> str:
    upstream = (THIRD_PARTY / project / "UPSTREAM.md").read_text(encoding="utf-8")
    match = re.search(r"\| Commit \| `([0-9a-f]{40})` \|", upstream)
    assert match, f"third_party/{project}/UPSTREAM.md: pinned commit"
    return match.group(1)


def _builtin_skill_dirs() -> list[Path]:
    from orange_core.resources import skills_root

    root = skills_root()
    return sorted(p for p in root.iterdir() if (p / "SKILL.md").is_file())


@pytest.mark.parametrize("skill_dir", _builtin_skill_dirs(), ids=lambda p: p.name)
def test_builtin_skill_provenance(skill_dir: Path) -> None:
    """A builtin skill that carries third-party text declares ``metadata.orange.source:
    "<Project>@<commit>"``, the project has a ``third_party/<Project>/`` record pinned at that commit,
    and the skill folder ships the license. A skill without ``source`` carries no copied text."""
    from orange_core.skills import parse_skill_md

    parsed = parse_skill_md(skill_dir)
    orange = parsed.metadata.get("orange") or {}
    source = orange.get("source") if isinstance(orange, dict) else None
    files = [p for p in skill_dir.rglob("*") if p.is_file()]
    licenses = [p for p in files if p.name.upper().startswith("LICENSE") or "-LICENSE" in p.name.upper()]
    if source is None:
        assert not licenses, f"{skill_dir.name}: license file without metadata.orange.source"
        for md in (p for p in files if p.suffix == ".md"):
            assert not _COPIED_MARKERS.search(md.read_text(encoding="utf-8")), (
                f"{md}: says it was ported/adapted but the skill declares no metadata.orange.source"
            )
        return
    match = _SOURCE.match(str(source))
    assert match, f"{skill_dir.name}: source must be '<Project>@<40-hex commit>', got {source!r}"
    project, sha = match["project"], match["sha"]
    assert (THIRD_PARTY / project).is_dir(), f"{skill_dir.name}: no third_party/{project}/ record"
    assert _upstream_commit(project) == sha, f"{skill_dir.name}: source commit differs from UPSTREAM.md"
    top_license = [p for p in skill_dir.iterdir() if p.is_file() and p.name.upper().startswith("LICENSE")]
    assert top_license, f"{skill_dir.name}: the skill folder must ship the upstream LICENSE"
    assert any(p.read_bytes() == (THIRD_PARTY / project / "LICENSE").read_bytes() for p in top_license)
    assert f"third_party/{project}/CHANGES.md" in parsed.body


def test_third_party_license_copies_inside_skills_are_recorded() -> None:
    """A ``<Project>-LICENSE.txt`` inside a skill (material copied from a second project) is the
    license of a recorded ``third_party/<Project>/``."""
    for skill_dir in _builtin_skill_dirs():
        for path in skill_dir.rglob("*-LICENSE.txt"):
            project = path.name[: -len("-LICENSE.txt")]
            assert (THIRD_PARTY / project / "LICENSE").is_file(), path
            assert path.read_bytes() == (THIRD_PARTY / project / "LICENSE").read_bytes(), path


SCHEMA_PROJECTS = (
    sorted(p.name for p in SCHEMAS_THIRD_PARTY.iterdir() if p.is_dir())
    if SCHEMAS_THIRD_PARTY.is_dir()
    else []
)


@pytest.mark.parametrize("folder", SCHEMA_PROJECTS)
def test_schema_folder_provenance(folder: str) -> None:
    """Every ``schemas/third_party/<x>/`` matches a ``third_party/<Project>/`` record (case-insensitive
    name), ships that project's LICENSE, and names the recorded commit in its README."""
    matches = [p for p in PROJECTS if p.lower() == folder.lower()]
    assert matches, f"schemas/third_party/{folder}/ has no third_party/<Project>/ record"
    project = matches[0]
    here = SCHEMAS_THIRD_PARTY / folder
    assert (here / "LICENSE").read_bytes() == (THIRD_PARTY / project / "LICENSE").read_bytes()
    readme = (here / "README.md").read_text(encoding="utf-8")
    assert _upstream_commit(project) in readme
    for schema_file in here.glob("*.schema.json"):
        text = schema_file.read_text(encoding="utf-8")
        # derived schemas name the commit; verbatim copies are listed in UPSTREAM.md by file name
        assert _upstream_commit(project) in text or schema_file.name in (
            THIRD_PARTY / project / "UPSTREAM.md"
        ).read_text(encoding="utf-8"), schema_file.name


# --- third-party data inside a wheel: the CID tables (orange_core/pdftext/data/mapping-resources-pdf/) --


def test_cid_table_records_say_which_files_kept_their_bytes() -> None:
    """The folder of the CID tables holds upstream's ``LICENSE.txt`` verbatim and Orange's own
    ``NOTICE.md``, which names the folder it is in and the loader. A move of the folder therefore edits
    ``NOTICE.md``: the records of the move (``CHANGES.md``, the porting note's Files row) say which files
    kept their bytes and that ``NOTICE.md`` did not, instead of calling the whole folder unchanged."""
    import orange_core
    from orange_core.pdftext import cidmaps

    package_root = Path(orange_core.__file__).resolve().parent.parent
    data_dir = Path(cidmaps.DATA_DIR).resolve()
    record = THIRD_PARTY / "mapping-resources-pdf"

    license_txt = (data_dir / "LICENSE.txt").read_bytes()
    assert license_txt == (record / "LICENSE").read_bytes()
    assert hashlib.sha256(license_txt).hexdigest() in (record / "UPSTREAM.md").read_text(encoding="utf-8")

    notice = (data_dir / "NOTICE.md").read_text(encoding="utf-8")
    folder = data_dir.relative_to(package_root).as_posix()
    loader = Path(cidmaps.__file__).resolve().relative_to(package_root).as_posix()
    assert notice.splitlines()[0] == f"# Third-party data in `{folder}/`"
    assert f"`{loader}`" in notice

    changes = (record / "CHANGES.md").read_text(encoding="utf-8")
    moved = [item for item in re.split(r"\n(?=- )", changes) if item.startswith("- Moved")]
    files_row = [
        line
        for line in (PORTING_DOCS / "mapping-resources-pdf.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("| Files |")
    ]
    assert len(moved) == 1 and len(files_row) == 1
    for where, text in (("CHANGES.md", " ".join(moved[0].split())), ("porting note", files_row[0])):
        assert re.search(r"tables and `LICENSE\.txt` byte for byte", text), where
        assert "`NOTICE.md` with its paths updated" in text, where
        assert "unchanged" not in text, where
