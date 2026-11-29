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
import shlex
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


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write anywhere")
def test_a_record_that_cannot_be_written_is_reported(sandbox: dict[str, Path]) -> None:
    """`write_record || note …` runs without `set -e`: a failed write must still reach the note."""
    runtime = sandbox["orange_home"] / "runtime"
    # the fake uv makes runtime/ read-only while "installing", i.e. just before the record is written
    lock = f'\ncase "$1 $2" in "tool install") chmod 555 "{runtime}" ;; esac\nexit 0\n'
    sandbox["uv"].write_text(FAKE_UV.replace("\nexit 0\n", lock), encoding="utf-8")
    try:
        result = run_installer(sandbox, "--mirror", "cn")
    finally:
        if runtime.exists():
            runtime.chmod(0o755)
    assert result.returncode == 0, result.stderr
    assert "the mirror settings will not be remembered" in result.stdout
    assert not (runtime / "install.toml").exists()
    assert not list(runtime.glob(".install.toml.*"))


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
    for workflow in ("ci.yml", "install-test.yml"):
        text = (REPO / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        assert f'UV_VERSION: "{pinned.group(1)}"' in text, f"the installer's uv is the pin of {workflow}"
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


# ------------------------------------------------------------ packaging/install_test.sh helpers

INSTALL_TEST = REPO / "packaging" / "install_test.sh"
TEST_SCRIPT = INSTALL_TEST.read_text(encoding="utf-8")


def _shell_function(name: str, start: str | None = None) -> str:
    """The text of a top-level shell function of install_test.sh (from ``start`` if given)."""
    begin = re.escape(start or f"{name}() {{")
    match = re.search(rf"^{begin}.*?^\}}$", TEST_SCRIPT, re.MULTILINE | re.DOTALL)
    assert match, f"{name} not found in packaging/install_test.sh"
    return match.group(0)


def _run_helpers(tmp_path: Path, body: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    """Run ``body`` in bash with the step / timeout helpers of install_test.sh, as the script does."""
    if shutil.which("bash") is None or shutil.which("ps") is None:
        pytest.skip("needs bash and ps")
    out = tmp_path / "out"
    (out / "logs").mkdir(parents=True)
    harness = "\n".join(
        [
            "set -euo pipefail",
            f"out={shlex.quote(str(out))}",
            'steps_file="$out/steps.tsv"; : >"$steps_file"; failed_steps=""',
            "say() { printf '\\n--> %s\\n' \"$*\"; }",
            'annotate() { echo "annotate: $*" >&2; }',
            "now() { date +%s; }",
            _shell_function("descendants"),
            _shell_function("with_timeout"),
            _shell_function("step", start="step_rc=0"),
            body,
        ]
    )
    script = tmp_path / "harness.sh"
    script.write_text(harness + "\n", encoding="utf-8")
    return subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        stdin=subprocess.DEVNULL,
    )


def test_a_failing_command_inside_a_step_function_fails_the_step(tmp_path: Path) -> None:
    """Regression: `step demo 600 demo || true` made bash ignore `set -e` inside demo(), so a failing
    command in the middle of it (a failed `orange web`, `orange self update`, …) still counted as passed."""
    result = _run_helpers(
        tmp_path,
        """
broken() { false; echo "went on after a failure"; }
fine() { echo fine; }
step broken 30 broken
echo "rc=$step_rc"
step fine 30 fine
step program 30 sh -c 'exit 3'
echo "rc=$step_rc failed=$failed_steps"
cat "$steps_file"
""",
    )
    assert result.returncode == 0, result.stderr
    assert "went on after a failure" not in result.stdout
    assert "rc=1\n" in result.stdout
    assert "rc=3 failed=broken program\n" in result.stdout
    statuses = [line.split("\t")[:2] for line in result.stdout.splitlines() if "\t" in line]
    assert statuses == [["broken", "fail"], ["fine", "ok"], ["program", "fail"]]


def test_the_step_timeout_stops_the_whole_process_tree(tmp_path: Path) -> None:
    """Regression: only the direct child was killed, so a grandchild (uv under install.sh) kept the
    `| tee` pipe open and the step waited for it far past its limit."""
    marker = tmp_path / "late"
    result = _run_helpers(
        tmp_path,
        f"""
export MARKER={shlex.quote(str(marker))}
nested() {{ with_timeout 120 sh -c 'sleep 40; touch "$MARKER"'; }}
t0=$(date +%s)
step grandchild 2 sh -c 'sleep 40; touch "$MARKER"'
step nested 2 nested
echo "took=$(( $(date +%s) - t0 )) failed=$failed_steps"
""",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    took = int(re.search(r"took=(\d+)", result.stdout).group(1))  # type: ignore[union-attr]
    assert took < 20, result.stdout
    assert "failed=grandchild nested" in result.stdout
    assert not marker.exists()  # the sleeping grandchildren were stopped, not left running


def test_install_test_never_calls_step_in_a_condition() -> None:
    bad = [
        f"{n}: {line.strip()}"
        for n, line in enumerate(TEST_SCRIPT.splitlines(), 1)
        if re.match(r"\s*(if\s+|!\s*)?step\s", line)
        and (re.match(r"\s*(if|!)\s", line) or "||" in line or "&&" in line)
    ]
    assert not bad, "step must not run where bash ignores set -e (use $step_rc):\n" + "\n".join(bad)


def test_install_test_waits_for_the_jobs_it_started() -> None:
    """`direction set` starts an `analyze` job, so the scan is J0002, not J0001: use the returned ids."""
    assert "--job J0001" not in TEST_SCRIPT
    assert 'scan_job="$(orange --json direction scan | json_id)"' in TEST_SCRIPT
    assert '--job "$scan_job" --follow' in TEST_SCRIPT and '--job "$explore_job" --follow' in TEST_SCRIPT
    smoke = (REPO / "packaging" / "smoke_test.sh").read_text(encoding="utf-8")
    assert "--job J0001" not in smoke and '--job "$scan_job"' in smoke


def test_captured_uv_output_is_never_coloured() -> None:
    """With FORCE_COLOR set (CI does), uv wraps `tool dir` / `cache dir` paths and `tool list` names in ANSI
    codes. Every uv call whose output a script reads must pass `--color never` (install-test.yml failed
    on 2026-11-29: the tool environment's path came back as '\\x1b[36m…\\x1b[39m')."""
    bad = []
    for path, text in ((INSTALL_SH, SCRIPT), (REPO / "packaging" / "install_test.sh", TEST_SCRIPT)):
        for n, line in enumerate(text.splitlines(), 1):
            for capture in re.findall(r"\$\(\s*(\"\$UV\"|\"\$\{uv_cmd\[@\]\}\")([^)]*)\)", line):
                if "--color never" not in capture[1]:
                    bad.append(f"{path.name}:{n}: {line.strip()}")
    assert not bad, "uv output read by a script must use --color never:\n" + "\n".join(bad)


def test_install_with_force_color_finds_the_tool_bin_dir(tmp_path: Path) -> None:
    """The fake uv colours its answers when FORCE_COLOR is set unless --color never is given."""
    fake = tmp_path / "uv"
    fake.write_text(
        "#!/bin/sh\n"
        'case " $* " in *" --color never "*) c="" ;; *) [ -n "$FORCE_COLOR" ] && c=1 ;; esac\n'
        'if [ "$1" = "--color" ]; then shift 2; fi\n'
        'if [ "$1 $2 $3" = "tool dir --bin" ]; then\n'
        '  if [ -n "$c" ]; then printf "\\033[36m%s\\033[39m\\n" "$HOME/.local/bin"; else echo "$HOME/.local/bin"; fi\n'
        "fi\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "FORCE_COLOR": "1"}
    script = (
        'UV="$1"; '
        + next(line.strip() for line in SCRIPT.splitlines() if line.strip().startswith("bin_dir="))
        + '; printf "%s" "$bin_dir"'
    )
    out = subprocess.run(
        ["sh", "-c", script, "sh", str(fake)], capture_output=True, text=True, env=env, check=True
    )
    assert out.stdout == f"{tmp_path}/.local/bin"
