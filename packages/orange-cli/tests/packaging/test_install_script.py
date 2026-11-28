"""packaging/install.sh (plan §5.16): mirror options, the remembered settings, integrity pins, messages.

The installer runs for real against a fake ``uv`` (``ORANGE_UV``) that records its calls and the mirror
variables it sees, and a folder of placeholder release files. Nothing is downloaded. The download paths
themselves (uv from GitHub or from a PyPI mirror, Python from a mirror) are exercised by
``packaging/install_test.sh`` and the install-test workflow, which need the network.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from orange_core.mirrors import PRESETS, read_install_record

REPO = Path(__file__).resolve().parents[4]
INSTALL_SH = REPO / "packaging" / "install.sh"
CN = PRESETS["cn"]
VERSION = "0.1.0"

pytestmark = pytest.mark.skipif(os.name != "posix" or shutil.which("sh") is None, reason="needs a POSIX sh")

FAKE_UV = """#!/bin/sh
# fake uv: records each call and the mirror variables uv would read
{
  printf 'CALL %s\\n' "$*"
  printf 'UV_DEFAULT_INDEX=%s\\n' "${UV_DEFAULT_INDEX:-}"
  printf 'UV_INDEX_URL=%s\\n' "${UV_INDEX_URL:-}"
  printf 'UV_PYTHON_INSTALL_MIRROR=%s\\n' "${UV_PYTHON_INSTALL_MIRROR:-}"
} >>"$FAKE_UV_LOG"
case "$1" in
  --version) echo "uv 0.13.9 (fake)" ;;
  tool)
    case "$2" in
      list) if [ -f "$FAKE_UV_STATE" ]; then echo "orange-cli v0.1.0"; echo "- orange"; fi ;;
      install) : >"$FAKE_UV_STATE" ;;
      dir) echo "$FAKE_UV_BIN" ;;
    esac
    ;;
esac
exit 0
"""


@pytest.fixture
def sandbox(tmp_path: Path) -> dict[str, Path]:
    # a user name with Chinese characters and a space, as in the P1-7 installation test
    home = tmp_path / "测试用户 张三"
    home.mkdir()
    dist = tmp_path / "dist"
    dist.mkdir()
    lines = []
    for pkg in ("core", "capabilities", "runtime", "server", "cli"):
        wheel = dist / f"orange_{pkg}-{VERSION}-py3-none-any.whl"
        wheel.write_bytes(f"placeholder {pkg}".encode())
        lines.append(f"{hashlib.sha256(wheel.read_bytes()).hexdigest()}  {wheel.name}")
    constraints = dist / "constraints.txt"
    constraints.write_text("httpx==0.28.1\n", encoding="utf-8")
    lines.append(f"{hashlib.sha256(constraints.read_bytes()).hexdigest()}  constraints.txt")
    (dist / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    uv = tmp_path / "fake-bin" / "uv"
    uv.parent.mkdir()
    uv.write_text(FAKE_UV, encoding="utf-8")
    uv.chmod(0o755)
    return {
        "home": home,
        "orange_home": home / ".orange",
        "dist": dist,
        "uv": uv,
        "log": tmp_path / "uv.log",
        "state": tmp_path / "uv.installed",
        "bin": home / ".local" / "bin",
    }


def run_installer(
    box: dict[str, Path], *args: str, env: dict[str, str] | None = None, shell: str = "sh"
) -> subprocess.CompletedProcess[str]:
    base = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(box["home"]),
        "LANG": "en_US.UTF-8",
        "ORANGE_UV": str(box["uv"]),
        "FAKE_UV_LOG": str(box["log"]),
        "FAKE_UV_STATE": str(box["state"]),
        "FAKE_UV_BIN": str(box["bin"]),
        "TMPDIR": str(box["home"].parent),
    }
    base.update(env or {})
    return subprocess.run(
        [shell, str(INSTALL_SH), "--source", str(box["dist"]), *args],
        env=base,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def uv_calls(box: dict[str, Path]) -> list[dict[str, str]]:
    """The fake uv's calls, each with the mirror variables it saw."""
    calls: list[dict[str, str]] = []
    for line in box["log"].read_text(encoding="utf-8").splitlines():
        if line.startswith("CALL "):
            calls.append({"call": line[5:]})
        else:
            key, _, value = line.partition("=")
            calls[-1][key] = value
    return calls


def install_call(box: dict[str, Path]) -> dict[str, str]:
    found = [c for c in uv_calls(box) if c["call"].startswith("tool install")]
    assert len(found) == 1, uv_calls(box)
    return found[0]


# ------------------------------------------------------------------------------------- installs


def test_cn_mirror_install_is_remembered(sandbox: dict[str, Path]) -> None:
    result = run_installer(sandbox, "--mirror", "cn")
    assert result.returncode == 0, result.stderr + result.stdout
    call = install_call(sandbox)
    assert call["UV_DEFAULT_INDEX"] == CN.pypi_index
    assert call["UV_INDEX_URL"] == ""
    assert call["UV_PYTHON_INSTALL_MIRROR"] == CN.python_downloads
    wheels = sandbox["orange_home"] / "runtime" / "wheels" / VERSION
    assert f"-c {wheels}/constraints.txt" in call["call"]
    assert f"{wheels}/orange_cli-{VERSION}-py3-none-any.whl" in call["call"]
    assert f"PyPI mirror: {CN.pypi_index}" in result.stdout
    record = read_install_record(sandbox["orange_home"])
    assert record is not None
    assert (record.mirror, record.pypi_mirror, record.python_mirror, record.uv_mirror) == (
        "cn",
        CN.pypi_index,
        CN.python_downloads,
        "pypi",
    )
    assert record.orange_version == VERSION
    assert record.source_kind == "wheels"
    assert record.uv_origin == "path"
    # Orange home is private (plan §5.17), not the umask's 0755
    assert stat.S_IMODE(sandbox["orange_home"].stat().st_mode) == 0o700


def test_an_orange_home_left_readable_by_the_old_installer_is_made_private(sandbox: dict[str, Path]) -> None:
    sandbox["orange_home"].mkdir(mode=0o755)
    sandbox["orange_home"].chmod(0o755)
    result = run_installer(sandbox)
    assert result.returncode == 0, result.stderr
    assert stat.S_IMODE(sandbox["orange_home"].stat().st_mode) == 0o700
    assert "private (chmod 700)" in result.stdout
    again = run_installer(sandbox, "--force")
    assert "chmod 700" not in again.stdout  # nothing to do the second time


def test_next_run_reuses_the_remembered_mirrors(sandbox: dict[str, Path]) -> None:
    assert run_installer(sandbox, "--mirror", "cn").returncode == 0
    sandbox["log"].unlink()
    again = run_installer(sandbox, "--force")
    assert again.returncode == 0, again.stderr
    assert "Using the mirror settings of the last installation" in again.stdout
    call = install_call(sandbox)
    assert call["UV_DEFAULT_INDEX"] == CN.pypi_index
    assert "--force --reinstall" in call["call"]


def test_mirror_none_forgets_them(sandbox: dict[str, Path]) -> None:
    assert run_installer(sandbox, "--mirror", "cn").returncode == 0
    sandbox["log"].unlink()
    result = run_installer(sandbox, "--force", "--mirror", "none")
    assert result.returncode == 0, result.stderr
    assert "last installation" not in result.stdout
    assert install_call(sandbox)["UV_DEFAULT_INDEX"] == ""
    record = read_install_record(sandbox["orange_home"])
    assert record is not None and record.mirror is None and record.pypi_mirror is None


def test_uv_variables_count_as_mirror_settings(sandbox: dict[str, Path]) -> None:
    aliyun = "https://mirrors.aliyun.com/pypi/simple/"
    result = run_installer(sandbox, env={"UV_INDEX_URL": aliyun})
    assert result.returncode == 0, result.stderr
    call = install_call(sandbox)
    # moved to UV_DEFAULT_INDEX; uv refuses --index-url together with --default-index
    assert (call["UV_DEFAULT_INDEX"], call["UV_INDEX_URL"]) == (aliyun, "")
    record = read_install_record(sandbox["orange_home"])
    assert record is not None and record.pypi_mirror == aliyun and record.mirror is None


def test_mirror_credentials_are_used_but_never_shown_or_written(sandbox: dict[str, Path]) -> None:
    url = "https://alice:s3cret@mirror.example/simple"
    result = run_installer(sandbox, "--pypi-mirror", url)
    assert result.returncode == 0, result.stderr
    assert install_call(sandbox)["UV_DEFAULT_INDEX"] == url
    assert "s3cret" not in result.stdout + result.stderr
    assert "https://***@mirror.example/simple" in result.stdout
    text = (sandbox["orange_home"] / "runtime" / "install.toml").read_text(encoding="utf-8")
    assert "s3cret" not in text and "alice" not in text
    record = read_install_record(sandbox["orange_home"])
    assert record is not None and record.pypi_mirror is None


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--mirror", "us"], "--mirror must be cn or none"),
        (["--pypi-mirror", 'https://x"y'], "not a usable mirror URL"),
        (["--python-mirror", "file:///srv/python"], "not a usable mirror URL"),
        (["--uv-mirror", "https://a b"], "not a usable mirror URL"),
    ],
)
def test_bad_mirror_values_stop_before_anything_happens(
    sandbox: dict[str, Path], args: list[str], message: str
) -> None:
    result = run_installer(sandbox, *args)
    assert result.returncode == 1
    assert message in result.stderr
    assert not sandbox["log"].exists()
    assert not (sandbox["orange_home"] / "runtime").exists()


def test_checksum_mismatch_of_a_release_file_stops(sandbox: dict[str, Path]) -> None:
    (sandbox["dist"] / f"orange_core-{VERSION}-py3-none-any.whl").write_bytes(b"tampered")
    result = run_installer(sandbox)
    assert result.returncode == 1
    assert "checksum mismatch" in result.stderr
    assert not sandbox["state"].exists()


@pytest.mark.parametrize("shell", ["sh", "bash"])
def test_chinese_messages_in_a_utf8_locale(sandbox: dict[str, Path], shell: str) -> None:
    """Regression: `$ORANGE_UV_VERSION（…` made bash (macOS /bin/sh) read the full-width parenthesis as
    part of the variable name, and `set -u` stopped the installer for every Chinese-locale user."""
    if shutil.which(shell) is None:
        pytest.skip(f"no {shell}")
    utf8 = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"  # a UTF-8 locale that exists
    result = run_installer(sandbox, "--mirror", "cn", "--lang", "zh", env={"LC_ALL": utf8}, shell=shell)
    assert result.returncode == 0, result.stderr
    assert f"PyPI 镜像：{CN.pypi_index}" in result.stdout
    assert "Orange 已安装" in result.stdout


def test_dry_run_downloads_uv_from_the_pypi_mirror_with_a_pinned_hash(sandbox: dict[str, Path]) -> None:
    env = {"ORANGE_UV": ""}  # no uv anywhere: the installer would download it
    result = run_installer(sandbox, "--mirror", "cn", "--dry-run", env=env)
    assert result.returncode == 0, result.stderr
    assert f"+ download {CN.pypi_index}/uv/, find uv-0.13.9-py3-none-" in result.stdout
    assert re.search(r"check sha256 [0-9a-f]{64}\n", result.stdout)
    assert "Dry run" in result.stdout
    assert not (sandbox["orange_home"]).exists()


# ---------------------------------------------------------------------------------- static checks

SCRIPT = INSTALL_SH.read_text(encoding="utf-8")


def test_help_prints_the_whole_header() -> None:
    result = subprocess.run(["sh", str(INSTALL_SH), "--help"], capture_output=True, text=True, check=True)
    assert result.stdout.rstrip().endswith("ORANGE_INSTALL_LANG.")
    assert "--mirror cn" in result.stdout and "set -eu" not in result.stdout


def test_no_bare_variable_before_a_non_ascii_character() -> None:
    bad = [
        f"{n}: {line.strip()}"
        for n, line in enumerate(SCRIPT.splitlines(), 1)
        if not line.lstrip().startswith("#") and re.search(r"\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7f]", line)
    ]
    assert not bad, "write ${name} before non-ASCII text:\n" + "\n".join(bad)


def test_pinned_uv_checksums_cover_every_target() -> None:
    pinned = re.search(r'^ORANGE_UV_PINNED="([^"]+)"$', SCRIPT, re.MULTILINE)
    default = re.search(r'^ORANGE_UV_VERSION="\$\{ORANGE_UV_VERSION:-([^}]+)\}"$', SCRIPT, re.MULTILINE)
    assert pinned and default and pinned.group(1) == default.group(1)
    ci = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert f'UV_VERSION: "{pinned.group(1)}"' in ci, "the installer's uv is the CI pin"
    targets = [
        "aarch64-apple-darwin",
        "x86_64-apple-darwin",
        "aarch64-unknown-linux-gnu",
        "x86_64-unknown-linux-gnu",
        "aarch64-unknown-linux-musl",
        "x86_64-unknown-linux-musl",
    ]
    tarballs = SCRIPT.split("pinned_uv_tarball_sha256() {", 1)[1].split("\n}", 1)[0]
    wheels = SCRIPT.split("pinned_uv_wheel() {", 1)[1].split("\n}", 1)[0]
    for target in targets:
        assert re.search(rf"{target}\) echo [0-9a-f]{{64}} ;;", tarballs), target
        assert re.search(
            rf"{target}[ )|].*\n?.*uv-{re.escape(pinned.group(1))}-py3-none-\S+\.whl [0-9a-f]{{64}}", wheels
        ), target


def test_install_test_script_parses() -> None:
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    subprocess.run(["bash", "-n", str(REPO / "packaging" / "install_test.sh")], check=True)
