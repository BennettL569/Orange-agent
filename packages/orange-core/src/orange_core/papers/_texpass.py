"""Run one pass of a build and keep what it read (``docs/dev/WRITING.md`` §6).

Every pass of a recorded build runs through this script — latexmk's (``-xelatex="python -I -S
_texpass.py <engine> %O %S"``, ``$bibtex`` / ``$biber`` through ``-e``) and Orange's own passes
without latexmk — so that each leaves a record in the folder named by ``ORANGE_TEX_RECORD``, which lies
outside the build folder (TeX cannot write there with ``openout_any=p``):

* a **TeX pass** writes ``pass-NNN.start`` before TeX runs and copies TeX's recorder file to
  ``pass-NNN.fls`` after it (the old ``<job>.fls`` is removed first, so a pass that wrote none is never
  given the previous one's): a pass rewrites ``<job>.fls``, and a file read only in an early pass would
  otherwise go unseen, and a pass without its record is a violation;
* a **BibTeX / biber pass** has no recorder: it writes ``bib-NNN.fls`` in the recorder format — the
  ``.aux`` files BibTeX reads (``\\@input``), the ``\\bibdata`` / ``\\bibstyle`` files and biber's
  ``.bcf`` data sources as kpathsea finds them — which Orange checks like a TeX pass. A name that could
  only lead outside (absolute, ``..``, kpathsea expansion), a remote or globbed data source, a ``.bcf``
  that cannot be read safely, or a ``biber.conf`` in the build folder is refused *before* the program
  runs (``bib-NNN.refused``; exit 3): nothing is read and nothing is fetched.

Standard library only: it runs with ``python -I -S``, without Orange or any site packages.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator

RECORD_ENV = "ORANGE_TEX_RECORD"
BIB_PROGRAMS = ("bibtex", "biber")
REFUSED_EXIT = 3
#: A name kpathsea or biber resolves only in the build folder or the TeX trees: relative, no ``..``,
#: nothing kpathsea expands (``$``, ``~``, ``!``, ``{}``, ``;``), no URL.
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./+-]*")
_AUX_COMMAND = re.compile(r"[ \t]*\\(citation|bibdata|bibstyle|@input)[ \t]*\{([^}\r\n]*)", re.IGNORECASE)
_MAX_AUX_BYTES = 64 * 1024 * 1024
_MAX_AUX_DEPTH = 20
_BCF_NAMESPACE = 'xmlns:bcf="https://sourceforge.net/projects/biblatex"'
_BCF_SOURCE = re.compile(r"<bcf:datasource\b([^<>]*)>([^<>]*)</bcf:datasource\s*>")
_BCF_ELEMENT = re.compile(r"<\s*/?\s*(?:[A-Za-z_][\w.-]*:)?datasource\b", re.IGNORECASE)
_BCF_UNSAFE = re.compile(r"<!(?!--)|<\?|xinclude|&", re.IGNORECASE)
_BCF_KEY = re.compile(r"<bcf:key>([^<]*)</bcf:key>")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _job(args: list[str]) -> str:
    for arg in reversed(args):
        if arg.endswith(".tex"):
            return os.path.basename(arg)[: -len(".tex")]
    return "main"


def _numbered(dest: str, suffix: str, prefix: str) -> int:
    return 1 + sum(1 for name in os.listdir(dest) if name.startswith(prefix) and name.endswith(suffix))


def _call(argv: list[str]) -> int:
    try:
        return subprocess.call(argv)
    except OSError as exc:
        print(f"orange-texpass: cannot start {argv[0]}: {exc}", file=sys.stderr)
        return 127


def _tex_pass(argv: list[str], dest: str | None) -> int:
    fls = _job(argv[1:]) + ".fls"
    number = None
    if dest:
        number = _numbered(dest, ".start", "pass-")
        with open(os.path.join(dest, f"pass-{number:03d}.start"), "w", encoding="utf-8"):
            pass
        try:
            os.remove(fls)
        except FileNotFoundError:
            pass
        except OSError:
            number = None  # the old record stays: this pass gets none (a violation), never the old one
    code = _call(argv)
    if dest and number is not None and os.path.isfile(fls) and not os.path.islink(fls):
        shutil.copyfile(fls, os.path.join(dest, f"pass-{number:03d}.fls"))
    return code


# ---------------------------------------------------------------------------------------------------
# BibTeX and biber: what they will read
# ---------------------------------------------------------------------------------------------------


def safe_name(name: str) -> bool:
    """Whether ``name`` can only be found in the build folder or the TeX trees."""
    return bool(_NAME.fullmatch(name)) and ".." not in name.split("/") and "//" not in name


def aux_names(read: Callable[[str], bytes | None], main_aux: str) -> Iterator[tuple[str, str]]:
    """``(command, argument)`` of every ``\\bibdata`` / ``\\bibstyle`` / ``\\@input`` line of
    ``main_aux`` and of the ``.aux`` files it inputs (``read(name) -> bytes | None``; each file once,
    at most :data:`_MAX_AUX_DEPTH` deep). BibTeX honours a command only at the start of a line;
    leading spaces and any case are taken too, ``\\r`` ends a line as ``\\n`` does: more is checked,
    never less."""
    todo = [(main_aux, 0)]
    seen: set[str] = set()
    while todo:
        name, depth = todo.pop()
        key = os.path.normpath(name)
        if key in seen or depth > _MAX_AUX_DEPTH:
            continue
        seen.add(key)
        data = read(name)
        if data is None:
            continue
        for line in re.split(r"[\r\n]", data.decode("latin-1")):
            m = _AUX_COMMAND.match(line)
            if not m:
                continue
            command, arg = m.group(1).lower(), m.group(2)
            if command == "citation":
                continue
            if command == "@input":
                yield "@input", arg.strip()
                if safe_name(arg.strip()):
                    todo.append((arg.strip(), depth + 1))
            else:
                for part in arg.split(","):
                    yield command, part.strip()


Refusal = tuple[str, str]
"""``("path", name)``: a file name that could lead outside; ``("other", what)``: anything else."""


def bcf_sources(text: str) -> tuple[list[str], list[Refusal]]:
    """``(data source names, refusals)`` of a biber control file. Refused: a file that is no plain
    biblatex ``.bcf`` (a DOCTYPE, entities, XInclude, another namespace, a data source element this
    parser does not read), a remote, globbed or unsafe data source, and biber options that name files
    or folders."""
    refusals: list[Refusal] = []
    body = text.split("?>", 1)[1] if text.lstrip().startswith("<?xml") and "?>" in text else text
    if _BCF_UNSAFE.search(body) or text.count("xmlns") != 1 or _BCF_NAMESPACE not in text:
        refusals.append(("other", "biber: main.bcf"))
    sources = list(_BCF_SOURCE.finditer(text))
    if len(_BCF_ELEMENT.findall(text)) != 2 * len(sources):
        refusals.append(("other", "biber: main.bcf"))
    names: list[str] = []
    for m in sources:
        attrs, name = m.group(1), m.group(2).strip()
        remote = re.match(r"([A-Za-z][A-Za-z0-9+.-]*:)(//[^/\s]*)?", name)
        if remote:
            refusals.append(("other", f"biber: {remote.group(0)[:80]}"))
        elif not re.search(r'\btype="file"', attrs) or re.search(r'\bglob="(?!false")', attrs):
            refusals.append(("other", f"biber: {name[:80]}"))
        elif not safe_name(name):
            refusals.append(("path", name))
        else:
            names.append(name)
    for key in _BCF_KEY.findall(text):
        if re.search(r"dir|file|conf|tool|xslt|path", key, re.IGNORECASE):
            refusals.append(("other", f"biber: {key[:40]}"))
    return names, list(dict.fromkeys(refusals))


def _kpsewhich(program: str, fmt: str, names: list[str]) -> list[str]:
    if not names:
        return []
    folder = os.path.dirname(program)  # the program's own kpsewhich; never a name in the build folder
    kpse = os.path.join(folder, "kpsewhich") if os.path.isabs(folder) else ""
    if not os.path.isfile(kpse):
        kpse = shutil.which("kpsewhich") or ""
    if not kpse:
        return []
    try:
        res = subprocess.run(
            [kpse, f"-progname={os.path.basename(program)}", "-must-exist", f"-format={fmt}", *names],
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [line for line in res.stdout.decode("utf-8", "surrogateescape").splitlines() if line.strip()]


def _read_small(name: str) -> bytes | None:
    try:
        if os.path.islink(name) or not os.path.isfile(name) or os.path.getsize(name) > _MAX_AUX_BYTES:
            return None
        with open(name, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def bib_inputs(program: str, args: list[str]) -> tuple[list[str], list[Refusal]]:
    """``(files the pass will read, refusals)`` of a BibTeX / biber pass in the current folder."""
    base = os.path.basename(program).lower().removesuffix(".exe")
    names = [a for a in args if not a.startswith("-")]
    stem = names[-1] if names else "main"
    reads: list[str] = []
    refusals: list[Refusal] = []
    if base == "biber":
        bcf = stem if stem.endswith(".bcf") else stem + ".bcf"
        reads.append(bcf)
        for conf in ("biber.conf", ".biber.conf"):
            if os.path.lexists(conf):
                refusals.append(("other", f"biber: {conf}"))
        data = _read_small(bcf)
        if data is None:
            return reads, refusals
        sources, refused = bcf_sources(data.decode("utf-8", "replace"))
        refusals += refused
        reads += [s for s in sources if os.path.exists(s)]
        reads += _kpsewhich(program, "bib", [s for s in sources if not os.path.exists(s)])
        return reads, refusals
    aux = stem if stem.endswith(".aux") else stem + ".aux"
    reads.append(aux)
    data_names: list[str] = []
    style_names: list[str] = []
    for command, arg in aux_names(_read_small, aux):
        if not safe_name(arg):
            refusals.append(("path", arg))
        elif command == "@input":
            reads.append(arg)
        elif command == "bibdata":
            data_names += [arg, arg + ".bib"]
        else:
            style_names += [arg, arg + ".bst"]
    reads += _kpsewhich(program, "bib", data_names) + _kpsewhich(program, "bst", style_names)
    return reads, refusals


def _bib_pass(argv: list[str], dest: str | None) -> int:
    if dest:
        number = _numbered(dest, ".fls", "bib-")
        reads, refusals = bib_inputs(argv[0], argv[1:])
        lines = [f"PWD {os.getcwd()}", *(f"INPUT {r}" for r in dict.fromkeys(reads))]
        with open(
            os.path.join(dest, f"bib-{number:03d}.fls"), "w", encoding="utf-8", errors="surrogateescape"
        ) as fh:
            fh.write("\n".join(lines) + "\n")
        if refusals:
            with open(
                os.path.join(dest, f"bib-{number:03d}.refused"),
                "w",
                encoding="utf-8",
                errors="surrogateescape",
            ) as fh:
                fh.writelines(f"{kind}\t{_CONTROL.sub(' ', text)}\n" for kind, text in refusals)
            program = os.path.basename(argv[0])
            print(
                f"orange-texpass: {program} was not run (Orange refused a file it would read)",
                file=sys.stderr,
            )
            return REFUSED_EXIT
    return _call(argv)


def main(argv: list[str]) -> int:
    if not argv:
        print("orange-texpass: no TeX program given", file=sys.stderr)
        return 2
    dest = os.environ.get(RECORD_ENV)
    if dest and not os.path.isdir(dest):
        dest = None
    if os.path.basename(argv[0]).lower().removesuffix(".exe") in BIB_PROGRAMS:
        return _bib_pass(argv, dest)
    return _tex_pass(argv, dest)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
