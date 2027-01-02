"""packaging/install.sh (plan §5.16): the hash-checked environment under ~/.orange/runtime/env, upgrades
that keep the old environment until the new one runs, the old uv-tool layout, a missing release, mirror
options and the remembered settings, integrity pins, messages.

The installer runs for real against a fake ``uv`` (``ORANGE_UV``) that records its calls (with the folder
it ran in and the variables uv would read) and a folder of placeholder release files. ``uv venv`` makes a
folder with a ``bin/python``; ``uv pip sync`` writes a ``bin/orange`` that prints the version of the
``orange_cli`` wheel it was given. Nothing is downloaded: a fake ``curl`` stands in for GitHub. The download
paths themselves (uv from GitHub or from a PyPI mirror, Python from a mirror, the packages) are exercised
by ``packaging/install_test.sh`` and the install-test workflow, which need the network.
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
import tomllib
from pathlib import Path

import pytest
from orange_core.mirrors import PRESETS, read_install_record

REPO = Path(__file__).resolve().parents[4]
INSTALL_SH = REPO / "packaging" / "install.sh"
CN = PRESETS["cn"]
VERSION = "0.1.0"
PACKAGES = ("core", "capabilities", "runtime", "server", "cli")
REQUIREMENTS = "httpx==0.28.1 \\\n    --hash=sha256:" + "a" * 64 + "\n"

pytestmark = pytest.mark.skipif(os.name != "posix" or shutil.which("sh") is None, reason="needs a POSIX sh")

FAKE_UV = r"""#!/bin/sh
# fake uv: records each call, the folder it runs in and the variables uv would read
{
  printf 'CALL %s\n' "$*"
  printf 'PWD=%s\n' "$(pwd)"
  printf 'UV_DEFAULT_INDEX=%s\n' "${UV_DEFAULT_INDEX:-}"
  printf 'UV_INDEX_URL=%s\n' "${UV_INDEX_URL:-}"
  printf 'UV_PYTHON_INSTALL_MIRROR=%s\n' "${UV_PYTHON_INSTALL_MIRROR:-}"
  printf 'UV_PYTHON_INSTALL_DIR=%s\n' "${UV_PYTHON_INSTALL_DIR:-}"
  printf 'UV_PYTHON_PREFERENCE=%s\n' "${UV_PYTHON_PREFERENCE:-}"
} >>"$FAKE_UV_LOG"
color="${FORCE_COLOR:-}"
if [ "$1" = "--color" ]; then color=""; shift 2; fi
case "$1" in
  --version) echo "uv 0.13.9 (fake)" ;;
  tool)
    case "$2" in
      list)
        if [ -f "$FAKE_UV_STATE" ]; then
          if [ -n "$color" ]; then printf '\033[1;36morange-cli\033[0m v0.0.9\n'; else echo "orange-cli v0.0.9"; fi
          echo "- orange"
        fi
        ;;
      uninstall) rm -f "$FAKE_UV_STATE" ;;
    esac
    ;;
  venv)
    for arg in "$@"; do env_dir="$arg"; done
    mkdir -p "$env_dir/bin"
    printf '#!/bin/sh\nexit 0\n' >"$env_dir/bin/python"
    chmod 755 "$env_dir/bin/python"
    ;;
  pip)
    shift 2
    while [ $# -gt 0 ]; do
      case "$1" in --python) py="$2"; shift ;; --*) ;; *) req="$1" ;; esac
      shift
    done
    [ -f "$req" ] || { echo "error: $req not found in $(pwd)" >&2; exit 2; }
    if [ -n "${FAKE_SYNC_FAIL:-}" ]; then echo "error: Hash mismatch for httpx" >&2; exit 1; fi
    env_dir="$(dirname "$(dirname "$py")")"
    ver="$(sed -n 's#^\./orange_cli-\([^-]*\)-py3-none-any\.whl --hash=sha256:[0-9a-f]\{64\}$#\1#p' "$req")"
    cp "$req" "$env_dir/synced-requirements.txt"
    {
      echo '#!/bin/sh'
      if [ -n "${FAKE_BROKEN_ORANGE:-}" ]; then echo 'exit 1'; fi
      # FAKE_LOCK: make that folder read-only once the environment is in place (the record can't be written)
      echo 'case "$0" in */runtime/env/bin/orange) if [ -n "${FAKE_LOCK:-}" ]; then chmod 555 "$FAKE_LOCK"; fi ;; esac'
      echo "echo \"orange $ver\""
    } >"$env_dir/bin/orange"
    chmod 755 "$env_dir/bin/orange"
    ;;
  build)
    while [ $# -gt 0 ]; do case "$1" in --out-dir) out="$2"; shift ;; esac; shift; done
    for pkg in core capabilities runtime server cli; do
      echo "built $pkg" >"$out/orange_${pkg}-${FAKE_BUILD_VERSION:-0.1.0}-py3-none-any.whl"
    done
    ;;
  export)
    while [ $# -gt 0 ]; do case "$1" in --output-file) out="$2"; shift ;; esac; shift; done
    printf 'anyio==4.11.0 \\\n    --hash=sha256:%s\n' "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb" >"$out"
    ;;
esac
exit 0
"""

# stands in for GitHub: every download fails like a missing release (HTTP 404)
FAKE_CURL = """#!/bin/sh
for arg in "$@"; do url="$arg"; done
echo "$url" >>"$FAKE_CURL_LOG"
echo "curl: (22) The requested URL returned error: 404" >&2
exit 22
"""


def make_dist(folder: Path, version: str = VERSION, *, requirements: bool = True) -> Path:
    """Release files as scripts/build_release.sh writes them (placeholder wheels)."""
    folder.mkdir(parents=True, exist_ok=True)
    lines = []
    for pkg in PACKAGES:
        wheel = folder / f"orange_{pkg}-{version}-py3-none-any.whl"
        wheel.write_bytes(f"placeholder {pkg} {version}".encode())
        lines.append(f"{hashlib.sha256(wheel.read_bytes()).hexdigest()}  {wheel.name}")
    extra = folder / ("requirements.txt" if requirements else "constraints.txt")
    extra.write_text(REQUIREMENTS if requirements else "httpx==0.28.1\n", encoding="utf-8")
    lines.append(f"{hashlib.sha256(extra.read_bytes()).hexdigest()}  {extra.name}")
    (folder / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


@pytest.fixture
def sandbox(tmp_path: Path) -> dict[str, Path]:
    # a user name with Chinese characters and a space, as in the P1-7 installation test
    home = tmp_path / "测试用户 张三"
    home.mkdir()
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    uv = fake_bin / "uv"
    uv.write_text(FAKE_UV, encoding="utf-8")
    uv.chmod(0o755)
    curl = tmp_path / "fake-curl" / "curl"
    curl.parent.mkdir()
    curl.write_text(FAKE_CURL, encoding="utf-8")
    curl.chmod(0o755)
    orange_home = home / ".orange"
    return {
        "home": home,
        "orange_home": orange_home,
        "runtime": orange_home / "runtime",
        "env": orange_home / "runtime" / "env",
        "dist": make_dist(tmp_path / "dist"),
        "uv": uv,
        "curl_dir": curl.parent,
        "curl_log": tmp_path / "curl.log",
        "log": tmp_path / "uv.log",
        "state": tmp_path / "uv.tool-installed",
        "bin": home / ".local" / "bin",
    }


def run_installer(
    box: dict[str, Path],
    *args: str,
    env: dict[str, str] | None = None,
    shell: str = "sh",
    source: Path | str | None = None,
    script: Path = INSTALL_SH,
) -> subprocess.CompletedProcess[str]:
    base = {
        "PATH": f"{box['curl_dir']}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(box["home"]),
        "LANG": "en_US.UTF-8",
        "ORANGE_UV": str(box["uv"]),
        "FAKE_UV_LOG": str(box["log"]),
        "FAKE_UV_STATE": str(box["state"]),
        "FAKE_CURL_LOG": str(box["curl_log"]),
        "TMPDIR": str(box["home"].parent),
    }
    base.update(env or {})
    source_args = [] if source == "" else ["--source", str(source or box["dist"])]
    return subprocess.run(
        [shell, str(script), *source_args, *args],
        env=base,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def uv_calls(box: dict[str, Path]) -> list[dict[str, str]]:
    """The fake uv's calls, each with the folder and the variables it saw."""
    calls: list[dict[str, str]] = []
    if not box["log"].exists():
        return calls
    for line in box["log"].read_text(encoding="utf-8").splitlines():
        if line.startswith("CALL "):
            calls.append({"call": line[5:]})
        else:
            key, _, value = line.partition("=")
            calls[-1][key] = value
    return calls


def the_call(box: dict[str, Path], prefix: str) -> dict[str, str]:
    found = [c for c in uv_calls(box) if c["call"].startswith(prefix)]
    assert len(found) == 1, uv_calls(box)
    return found[0]


def sync_call(box: dict[str, Path]) -> dict[str, str]:
    return the_call(box, "pip sync")


def orange_version(box: dict[str, Path]) -> str:
    out = subprocess.run([str(box["env"] / "bin" / "orange"), "--version"], capture_output=True, text=True)
    return out.stdout.strip()


# ------------------------------------------------------------------------------------- installs


def test_installs_a_hash_checked_environment_under_runtime(sandbox: dict[str, Path]) -> None:
    result = run_installer(sandbox)
    assert result.returncode == 0, result.stderr + result.stdout
    runtime, env = sandbox["runtime"], sandbox["env"]
    wheels = runtime / "wheels" / VERSION
    venv = the_call(sandbox, "venv")
    assert venv["call"] == f"venv --no-project --relocatable --quiet --python 3.12 {runtime}/env.new"
    # Orange's own Python, managed by uv in runtime/python (a system Python upgrade cannot break it)
    assert venv["UV_PYTHON_INSTALL_DIR"] == f"{runtime}/python"
    assert venv["UV_PYTHON_PREFERENCE"] == "only-managed"
    sync = sync_call(sandbox)
    assert sync["call"] == f"pip sync --python {runtime}/env.new/bin/python --require-hashes install-requirements.txt"
    assert sync["PWD"] == str(wheels)  # the wheels are listed by relative path
    requirements = (wheels / "install-requirements.txt").read_text(encoding="utf-8")
    assert requirements.startswith(REQUIREMENTS)  # third-party: the sha256 of uv.lock
    for pkg in PACKAGES:
        wheel = wheels / f"orange_{pkg}-{VERSION}-py3-none-any.whl"
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        assert f"\n./{wheel.name} --hash=sha256:{digest}\n" in requirements
    # in place, the temporary folders gone, `orange` linked into ~/.local/bin
    assert orange_version(sandbox) == f"orange {VERSION}"
    assert not (runtime / "env.new").exists() and not (runtime / "env.old").exists()
    link = sandbox["bin"] / "orange"
    assert link.is_symlink() and os.readlink(link) == str(env / "bin" / "orange")
    assert f"Orange is installed: {link} (environment: {env})" in result.stdout
    assert f'export PATH="{sandbox["bin"]}:$PATH"' in result.stdout  # ~/.local/bin is not on PATH here
    assert "orange self update" in result.stdout
    record = read_install_record(sandbox["orange_home"])
    assert record is not None
    assert (record.orange_version, record.source_kind, record.source) == (VERSION, "wheels", str(sandbox["dist"]))
    assert (record.layout, record.env_dir, record.bin_dir) == ("env", str(env), str(sandbox["bin"]))
    assert record.uv_origin == "path"
    # Orange home is private (plan §5.17), not the umask's 0755
    assert stat.S_IMODE(sandbox["orange_home"].stat().st_mode) == 0o700


def test_python_settings_of_the_user_win(sandbox: dict[str, Path]) -> None:
    result = run_installer(sandbox, env={"UV_PYTHON_PREFERENCE": "managed", "UV_PYTHON_INSTALL_DIR": "/opt/py"})
    assert result.returncode == 0, result.stderr
    venv = the_call(sandbox, "venv")
    assert (venv["UV_PYTHON_PREFERENCE"], venv["UV_PYTHON_INSTALL_DIR"]) == ("managed", "/opt/py")


def test_an_installed_orange_is_left_alone_without_force(sandbox: dict[str, Path]) -> None:
    assert run_installer(sandbox).returncode == 0
    sandbox["log"].unlink()
    again = run_installer(sandbox)
    assert again.returncode == 0, again.stderr
    assert f"Orange ({VERSION}) is already installed. Nothing changed" in again.stdout
    assert [c["call"] for c in uv_calls(sandbox)] == ["--color never --version"]  # nothing installed


def test_an_upgrade_replaces_the_environment_and_says_what_to_do_next(sandbox: dict[str, Path], tmp_path: Path) -> None:
    assert run_installer(sandbox).returncode == 0
    newer = make_dist(tmp_path / "dist-0.2.0", "0.2.0")
    result = run_installer(sandbox, "--force", source=newer)
    assert result.returncode == 0, result.stderr
    assert f"Orange {VERSION} -> 0.2.0: installed in {sandbox['env']}" in result.stdout
    assert "orange server stop" in result.stdout and "orange migrate --all" in result.stdout
    assert "Try it in demo mode" not in result.stdout  # no tutorial on an upgrade
    assert orange_version(sandbox) == "orange 0.2.0"
    wheels = sandbox["runtime"] / "wheels"
    assert sorted(p.name for p in wheels.iterdir()) == ["0.2.0"]  # the old version's wheels are gone
    assert not (sandbox["runtime"] / "env.old").exists()
    record = read_install_record(sandbox["orange_home"])
    assert record is not None and record.orange_version == "0.2.0"


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"FAKE_SYNC_FAIL": "1"}, "installing the packages failed; the installed Orange (if any) is unchanged"),
        ({"FAKE_BROKEN_ORANGE": "1"}, "the new environment does not run orange; the installed Orange (if any) is unchanged"),
    ],
)
def test_a_failed_upgrade_keeps_the_installed_environment(
    sandbox: dict[str, Path], tmp_path: Path, env: dict[str, str], message: str
) -> None:
    assert run_installer(sandbox).returncode == 0
    newer = make_dist(tmp_path / "dist-0.2.0", "0.2.0")
    result = run_installer(sandbox, "--force", source=newer, env=env)
    assert result.returncode == 1
    assert message in result.stderr
    assert orange_version(sandbox) == f"orange {VERSION}"
    assert not (sandbox["runtime"] / "env.new").exists()
    record = read_install_record(sandbox["orange_home"])
    assert record is not None and record.orange_version == VERSION


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write into a read-only folder")
@pytest.mark.parametrize("lang", ["en", "zh"])
def test_nothing_after_the_switch_fails_the_installer(sandbox: dict[str, Path], tmp_path: Path, lang: str) -> None:
    """Once the new environment is in place, a later step that fails (here the orange link: the user removed
    it and ~/.local/bin is read-only) only notes it. A non-zero exit would make `orange self update` report
    the old version as unchanged and skip the migration while the new version is already active."""
    assert run_installer(sandbox).returncode == 0
    link = sandbox["bin"] / "orange"
    link.unlink()
    sandbox["bin"].chmod(0o555)
    try:
        newer = make_dist(tmp_path / "dist-0.2.0", "0.2.0")
        result = run_installer(
            sandbox, "--force", "--lang", lang, source=newer, env={"ORANGE_INSTALL_CALLER": "orange-self-update"}
        )
    finally:
        sandbox["bin"].chmod(0o755)
    assert result.returncode == 0, result.stderr + result.stdout
    assert orange_version(sandbox) == "orange 0.2.0"
    assert not link.exists() and not (sandbox["runtime"] / "env.old").exists()
    target = sandbox["env"] / "bin" / "orange"
    if lang == "en":
        assert f"Could not link {link} to {target}. Run Orange as {target}" in result.stdout
        assert f"Orange {VERSION} -> 0.2.0: installed in {sandbox['env']} (command: {target})." in result.stdout
    else:
        assert f"无法创建链接 {link} -> {target}。请用 {target} 运行 Orange" in result.stdout
        assert f"Orange {VERSION} -> 0.2.0：已安装到 {sandbox['env']}（命令：{target}）。" in result.stdout
    record = read_install_record(sandbox["orange_home"])
    assert record is not None and record.orange_version == "0.2.0"


def test_a_dry_run_still_shows_the_link(sandbox: dict[str, Path]) -> None:
    result = run_installer(sandbox, "--dry-run")
    assert result.returncode == 0, result.stderr
    link, target = sandbox["bin"] / "orange", sandbox["env"] / "bin" / "orange"
    assert f"+ ln -sf {target} {link}\n" in result.stdout
    assert "Could not link" not in result.stdout
    assert not sandbox["bin"].exists()  # nothing made


def test_the_old_uv_tool_installation_is_replaced_with_force(sandbox: dict[str, Path]) -> None:
    """Installers before 2026-12 made a uv tool `orange-cli`; --force moves Orange to runtime/env."""
    sandbox["state"].touch()  # the fake uv now lists orange-cli v0.0.9
    tool_exe = sandbox["home"] / ".local" / "share" / "uv" / "tools" / "orange-cli" / "bin" / "orange"
    tool_exe.parent.mkdir(parents=True)
    tool_exe.write_text("#!/bin/sh\necho 'orange 0.0.9'\n", encoding="utf-8")
    sandbox["bin"].mkdir(parents=True)
    (sandbox["bin"] / "orange").symlink_to(tool_exe)

    left = run_installer(sandbox, env={"FORCE_COLOR": "1"})  # uv colours `tool list` unless --color never
    assert left.returncode == 0, left.stderr
    assert "Orange (0.0.9) is already installed. Nothing changed" in left.stdout
    assert not sandbox["env"].exists()

    result = run_installer(sandbox, "--force", env={"FORCE_COLOR": "1"})
    assert result.returncode == 0, result.stderr
    assert "Removing the old installation (uv tool orange-cli)" in result.stdout
    assert "Orange 0.0.9 -> 0.1.0" in result.stdout
    calls = [c["call"] for c in uv_calls(sandbox)]
    assert "--color never tool uninstall orange-cli" in calls
    assert calls.index("--color never tool uninstall orange-cli") > calls.index(next(c for c in calls if c.startswith("pip sync")))
    assert os.readlink(sandbox["bin"] / "orange") == str(sandbox["env"] / "bin" / "orange")


def test_a_foreign_orange_command_is_left_alone(sandbox: dict[str, Path]) -> None:
    sandbox["bin"].mkdir(parents=True)
    foreign = sandbox["bin"] / "orange"
    foreign.write_text("#!/bin/sh\necho another program\n", encoding="utf-8")
    result = run_installer(sandbox)
    assert result.returncode == 0, result.stderr
    assert foreign.read_text(encoding="utf-8") == "#!/bin/sh\necho another program\n"
    assert "exists and is not Orange's link, so it was left alone" in result.stdout
    assert f"Orange is installed: {foreign}" in result.stdout


def test_the_link_goes_where_orange_bin_dir_says(sandbox: dict[str, Path], tmp_path: Path) -> None:
    bin_dir = tmp_path / "my bin"
    result = run_installer(sandbox, env={"ORANGE_BIN_DIR": str(bin_dir), "PATH": f"{bin_dir}:/usr/bin:/bin"})
    assert result.returncode == 0, result.stderr
    assert os.readlink(bin_dir / "orange") == str(sandbox["env"] / "bin" / "orange")
    assert "export PATH" not in result.stdout  # already on PATH
    assert not (sandbox["bin"] / "orange").exists()


def test_a_later_run_keeps_the_bin_folder_of_the_first(sandbox: dict[str, Path], tmp_path: Path) -> None:
    """`orange self update` runs the installer without ORANGE_BIN_DIR: the link stays where it was."""
    bin_dir = tmp_path / "tools"
    assert run_installer(sandbox, env={"ORANGE_BIN_DIR": str(bin_dir)}).returncode == 0
    again = run_installer(sandbox, "--force")
    assert again.returncode == 0, again.stderr
    assert os.readlink(bin_dir / "orange") == str(sandbox["env"] / "bin" / "orange")
    assert not (sandbox["bin"] / "orange").exists()
    record = read_install_record(sandbox["orange_home"])
    assert record is not None and record.bin_dir == str(bin_dir)


def test_under_orange_self_update_the_next_steps_are_left_out(sandbox: dict[str, Path]) -> None:
    """The update command stopped the server and migrates the workspaces itself."""
    assert run_installer(sandbox).returncode == 0
    result = run_installer(sandbox, "--force", env={"ORANGE_INSTALL_CALLER": "orange-self-update"})
    assert result.returncode == 0, result.stderr
    assert f"Orange {VERSION} -> {VERSION}: installed in" in result.stdout
    assert "orange migrate --all" not in result.stdout and "orange server stop" not in result.stdout


def test_a_checkout_is_built_and_its_lock_exported_with_hashes(sandbox: dict[str, Path], tmp_path: Path) -> None:
    checkout = tmp_path / "Orange-agent"
    (checkout / "packages" / "orange-cli").mkdir(parents=True)
    (checkout / "packages" / "orange-cli" / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    result = run_installer(sandbox, source=checkout)
    assert result.returncode == 0, result.stderr
    assert "has no web build" in result.stdout
    build, export = the_call(sandbox, "build"), the_call(sandbox, "export")
    assert build["PWD"] == export["PWD"] == str(checkout)
    assert "--all-packages --wheel" in build["call"]
    assert "--frozen --no-dev --all-packages --no-emit-workspace" in export["call"]
    assert "--no-hashes" not in export["call"]
    requirements = (sandbox["runtime"] / "wheels" / VERSION / "install-requirements.txt").read_text("utf-8")
    assert "anyio==4.11.0" in requirements and f"./orange_cli-{VERSION}-py3-none-any.whl --hash=sha256:" in requirements
    record = read_install_record(sandbox["orange_home"])
    assert record is not None and (record.source_kind, record.source) == ("checkout", str(checkout))


def test_a_checkout_with_an_outdated_web_build_is_reported(sandbox: dict[str, Path], tmp_path: Path) -> None:
    """The web UI of a checkout is a build artefact: older than its sources = the installed UI lacks changes."""
    checkout = tmp_path / "Orange-agent"
    (checkout / "packages" / "orange-cli").mkdir(parents=True)
    (checkout / "packages" / "orange-cli" / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    index = checkout / "packages" / "orange-server" / "src" / "orange_server" / "static" / "index.html"
    page = checkout / "web" / "app" / "src" / "App.tsx"
    page_test = checkout / "web" / "app" / "src" / "__tests__" / "App.test.tsx"
    catalog = checkout / "content" / "locales" / "en" / "web.json"
    for path in (index, page, page_test, catalog):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
        os.utime(path, (1_000, 1_000))

    def notes() -> str:
        result = run_installer(sandbox, "--force", source=checkout)
        assert result.returncode == 0, result.stderr
        assert "has no web build" not in result.stdout
        return result.stdout

    assert "is older than its web sources" not in notes()
    os.utime(page_test, (2_000, 2_000))  # a test is not part of the build
    assert "is older than its web sources" not in notes()
    os.utime(catalog, (2_000, 2_000))
    assert "is older than its web sources" in notes()
    os.utime(index, (3_000, 3_000))
    assert "is older than its web sources" not in notes()
    os.utime(page, (4_000, 4_000))
    assert "is older than its web sources" in notes()


def test_dry_run_of_a_git_source_clones_the_ref(sandbox: dict[str, Path]) -> None:
    if shutil.which("git") is None:
        pytest.skip("no git")
    url = "git+https://git.example/team/Orange-agent@v0.2.0"
    result = run_installer(sandbox, "--dry-run", source=url)
    assert result.returncode == 0, result.stderr
    assert "+ git clone --quiet --depth 1 --branch v0.2.0 https://git.example/team/Orange-agent " in result.stdout
    assert re.search(r"\+ .*uv build --all-packages --wheel", result.stdout)
    assert "--require-hashes install-requirements.txt" in result.stdout
    assert "Dry run" in result.stdout
    assert not sandbox["orange_home"].exists()


# ------------------------------------------------------------------------- a missing release


def test_a_missing_default_release_explains_the_alternatives(sandbox: dict[str, Path]) -> None:
    """No release published yet: GitHub answers 404 for the release files."""
    result = run_installer(sandbox, source="")
    assert result.returncode == 1
    downloads = sandbox["curl_log"].read_text(encoding="utf-8").split()
    assert downloads == [f"https://github.com/BennettL569/Orange-agent/releases/download/v{VERSION}/SHA256SUMS"]
    assert f"Orange {VERSION} could not be downloaded from https://github.com/BennettL569/Orange-agent/releases" in result.stderr
    assert f"no release v{VERSION} has been published there yet" in result.stderr
    assert "repository is private" not in result.stderr  # the repository is public
    # run from this checkout: the exact command for it
    assert f'sh "{REPO}/packaging/install.sh" --source "{REPO}"' in result.stderr
    assert "--source <folder>" in result.stderr
    assert not sandbox["env"].exists()


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_a_missing_release_through_a_pipe_suggests_a_clone(sandbox: dict[str, Path], lang: str) -> None:
    """`curl … | sh`: the installer is not in a checkout, so it tells how to get one."""
    env = {
        "PATH": f"{sandbox['curl_dir']}:/usr/bin:/bin",
        "HOME": str(sandbox["home"]),
        "ORANGE_UV": str(sandbox["uv"]),
        "FAKE_UV_LOG": str(sandbox["log"]),
        "FAKE_UV_STATE": str(sandbox["state"]),
        "FAKE_CURL_LOG": str(sandbox["curl_log"]),
        "TMPDIR": str(sandbox["home"].parent),
    }
    result = subprocess.run(
        ["sh", "-s", "--", "--lang", lang],
        input=INSTALL_SH.read_text(encoding="utf-8"),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 1
    assert "git clone https://github.com/BennettL569/Orange-agent.git orange-src" in result.stderr
    assert "sh orange-src/packaging/install.sh --source orange-src" in result.stderr
    if lang == "zh":
        assert f"那里还没有发布 v{VERSION}" in result.stderr and "请改为从源码目录安装：" in result.stderr
        assert "私有" not in result.stderr
    else:
        assert "Install from a source checkout instead:" in result.stderr
    assert "gh repo clone" not in result.stderr  # a public repository needs no GitHub login


def test_another_release_url_that_cannot_be_read_says_so(sandbox: dict[str, Path]) -> None:
    result = run_installer(sandbox, source="https://files.example/orange/0.1.0")
    assert result.returncode == 1
    assert "could not download https://files.example/orange/0.1.0/SHA256SUMS" in result.stderr
    assert "git clone" not in result.stderr


def test_release_files_without_requirements_are_refused(sandbox: dict[str, Path], tmp_path: Path) -> None:
    old = make_dist(tmp_path / "old-dist", requirements=False)
    result = run_installer(sandbox, source=old)
    assert result.returncode == 1
    assert "requirements.txt is missing" in result.stderr and "constraints.txt" in result.stderr


# ------------------------------------------------------------------------------------- mirrors


def test_cn_mirror_install_is_remembered(sandbox: dict[str, Path]) -> None:
    result = run_installer(sandbox, "--mirror", "cn")
    assert result.returncode == 0, result.stderr + result.stdout
    for call in (the_call(sandbox, "venv"), sync_call(sandbox)):  # uv downloads Python, then the packages
        assert call["UV_DEFAULT_INDEX"] == CN.pypi_index
        assert call["UV_INDEX_URL"] == ""
        assert call["UV_PYTHON_INSTALL_MIRROR"] == CN.python_downloads
    assert f"PyPI mirror: {CN.pypi_index}" in result.stdout
    record = read_install_record(sandbox["orange_home"])
    assert record is not None
    assert (record.mirror, record.pypi_mirror, record.python_mirror, record.uv_mirror) == (
        "cn",
        CN.pypi_index,
        CN.python_downloads,
        "pypi",
    )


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
    assert sync_call(sandbox)["UV_DEFAULT_INDEX"] == CN.pypi_index


def test_mirror_none_forgets_them(sandbox: dict[str, Path]) -> None:
    assert run_installer(sandbox, "--mirror", "cn").returncode == 0
    sandbox["log"].unlink()
    result = run_installer(sandbox, "--force", "--mirror", "none")
    assert result.returncode == 0, result.stderr
    assert "last installation" not in result.stdout
    assert sync_call(sandbox)["UV_DEFAULT_INDEX"] == ""
    record = read_install_record(sandbox["orange_home"])
    assert record is not None and record.mirror is None and record.pypi_mirror is None


def test_uv_variables_count_as_mirror_settings(sandbox: dict[str, Path]) -> None:
    aliyun = "https://mirrors.aliyun.com/pypi/simple/"
    result = run_installer(sandbox, env={"UV_INDEX_URL": aliyun})
    assert result.returncode == 0, result.stderr
    call = sync_call(sandbox)
    # moved to UV_DEFAULT_INDEX; uv refuses --index-url together with --default-index
    assert (call["UV_DEFAULT_INDEX"], call["UV_INDEX_URL"]) == (aliyun, "")
    record = read_install_record(sandbox["orange_home"])
    assert record is not None and record.pypi_mirror == aliyun and record.mirror is None


def test_mirror_credentials_are_used_but_never_shown_or_written(sandbox: dict[str, Path]) -> None:
    url = "https://alice:s3cret@mirror.example/simple"
    result = run_installer(sandbox, "--pypi-mirror", url)
    assert result.returncode == 0, result.stderr
    assert sync_call(sandbox)["UV_DEFAULT_INDEX"] == url
    assert "s3cret" not in result.stdout + result.stderr
    assert "https://***@mirror.example/simple" in result.stdout
    text = (sandbox["runtime"] / "install.toml").read_text(encoding="utf-8")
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
    assert not sandbox["runtime"].exists()


def test_checksum_mismatch_of_a_release_file_stops(sandbox: dict[str, Path]) -> None:
    (sandbox["dist"] / f"orange_core-{VERSION}-py3-none-any.whl").write_bytes(b"tampered")
    result = run_installer(sandbox)
    assert result.returncode == 1
    assert "checksum mismatch" in result.stderr
    assert not sandbox["env"].exists()
    assert not [c for c in uv_calls(sandbox) if c["call"].startswith(("venv", "pip"))]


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
    again = run_installer(sandbox, "--force", "--lang", "zh", env={"LC_ALL": utf8}, shell=shell)
    assert again.returncode == 0, again.stderr
    assert f"Orange {VERSION} -> {VERSION}：已安装到" in again.stdout


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write anywhere")
def test_a_record_that_cannot_be_written_is_reported(sandbox: dict[str, Path]) -> None:
    """`write_record || note …` runs without `set -e`: a failed write must still reach the note."""
    runtime = sandbox["runtime"]
    # the installed `orange --version` makes runtime/ read-only, i.e. just before the record is written
    try:
        result = run_installer(sandbox, "--mirror", "cn", env={"FAKE_LOCK": str(runtime)})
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
    assert "--require-hashes install-requirements.txt" in result.stdout
    assert "Dry run" in result.stdout
    assert not (sandbox["orange_home"]).exists()


# ---------------------------------------------------------------------------------- static checks

SCRIPT = INSTALL_SH.read_text(encoding="utf-8")


def test_help_prints_the_whole_header() -> None:
    result = subprocess.run(["sh", str(INSTALL_SH), "--help"], capture_output=True, text=True, check=True)
    assert result.stdout.rstrip().endswith("ORANGE_INSTALL_LANG.")
    assert "--mirror cn" in result.stdout and "set -eu" not in result.stdout


def test_the_default_version_is_the_version_of_the_packages() -> None:
    """The default release is v$ORANGE_VERSION, and build_release.sh ships this script with the release."""
    default = re.search(r'^ORANGE_VERSION="\$\{ORANGE_VERSION:-([^}]+)\}"$', SCRIPT, re.MULTILINE)
    assert default is not None
    for pkg in PACKAGES:
        project = tomllib.loads((REPO / "packages" / f"orange-{pkg}" / "pyproject.toml").read_text("utf-8"))
        assert project["project"]["version"] == default.group(1), f"orange-{pkg}"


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


def test_third_party_packages_are_installed_with_require_hashes() -> None:
    """`uv tool install` ignored the hashes (tested 2026-11-28); the environment is filled with pip sync."""
    assert "uv tool install" not in SCRIPT.replace("# ", "")
    assert '"$UV" tool install' not in SCRIPT
    assert SCRIPT.count("--require-hashes install-requirements.txt") >= 2  # the real run and the dry run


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


def test_install_test_uses_the_installed_environment() -> None:
    """Since 2026-12 Orange lives in ~/.orange/runtime/env, not in a uv tool environment."""
    assert 'env_dir="$fake_home/.orange/runtime/env"' in TEST_SCRIPT
    assert "tool dir" not in TEST_SCRIPT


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
            if re.search(r'"\$UV"\s+(?!--color never)[a-z-][^|]*(?<!\|)\|(?!\|)', line):  # piped into grep / awk
                bad.append(f"{path.name}:{n}: {line.strip()}")
    assert not bad, "uv output read by a script must use --color never:\n" + "\n".join(bad)
