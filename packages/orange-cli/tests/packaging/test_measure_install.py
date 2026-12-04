"""packaging/measure_install.py: the installed-size report of the P1-7 installation test (plan §5.16)."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[4]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "measure_install", REPO / "packaging" / "measure_install.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


measure_install = _load()


def _dist(site: Path, name: str, version: str, files: dict[str, int]) -> None:
    info = site / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n\nbody\n")
    rows = []
    for rel, size in files.items():
        path = site / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        rows.append(f"{rel},sha256=abc,{size}")
    rows += [f"{info.name}/METADATA,,", f"{info.name}/RECORD,,"]
    (info / "RECORD").write_text("\n".join(rows) + "\n")


@pytest.fixture
def install(tmp_path: Path) -> dict[str, Path]:
    """The installer's layout: everything below ORANGE_HOME/runtime (env, python, uv, wheels, components)."""
    runtime = tmp_path / "home" / ".orange" / "runtime"
    python = runtime / "python" / "cpython-3.12.16-macos-aarch64-none"
    (python / "bin").mkdir(parents=True)
    (python / "bin" / "python3.12").write_bytes(b"p" * 3000)
    # uv points venvs at a minor-version link to the patch-version folder
    (runtime / "python" / "cpython-3.12-macos-aarch64-none").symlink_to(python)
    env = runtime / "env"
    site = env / "lib" / "python3.12" / "site-packages"
    site.mkdir(parents=True)
    (env / "pyvenv.cfg").write_text(
        f"home = {runtime / 'python' / 'cpython-3.12-macos-aarch64-none' / 'bin'}\nversion_info = 3.12.16\n"
    )
    (env / "bin").mkdir()
    (env / "bin" / "python").symlink_to(python / "bin" / "python3.12")
    _dist(site, "pyarrow", "26.0.1", {"pyarrow/lib.so": 5000, "pyarrow/__init__.py": 100})
    _dist(site, "orange-core", "0.1.0", {"orange_core/__init__.py": 200})
    # two listed paths of one inode (a hard link) count once
    os.link(site / "pyarrow" / "lib.so", site / "pyarrow" / "lib_alias.so")
    with (site / "pyarrow-26.0.1.dist-info" / "RECORD").open("a") as fh:
        fh.write("pyarrow/lib_alias.so,,\n")
    (site / "orange_core" / "__pycache__").mkdir()
    (site / "orange_core" / "__pycache__" / "x.cpython-312.pyc").write_bytes(b"c" * 700)
    (runtime / "bin").mkdir(parents=True)
    (runtime / "bin" / "uv").write_bytes(b"u" * 4000)
    (runtime / "wheels" / "0.1.0").mkdir(parents=True)
    (runtime / "wheels" / "0.1.0" / "orange_core-0.1.0-py3-none-any.whl").write_bytes(b"w" * 600)
    # a file of the environment hard-linked into the wheels folder is counted once (in the environment)
    os.link(site / "orange_core" / "__init__.py", runtime / "wheels" / "0.1.0" / "shared")
    (runtime / "install.toml").write_bytes(b"r" * 50)
    (runtime / "components" / "example").mkdir(parents=True)
    (runtime / "components" / "example" / "component.json").write_bytes(b"g" * 900)
    return {"env": env, "site": site, "runtime": runtime, "python": python}


def test_sizes_per_part_and_per_distribution(install: dict[str, Path]) -> None:
    report = measure_install.measure(install["env"], runtime=install["runtime"])
    # the rest of runtime/: uv, the wheels, the record; not the environment, Python or the components
    assert report["runtime"]["bytes"] == 4000 + 600 + 50
    assert report["runtime"]["uv"] == 4000
    # the interpreter is found through pyvenv.cfg and reported apart from the core
    assert report["python"]["path"] == str(install["python"].resolve())
    assert report["python"]["bytes"] == 3000 and report["python"]["managed_by_uv"] is True
    assert report["components"]["bytes"] == 900
    env_bytes = report["env"]["bytes"]
    assert report["core_bytes"] == env_bytes + 4650
    assert report["footprint_bytes"] == report["core_bytes"] + 3000
    names = [row["name"] for row in report["all"]]
    assert names == ["pyarrow", "orange-core"]  # largest first
    pyarrow, core = report["all"]
    assert pyarrow["version"] == "26.0.1"
    assert 5100 <= pyarrow["bytes"] < 10000  # lib.so once, although two paths list it
    assert core["bytes"] >= 200
    assert report["unattributed_bytes"] == 700  # the bytecode cache no RECORD lists
    assert (
        report["attributed_bytes"] + report["unattributed_bytes"]
        == measure_install._walk_size(install["site"])[0]
    )


def test_an_environment_of_the_old_layout(tmp_path: Path) -> None:
    """Installers before 2026-12 made a uv tool environment outside runtime/ (measured with --tool-env)."""
    env = tmp_path / "tools" / "orange-cli"
    _dist(env / "lib" / "python3.12" / "site-packages", "orange-cli", "0.1.0", {"orange_cli/x.py": 300})
    runtime = tmp_path / "runtime"
    (runtime / "bin").mkdir(parents=True)
    (runtime / "bin" / "uv").write_bytes(b"u" * 4000)
    report = measure_install.measure(env, runtime=runtime)
    assert report["runtime"]["bytes"] == 4000
    assert report["core_bytes"] == report["env"]["bytes"] + 4000
    assert report["python"]["bytes"] == 0  # no pyvenv.cfg


@pytest.mark.parametrize("option", ["--env", "--tool-env"])
def test_cli_writes_json_and_markdown(
    install: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str], option: str
) -> None:
    out_json, out_md = tmp_path / "size.json", tmp_path / "size.md"
    rc = measure_install.main(
        [
            option,
            str(install["env"]),
            "--runtime",
            str(install["runtime"]),
            "--json",
            str(out_json),
            "--markdown",
            str(out_md),
            "--top",
            "1",
        ]
    )
    assert rc == 0
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert len(data["top"]) == 1 and data["top"][0]["name"] == "pyarrow"
    text = out_md.read_text(encoding="utf-8")
    assert "| **core** (environment + rest of runtime) |" in text and "| pyarrow | 26.0.1 |" in text
    assert "core:" in capsys.readouterr().out


def test_missing_environment_is_an_error(tmp_path: Path) -> None:
    assert measure_install.main(["--env", str(tmp_path / "nope")]) == 2
