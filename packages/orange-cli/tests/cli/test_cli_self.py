"""``orange self check|update|backup`` and the update reminder, in en and zh-CN (plan §5.16).

The release feed is a local file (the test isolation points ``ORANGE_UPDATE_FEED`` at one); the installer
and the new ``orange`` are never run: ``selfcmd.run_process`` is replaced."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_cli import __version__
from orange_cli.commands import selfcmd
from orange_cli.testing import make_workspace, run_cli
from orange_core.i18n import t
from orange_core.mirrors import PRESETS
from orange_core.paths import HomePaths
from orange_core.updates import Release, UpdateStatus, make_backup, read_status, write_status
from orange_core.workspace import init_workspace

LOCALES = ["en", "zh-CN"]
INSTALLER = b'#!/bin/sh\necho "installing $*"\n'


def _write_feed(path: Path, releases: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(releases), encoding="utf-8")


def _release(root: Path, tag: str, *, prerelease: bool = False, installer: bytes | None = INSTALLER) -> dict:
    """A release folder next to the feed (``SHA256SUMS`` + ``install.sh``) and its feed entry."""
    folder = root / tag
    folder.mkdir(parents=True, exist_ok=True)
    assets = []
    if installer is not None:
        (folder / "install.sh").write_bytes(installer)
        (folder / "SHA256SUMS").write_text(f"{hashlib.sha256(installer).hexdigest()}  install.sh\n")
        assets = [
            {"name": "SHA256SUMS", "browser_download_url": f"{tag}/SHA256SUMS"},
            {"name": "install.sh", "browser_download_url": f"{tag}/install.sh"},
        ]
    return {
        "tag_name": tag,
        "prerelease": prerelease,
        "draft": False,
        "published_at": "2026-11-20T08:00:00Z",
        "html_url": f"https://github.com/example/orange/releases/tag/{tag}",
        "assets": assets,
    }


@pytest.fixture
def feed(orange_home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The feed file of the test isolation, with 0.3.0 (stable) and 0.4.0b1 (beta)."""
    path = Path(os.environ["ORANGE_UPDATE_FEED"])
    root = path.parent
    _write_feed(path, [_release(root, "v0.4.0b1", prerelease=True), _release(root, "v0.3.0")])
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)
    return path


def _install_record(home: Path, **values: str) -> None:
    record = home / "runtime" / "install.toml"
    record.parent.mkdir(parents=True, exist_ok=True)
    keys = ("mirror", "pypi_mirror", "python_mirror", "uv_mirror")
    body = "".join(f'{k} = "{values.get(k, "")}"\n' for k in keys)
    version = values.get("orange_version", "0.1.0")
    record.write_text(
        f'schema_version = 1\norange_version = "{version}"\nlayout = "env"\n' + body, encoding="utf-8"
    )


class Machine:
    """What ``orange self update`` would do to the machine, recorded. The installer, like install.sh, switches
    ``runtime/env`` to the version it installs (``installs``, default: the ``--version`` asked for) and writes
    ``runtime/install.toml`` (unless ``writes_record`` is off). A failing installer (``installer_rc``) fails
    before the switch, or after it with ``fails_after_switch`` (then the record is not written, as in
    install.sh). ``runtime/env/bin/orange --version`` (``probes``) answers with the version the environment
    runs; it is not in ``calls``."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        installer_rc: int = 0,
        migrate_rc: int = 0,
        installs: str | None = None,
        fails_after_switch: bool = False,
        writes_record: bool = True,
    ) -> None:
        self.calls: list[list[str]] = []
        self.envs: list[dict[str, str] | None] = []
        self.probes: list[list[str]] = []
        self.installer_seen: bytes | None = None
        self.installer_rc = installer_rc
        self.migrate_rc = migrate_rc
        self.installs = installs
        self.fails_after_switch = fails_after_switch
        self.writes_record = writes_record
        self.env_version = __version__
        self.live = False
        monkeypatch.setattr(selfcmd, "installer_managed", lambda: True)
        monkeypatch.setattr(selfcmd, "server_live", lambda: self.live)
        monkeypatch.setattr(selfcmd, "run_process", self.run)

    def run(
        self, args: list[str], *, capture: bool = False, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        if args[1:] == ["--version"]:
            assert args[0] == str(HomePaths(orange_home_dir()).runtime_env / "bin" / "orange") and capture
            self.probes.append(list(args))
            return subprocess.CompletedProcess(args, 0, stdout=f"orange {self.env_version}\n", stderr="")
        self.calls.append(list(args))
        self.envs.append(env)
        if args[0] == "sh":
            self.installer_seen = Path(args[1]).read_bytes()
            version = self.installs or args[args.index("--version") + 1]
            if self.installer_rc == 0 or self.fails_after_switch:
                self.env_version = version
            if self.installer_rc == 0 and self.writes_record:
                _install_record(orange_home_dir(), orange_version=version)
            return subprocess.CompletedProcess(args, self.installer_rc, stdout="installed\n", stderr="")
        return subprocess.CompletedProcess(args, self.migrate_rc, stdout='{"workspaces": []}', stderr="")


def orange_home_dir() -> Path:
    return Path(os.environ["ORANGE_HOME"])


# ---------------------------------------------------------------------------------------------- self check


@pytest.mark.parametrize("lang", LOCALES)
def test_check_reports_a_newer_version(feed: Path, lang: str) -> None:
    result = run_cli(["--lang", lang, "self", "check"])
    assert result.exit_code == 0, result.output
    assert t("cli.self.current", lang, version=__version__) in result.output
    assert t("cli.self.latest", lang, version="0.3.0", date="2026-11-20") in result.output
    assert t("cli.self.available", lang, version="0.3.0") in result.output
    assert read_status() is not None  # cached for the reminder and the web page


def test_check_channels_and_json(feed: Path, orange_home: Path) -> None:
    data = json.loads(run_cli(["--json", "self", "check"]).stdout)
    assert data["channel"] == "stable" and data["latest"]["version"] == "0.3.0"
    assert data["update_available"] is True and data["current_version"] == __version__
    beta = json.loads(run_cli(["--json", "self", "check", "--beta"]).stdout)
    assert beta["channel"] == "beta" and beta["latest"]["version"] == "0.4.0b1"
    (orange_home / "config.toml").write_text('[updates]\nchannel = "beta"\n', encoding="utf-8")
    assert json.loads(run_cli(["--json", "self", "check"]).stdout)["channel"] == "beta"
    assert json.loads(run_cli(["--json", "self", "check", "--channel", "stable"]).stdout)["channel"] == "stable"
    bad = run_cli(["self", "check", "--channel", "nightly"])
    assert bad.exit_code == 2 and t("errors.cli.self.bad_channel", "en", value="nightly") in bad.output


def test_check_up_to_date(feed: Path) -> None:
    _write_feed(feed, [_release(feed.parent, f"v{__version__}")])
    result = run_cli(["self", "check"])
    assert result.exit_code == 0 and t("cli.self.up_to_date", "en") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_check_without_a_published_release(orange_home: Path, lang: str, tmp_path: Path, monkeypatch) -> None:
    """No release yet (or a private repository): a clear message and the documented alternatives."""
    monkeypatch.chdir(tmp_path)
    result = run_cli(["--lang", lang, "self", "check"])
    assert result.exit_code == 1
    flat = " ".join(result.output.split())
    assert "updates.feed_not_found" not in flat
    assert t("errors.updates.feed_not_found", lang, feed=os.environ["ORANGE_UPDATE_FEED"]) in flat
    assert " ".join(t("cli.hint.updates.feed_not_found", lang).split()) in flat
    data = json.loads(run_cli(["--json", "self", "check"]).stdout)
    assert data["error"]["code"] == "updates.feed_not_found"


def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        pytest.fail("demo mode made a network request")

    monkeypatch.setattr(httpx, "Client", refuse)


@pytest.mark.parametrize("lang", LOCALES)
def test_demo_mode_never_reads_a_remote_release_list(
    orange_home: Path, lang: str, tmp_path: Path, monkeypatch
) -> None:
    """The same rule as the server's: demo mode never touches the network."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORANGE_RUNTIME", "demo")
    monkeypatch.setenv("ORANGE_UPDATE_FEED", "https://releases.example.invalid/orange.json")
    _no_network(monkeypatch)
    machine = Machine(monkeypatch)
    for command in (["self", "check"], ["self", "update", "--yes"]):
        result = run_cli(["--lang", lang, *command])
        assert result.exit_code == 1, result.output
        flat = " ".join(result.output.split())
        assert " ".join(t("errors.updates.offline", lang).split()) in flat
        assert " ".join(t("cli.hint.updates.offline", lang).split()) in flat
    assert json.loads(run_cli(["--json", "self", "check"]).stdout)["error"]["code"] == "updates.offline"
    assert machine.calls == [] and not HomePaths(orange_home).backups.exists()
    assert read_status() is None  # a refusal is not a failed check


def test_demo_mode_reads_a_local_release_list(feed: Path, orange_home: Path, monkeypatch) -> None:
    monkeypatch.setenv("ORANGE_RUNTIME", "demo")
    _no_network(monkeypatch)
    machine = Machine(monkeypatch)
    check = run_cli(["self", "check"])
    assert check.exit_code == 0, check.output
    assert t("cli.self.available", "en", version="0.3.0") in check.output
    assert run_cli(["self", "update", "--dry-run"]).exit_code == 0
    update = run_cli(["self", "update", "--yes"])
    assert update.exit_code == 0, update.output
    assert len(machine.calls) == 2


def test_demo_mode_never_downloads_release_files(feed: Path, orange_home: Path, monkeypatch) -> None:
    """A local release list whose files are on a server: refused before the backup, nothing downloaded."""
    monkeypatch.setenv("ORANGE_RUNTIME", "demo")
    _no_network(monkeypatch)
    machine = Machine(monkeypatch)
    base = "https://files.example.invalid/v0.5.0"
    entry = _release(feed.parent, "v0.5.0", installer=None)
    entry["assets"] = [
        {"name": "SHA256SUMS", "browser_download_url": f"{base}/SHA256SUMS"},
        {"name": "install.sh", "browser_download_url": f"{base}/install.sh"},
    ]
    _write_feed(feed, [entry])
    assert run_cli(["self", "update", "--dry-run"]).exit_code == 0
    result = run_cli(["self", "update", "--yes"])
    assert result.exit_code == 1
    assert " ".join(t("errors.updates.offline", "en").split()) in " ".join(result.output.split())
    assert machine.calls == [] and not HomePaths(orange_home).backups.exists()


# ---------------------------------------------------------------------------------------------- not managed


@pytest.mark.parametrize("lang", LOCALES)
def test_update_of_a_checkout_explains_the_manual_way(feed: Path, orange_home: Path, lang: str, monkeypatch) -> None:
    monkeypatch.setattr(selfcmd, "run_process", lambda *a, **k: pytest.fail("must not run anything"))
    cn = PRESETS["cn"]
    _install_record(orange_home, mirror="cn", pypi_mirror=cn.pypi_index, python_mirror=cn.python_downloads)
    result = run_cli(["--lang", lang, "self", "update"])
    assert result.exit_code == 0, result.output
    assert t("cli.self.never_auto", lang) in result.output
    source = str(feed.parent / "v0.3.0")
    assert f"sh {source}/install.sh --force --version 0.3.0 --source {source} --mirror cn" in result.output
    assert t("cli.self.mirrors", lang, args="--mirror cn") in result.output
    assert t("cli.self.manual.migrate", lang) in result.output
    data = json.loads(run_cli(["--json", "self", "update"]).stdout)
    assert data["action"] == "manual" and data["target"]["version"] == "0.3.0"
    assert data["manual"]["mirror_args"] == ["--mirror", "cn"]
    assert data["manual"]["migrate_command"] == "orange migrate --all"
    assert not HomePaths(orange_home).backups.exists()


def test_manual_command_for_a_published_release() -> None:
    release = Release(
        version="0.3.0",
        tag="v0.3.0",
        source="https://github.com/o/r/releases/download/v0.3.0",
        has_installer=True,
    )
    command = selfcmd._manual_command(release, ["--pypi-mirror", "https://m.example/simple/"])
    assert command == (
        "curl -LsSf https://github.com/o/r/releases/download/v0.3.0/install.sh | sh -s -- --force --version "
        "0.3.0 --source https://github.com/o/r/releases/download/v0.3.0 --pypi-mirror https://m.example/simple/"
    )
    assert selfcmd._manual_command(None, []) == "sh packaging/install.sh --source . --force"


def test_update_when_current(feed: Path, monkeypatch) -> None:
    Machine(monkeypatch)
    _write_feed(feed, [_release(feed.parent, f"v{__version__}")])
    data = json.loads(run_cli(["--json", "self", "update", "--yes"]).stdout)
    assert data["action"] == "none" and data["update_available"] is False


def test_an_older_newest_release_is_not_offered(feed: Path, monkeypatch) -> None:
    # e.g. a beta is installed and the newest stable release is older: nothing to do, not an error
    machine = Machine(monkeypatch)
    _write_feed(feed, [_release(feed.parent, "v0.0.9")])
    result = run_cli(["--json", "self", "update", "--yes"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["action"] == "none" and data["update_available"] is False
    assert machine.calls == []


def test_downgrade_and_unknown_version_are_refused(feed: Path, monkeypatch) -> None:
    machine = Machine(monkeypatch)
    _write_feed(feed, [_release(feed.parent, "v0.0.9"), _release(feed.parent, "v0.3.0")])
    older = run_cli(["self", "update", "--version", "0.0.9", "--yes"])
    assert older.exit_code == 1
    assert t("errors.cli.self.downgrade", "en", version="0.0.9", current=__version__) in older.output
    missing = run_cli(["--lang", "zh-CN", "self", "update", "--version", "0.9.0", "--yes"])
    assert missing.exit_code == 1
    assert t("errors.cli.self.version_not_found", "zh-CN", version="0.9.0") in missing.output
    assert run_cli(["self", "update", "--version", "latest"]).exit_code == 2
    assert machine.calls == []


# ---------------------------------------------------------------------------------------------- managed


@pytest.mark.parametrize("lang", LOCALES)
def test_update_backs_up_installs_and_migrates(feed: Path, orange_home: Path, lang: str, monkeypatch) -> None:
    machine = Machine(monkeypatch)
    _install_record(orange_home, mirror="cn")
    ws = init_workspace(orange_home.parent / f"ws-{lang}", name="Thesis", git=False)
    ws.close()
    result = run_cli(["--lang", lang, "self", "update", "--yes"])
    assert result.exit_code == 0, result.output
    # 1. backup of the home and the workspace
    backups = sorted(HomePaths(orange_home).backups.iterdir())
    assert len(backups) == 1 and backups[0].name.endswith(f"-update-{__version__}-to-0.3.0")
    manifest = json.loads((backups[0] / "manifest.json").read_text(encoding="utf-8"))
    assert [w["status"] for w in manifest["workspaces"]] == ["ok"]
    # 2. the verified installer of the release, with the remembered mirrors
    installer, migrate = machine.calls
    assert machine.installer_seen == INSTALLER
    source = str(feed.parent / "v0.3.0")
    short = "zh" if lang == "zh-CN" else "en"
    assert installer[2:] == ["--force", "--version", "0.3.0", "--source", source, "--mirror", "cn", "--lang", short]
    assert not Path(installer[1]).exists()  # the temporary copy is removed
    # 3. the NEW orange migrates
    assert migrate[0] == str(HomePaths(orange_home).runtime_env / "bin" / "orange")
    assert migrate[-2:] == ["migrate", "--all"]
    assert t("cli.self.updated", lang, old=__version__, new="0.3.0") in result.output
    assert t("cli.self.version_differs", lang, installed="0.3.0", version="0.3.0") not in result.output
    status = read_status()
    assert status is not None and status.current_version == "0.3.0"
    # the installer knows `orange self update` runs it (and leaves out the steps done here); the migration doesn't
    assert machine.envs == [{"ORANGE_INSTALL_CALLER": "orange-self-update"}, None]


@pytest.mark.parametrize("lang", LOCALES)
def test_update_reports_the_version_the_installer_installed(
    feed: Path, orange_home: Path, lang: str, monkeypatch
) -> None:
    """A release labelled 0.3.0 whose files are 0.2.0: say what was installed, not what the list claimed."""
    Machine(monkeypatch, installs="0.2.0")
    result = run_cli(["--lang", lang, "self", "update", "--yes"])
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    assert " ".join(t("cli.self.version_differs", lang, installed="0.2.0", version="0.3.0").split()) in flat
    assert t("cli.self.updated", lang, old=__version__, new="0.2.0") in result.output
    status = read_status()
    assert status is not None and status.current_version == "0.2.0"
    data = json.loads(run_cli(["--json", "self", "check"]).stdout)
    assert data["current_version"] == __version__  # the running process is still the old one


def test_update_json(feed: Path, orange_home: Path, monkeypatch) -> None:
    machine = Machine(monkeypatch)
    data = json.loads(run_cli(["--json", "self", "update", "--yes", "--skip-workspace-backup"]).stdout)
    assert data["ok"] is True and data["action"] == "update" and data["installed_version"] == "0.3.0"
    assert data["installer"]["exit_code"] == 0 and data["installer"]["output"] == "installed\n"
    assert data["installer"]["switched"] is True and data["pruned_backups"] == []
    assert data["migrate"]["result"] == {"workspaces": []}
    assert "--json" in machine.calls[1]
    assert data["plan"]["backup_workspaces"] is False


@pytest.mark.parametrize("lang", LOCALES)
def test_update_removes_update_backups_beyond_keep_backups(
    feed: Path, orange_home: Path, lang: str, monkeypatch
) -> None:
    Machine(monkeypatch)
    (orange_home / "config.toml").write_text("[updates]\nkeep_backups = 1\n", encoding="utf-8")
    old_update, _ = make_backup(
        reason="update", orange_version="0.0.1", target_version="0.0.2", now=datetime(2026, 1, 1, tzinfo=UTC)
    )
    old_manual, _ = make_backup(reason="manual", orange_version="0.0.1", now=datetime(2026, 1, 2, tzinfo=UTC))
    result = run_cli(["--lang", lang, "self", "update", "--yes"])
    assert result.exit_code == 0, result.output
    assert not old_update.exists() and old_manual.exists()
    (new,) = [p for p in HomePaths(orange_home).backups.iterdir() if p.name.endswith("-to-0.3.0")]
    assert sorted(p.name for p in HomePaths(orange_home).backups.iterdir()) == sorted([new.name, old_manual.name])
    flat = " ".join(result.output.split())
    assert " ".join(t("cli.self.backup.pruned", lang, count=1, keep=1).split()) in flat


def test_beta_channel_update(feed: Path, monkeypatch) -> None:
    machine = Machine(monkeypatch)
    result = run_cli(["self", "update", "--beta", "--yes"])
    assert result.exit_code == 0, result.output
    assert machine.calls[0][3:5] == ["--version", "0.4.0b1"]


def test_dry_run_changes_nothing(feed: Path, orange_home: Path, monkeypatch) -> None:
    machine = Machine(monkeypatch)
    result = run_cli(["self", "update", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert t("cli.self.plan.dry_run", "en") in result.output
    assert t("cli.self.plan.header", "en", current=__version__, version="0.3.0", channel="stable") in result.output
    assert machine.calls == [] and not HomePaths(orange_home).backups.exists()
    data = json.loads(run_cli(["--json", "self", "update", "--dry-run"]).stdout)
    assert data["action"] == "dry_run" and data["plan"]["to_version"] == "0.3.0"


@pytest.mark.parametrize("lang", LOCALES)
def test_update_needs_confirmation_and_a_stopped_server(feed: Path, orange_home: Path, lang: str, monkeypatch) -> None:
    machine = Machine(monkeypatch)
    unconfirmed = run_cli(["--lang", lang, "self", "update"])
    assert unconfirmed.exit_code == 1
    assert t("errors.cli.self.confirm_required", lang) in unconfirmed.output
    monkeypatch.setattr(selfcmd, "is_interactive", lambda: True)
    declined = run_cli(["--lang", lang, "self", "update"], input="n\n")
    assert declined.exit_code == 1 and t("cli.self.confirm", lang, version="0.3.0") in declined.output
    machine.live = True
    running = run_cli(["--lang", lang, "self", "update", "--yes"])
    assert running.exit_code == 1
    assert t("errors.cli.self.server_running", lang) in running.output
    assert t("cli.hint.cli.self.server_running", lang) in running.output
    assert machine.calls == [] and not HomePaths(orange_home).backups.exists()


def test_confirmed_by_prompt(feed: Path, monkeypatch) -> None:
    machine = Machine(monkeypatch)
    monkeypatch.setattr(selfcmd, "is_interactive", lambda: True)
    result = run_cli(["self", "update"], input="y\n")
    assert result.exit_code == 0, result.output
    assert len(machine.calls) == 2


@pytest.mark.parametrize("lang", LOCALES)
def test_failed_installer_keeps_the_old_version(feed: Path, orange_home: Path, lang: str, monkeypatch) -> None:
    machine = Machine(monkeypatch, installer_rc=3)
    result = run_cli(["--lang", lang, "self", "update", "--yes"])
    assert result.exit_code == 1
    (backup,) = HomePaths(orange_home).backups.iterdir()
    expected = t("cli.self.installer_failed", lang, code=3, current=__version__, path=str(backup))
    assert " ".join(expected.split()) in " ".join(result.output.split())
    assert len(machine.calls) == 1  # no migration
    assert len(machine.probes) == 1  # the environment was asked what it runs: still the old version
    assert read_status().current_version == __version__


@pytest.mark.parametrize("lang", LOCALES)
def test_installer_failing_after_the_switch_still_migrates(
    feed: Path, orange_home: Path, lang: str, monkeypatch
) -> None:
    """An installer (an older release's) that fails after it switched the environment, e.g. on the orange
    link: the new version is active, so this is no "unchanged", and the workspaces are migrated."""
    _install_record(orange_home, orange_version=__version__)
    machine = Machine(monkeypatch, installer_rc=1, fails_after_switch=True)
    result = run_cli(["--lang", lang, "self", "update", "--yes"])
    assert result.exit_code == 1  # the installer did report an error
    (backup,) = HomePaths(orange_home).backups.iterdir()
    flat = " ".join(result.output.split())
    incomplete = t("cli.self.installer_incomplete", lang, code=1, installed="0.3.0", path=str(backup))
    assert " ".join(incomplete.split()) in flat
    failed = t("cli.self.installer_failed", lang, code=1, current=__version__, path=str(backup))
    assert " ".join(failed.split()) not in flat
    assert len(machine.calls) == 2 and machine.calls[1][-2:] == ["migrate", "--all"]
    assert t("cli.self.updated", lang, old=__version__, new="0.3.0") in result.output
    # the stale record (still naming the old version) does not count as a mismatch
    assert " ".join(t("cli.self.version_differs", lang, installed=__version__, version="0.3.0").split()) not in flat
    status = read_status()
    assert status is not None and status.current_version == "0.3.0"


def test_installer_failing_after_the_switch_json(feed: Path, orange_home: Path, monkeypatch) -> None:
    Machine(monkeypatch, installer_rc=1, fails_after_switch=True)
    result = run_cli(["--json", "self", "update", "--yes", "--skip-workspace-backup"])
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["ok"] is False and data["installed_version"] == "0.3.0"
    assert data["installer"]["exit_code"] == 1 and data["installer"]["switched"] is True
    assert data["migrate"]["exit_code"] == 0


def test_an_unwritten_install_record_is_no_version_mismatch(feed: Path, orange_home: Path, monkeypatch) -> None:
    """install.sh only notes a record it could not write: what the environment runs decides."""
    _install_record(orange_home, orange_version=__version__)
    Machine(monkeypatch, writes_record=False)
    result = run_cli(["self", "update", "--yes"])
    assert result.exit_code == 0, result.output
    assert t("cli.self.version_differs", "en", installed=__version__, version="0.3.0") not in result.output
    assert t("cli.self.updated", "en", old=__version__, new="0.3.0") in result.output


def test_failed_migration_is_reported(feed: Path, orange_home: Path, monkeypatch) -> None:
    Machine(monkeypatch, migrate_rc=1)
    result = run_cli(["self", "update", "--yes"])
    assert result.exit_code == 1
    assert "orange migrate --all" in result.output and "0.3.0" in result.output


def test_tampered_installer_is_never_run(feed: Path, monkeypatch) -> None:
    machine = Machine(monkeypatch)
    (feed.parent / "v0.3.0" / "install.sh").write_bytes(b"#!/bin/sh\nrm -rf ~\n")
    result = run_cli(["--lang", "zh-CN", "self", "update", "--yes"])
    assert result.exit_code == 1
    assert t("errors.updates.installer_unverified", "zh-CN", version="0.3.0") in result.output
    assert machine.calls == []


@pytest.mark.parametrize("lang", LOCALES)
def test_a_release_file_that_cannot_be_downloaded(feed: Path, orange_home: Path, lang: str, monkeypatch) -> None:
    """The release list was read; the release's install.sh was not: say that, not "no release list"."""
    machine = Machine(monkeypatch)
    folder = feed.parent / "v0.3.0"
    (folder / "install.sh").unlink()  # SHA256SUMS still lists it
    result = run_cli(["--lang", lang, "self", "update", "--yes"])
    assert result.exit_code == 1
    flat = " ".join(result.output.split())
    expected = t("errors.updates.release_file_unavailable", lang, file="install.sh", version="0.3.0", source=str(folder))
    assert " ".join(expected.split()) in flat
    assert " ".join(t("cli.hint.updates.release_file_unavailable", lang).split()) in flat
    assert " ".join(t("errors.updates.feed_not_found", lang, feed=str(folder)).split()) not in flat
    assert " ".join(t("cli.hint.updates.feed_not_found", lang).split()) not in flat
    assert machine.calls == []
    data = json.loads(run_cli(["--json", "self", "update", "--yes", "--skip-workspace-backup"]).stdout)
    assert data["error"]["code"] == "updates.release_file_unavailable"
    assert data["error"]["details"] == {"version": "0.3.0", "file": "install.sh", "source": str(folder)}


def test_release_without_installer_files(feed: Path, monkeypatch) -> None:
    machine = Machine(monkeypatch)
    _write_feed(feed, [_release(feed.parent, "v0.5.0", installer=None)])
    result = run_cli(["self", "update", "--yes"])
    assert result.exit_code == 1
    assert "0.5.0" in result.output and machine.calls == []


def test_feed_error_during_update_shows_the_alternatives(orange_home: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    Machine(monkeypatch)
    result = run_cli(["--lang", "zh-CN", "self", "update", "--yes"])
    assert result.exit_code == 1
    assert t("cli.self.never_auto", "zh-CN") in result.output
    assert t("cli.self.manual.install_checkout", "zh-CN") in result.output.replace("\n", "")
    assert "sh packaging/install.sh --source . --force" in result.output
    assert t("cli.self.manual.checkout", "zh-CN") not in result.output  # said once, not twice
    data = json.loads(run_cli(["--json", "self", "update", "--yes"]).stdout)
    assert data["error"]["code"] == "updates.feed_not_found"
    assert data["manual"]["checkout_command"] == "sh packaging/install.sh --source . --force"


# ---------------------------------------------------------------------------------------------- self backup


@pytest.mark.parametrize("lang", LOCALES)
def test_self_backup(orange_home: Path, tmp_path: Path, lang: str, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(selfcmd, "server_live", lambda: False)
    (orange_home / "config.toml").write_text("[ui]\n", encoding="utf-8")
    result = run_cli(["--lang", lang, "self", "backup", "--skip-workspaces"])
    assert result.exit_code == 0, result.output
    (folder,) = HomePaths(orange_home).backups.iterdir()
    assert t("cli.self.backup.done", lang, path=str(folder)) in result.output.replace("\n", "")
    assert t("cli.self.backup.no_workspaces", lang) in result.output
    data = json.loads(run_cli(["--json", "self", "backup"]).stdout)
    assert data["reason"] == "manual" and data["home_files"] >= 1
    monkeypatch.setattr(selfcmd, "server_live", lambda: True)
    refused = run_cli(["--lang", lang, "self", "backup"])
    assert refused.exit_code == 1 and t("errors.cli.self.server_running", lang) in refused.output


# ---------------------------------------------------------------------------------------------- reminder


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., Any]:
    monkeypatch.setattr(selfcmd, "stderr_is_tty", lambda: True)
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)
    root = make_workspace(tmp_path / "ws")
    monkeypatch.chdir(root)

    def run(*args: str) -> Any:
        return run_cli([*args, "migrate", "--dry-run"])

    return run


def _status(**values: Any) -> None:
    write_status(UpdateStatus(**values))


@pytest.mark.parametrize("lang", LOCALES)
def test_reminder_after_a_command(terminal, lang: str) -> None:
    now = datetime.now(UTC)
    _status(channel="stable", checked_at=now, latest=Release(version="0.3.0", tag="v0.3.0"))
    text = t("cli.update.available", lang, version="0.3.0", current=__version__)
    first = terminal("--lang", lang)
    assert first.exit_code == 0, first.output
    assert " ".join(text.split()) in " ".join(first.output.split())
    second = terminal("--lang", lang)  # once a day
    assert " ".join(text.split()) not in " ".join(second.output.split())


def test_no_reminder_with_json_off_or_for_self(terminal, orange_home: Path, monkeypatch) -> None:
    now = datetime.now(UTC)
    _status(channel="stable", checked_at=now, latest=Release(version="0.3.0", tag="v0.3.0"))
    text = t("cli.update.available", "en", version="0.3.0", current=__version__)
    assert text not in run_cli(["--json", "migrate", "--dry-run"]).output
    (orange_home / "config.toml").write_text("[updates]\nremind = false\n", encoding="utf-8")
    assert text not in " ".join(terminal().output.split())


def test_check_hint_after_thirty_days(terminal, orange_home: Path) -> None:
    long_ago = datetime.now(UTC) - timedelta(days=40)
    record = orange_home / "runtime" / "install.toml"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f'schema_version = 1\ninstalled_at = "{long_ago.isoformat()}"\n', encoding="utf-8")
    result = terminal("--lang", "zh-CN")
    feed_text = t("cli.self.feed_local", "zh-CN")
    expected = t("cli.update.check_hint", "zh-CN", days=40, host=feed_text)
    assert " ".join(expected.split()) in " ".join(result.output.split())
    # shown at most weekly; never when the server checks by itself
    assert " ".join(expected.split()) not in " ".join(terminal("--lang", "zh-CN").output.split())
    status = read_status()
    assert status is not None and status.nudged_at is not None
    write_status(status.model_copy(update={"nudged_at": None}))
    (orange_home / "config.toml").write_text("[updates]\nauto_check = true\n", encoding="utf-8")
    assert " ".join(expected.split()) not in " ".join(terminal("--lang", "zh-CN").output.split())


def test_no_check_hint_in_demo_mode_with_a_remote_release_list(terminal, orange_home: Path, monkeypatch) -> None:
    """`orange self check` would be refused there; a found update is still reminded (a local file)."""
    long_ago = datetime.now(UTC) - timedelta(days=40)
    record = orange_home / "runtime" / "install.toml"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f'schema_version = 1\ninstalled_at = "{long_ago.isoformat()}"\n', encoding="utf-8")
    monkeypatch.setenv("ORANGE_RUNTIME", "demo")
    monkeypatch.setenv("ORANGE_UPDATE_FEED", "https://releases.example.invalid/orange.json")
    hint = t("cli.update.check_hint", "en", days=40, host="releases.example.invalid")
    assert " ".join(hint.split()) not in " ".join(terminal().output.split())
    status = read_status()
    assert status is None or status.nudged_at is None  # not recorded as shown
    _status(channel="stable", checked_at=datetime.now(UTC), latest=Release(version="0.3.0", tag="v0.3.0"))
    text = t("cli.update.available", "en", version="0.3.0", current=__version__)
    assert " ".join(text.split()) in " ".join(terminal().output.split())


def test_reminder_never_breaks_a_command(terminal, orange_home: Path) -> None:
    (orange_home / "cache").mkdir(parents=True, exist_ok=True)
    (orange_home / "cache" / "update-check.json").write_text("{broken", encoding="utf-8")
    (orange_home / "config.toml").write_text("[updates]\nchannel = 7\n", encoding="utf-8")
    assert terminal().exit_code == 0
