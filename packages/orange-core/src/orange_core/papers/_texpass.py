"""Run one TeX pass and keep its recorder file (``docs/dev/WRITING.md`` §6).

latexmk runs every TeX pass through this script (``-pdflatex="python -I -S _texpass.py <engine> %O %S"``)
so that the recorder file of *each* pass is kept: a pass rewrites ``<job>.fls``, and a file read only in
an early pass could otherwise go unseen. The copy goes to the folder named by ``ORANGE_TEX_RECORD``,
which lies outside the build folder (TeX cannot write there with ``openout_any=p``).

Standard library only: it runs with ``python -I -S``, without Orange or any site packages.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys


def _job(args: list[str]) -> str:
    for arg in reversed(args):
        if arg.endswith(".tex"):
            return os.path.basename(arg)[: -len(".tex")]
    return "main"


def main(argv: list[str]) -> int:
    if not argv:
        print("orange-texpass: no TeX program given", file=sys.stderr)
        return 2
    try:
        code = subprocess.call(argv)
    except OSError as exc:
        print(f"orange-texpass: cannot start {argv[0]}: {exc}", file=sys.stderr)
        return 127
    dest = os.environ.get("ORANGE_TEX_RECORD")
    fls = _job(argv[1:]) + ".fls"
    if dest and os.path.isdir(dest) and os.path.isfile(fls):
        count = sum(1 for name in os.listdir(dest) if name.endswith(".fls"))
        shutil.copyfile(fls, os.path.join(dest, f"pass-{count + 1:03d}.fls"))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
