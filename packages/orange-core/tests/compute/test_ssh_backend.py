"""``ssh`` backend check against a fake ``ssh`` program on PATH (no network)."""

from __future__ import annotations

import os
import shlex
import stat
from pathlib import Path

import pytest
from orange_core.compute import (
    ExecutionNotAvailable,
    InvalidBackendConfig,
    RunSpec,
    SshBackend,
    build_ssh_argv,
    classify_ssh_failure,
)
from orange_core.compute import ssh as ssh_mod
from orange_core.compute.backend import RunHandle
from orange_core.compute.probe import PROBE_BEGIN, PROBE_END, PROBE_SCRIPT, parse_probe
from orange_core.config import ComputeBackendConfig

PROBE_OK = f"""Welcome to the lab GPU server!
{PROBE_BEGIN}
uname Linux x86_64
release 6.8.0-49-generic
python Python 3.12.7
nproc 64
meminfo MemTotal:       527938492 kB
memsize
gpu NVIDIA A100-SXM4-80GB, 81920 MiB, 550.54.15
gpu NVIDIA A100-SXM4-80GB, 81920 MiB, 550.54.15
{PROBE_END}
"""


class FakeSsh:
    """Writes ``<dir>/ssh``: records argv and stdin, prints canned output, exits with ``code``."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.dir = tmp_path / "fakebin"
        self.dir.mkdir()
        self.log = tmp_path / "ssh-log"
        self.log.mkdir()
        monkeypatch.setenv("PATH", f"{self.dir}{os.pathsep}{os.environ.get('PATH', '')}")
        monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")
        monkeypatch.setenv("ORANGE_SECRET_SHOULD_NOT_LEAK", "secret-value")

    def install(
        self, *, stdout: str = "", stderr: str = "", code: int = 0, sleep: float | None = None
    ) -> None:
        (self.log / "out.txt").write_text(stdout, encoding="utf-8")
        (self.log / "err.txt").write_text(stderr, encoding="utf-8")
        tail = f"exec sleep {sleep}\n" if sleep else ""
        script = f"""#!/bin/sh
printf '%s\\n' "$@" > "{self.log}/argv.txt"
env > "{self.log}/env.txt"
cat > "{self.log}/stdin.txt"
cat "{self.log}/out.txt"
cat "{self.log}/err.txt" >&2
{tail}exit {code}
"""
        path = self.dir / "ssh"
        path.write_text(script, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    @property
    def argv(self) -> list[str]:
        return (self.log / "argv.txt").read_text(encoding="utf-8").splitlines()

    @property
    def stdin(self) -> str:
        return (self.log / "stdin.txt").read_text(encoding="utf-8")

    @property
    def env(self) -> str:
        return (self.log / "env.txt").read_text(encoding="utf-8")


@pytest.fixture
def fake_ssh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeSsh:
    return FakeSsh(tmp_path, monkeypatch)


def backend(**values: object) -> SshBackend:
    cfg = ComputeBackendConfig.model_validate({"host": "gpu-box", **values})
    return SshBackend("gpu", cfg)


def test_successful_check_parses_the_probe(fake_ssh: FakeSsh, tmp_path: Path) -> None:
    key = tmp_path / "id_ed25519"
    key.write_text("not a real key", encoding="utf-8")
    fake_ssh.install(
        stdout=PROBE_OK, stderr="Warning: Permanently added 'gpu-box' to the list of known hosts.\n"
    )
    report = backend(user="alice", port=2222, identity_file=str(key), jump_host="alice@bastion:22").check()
    assert report.ok and report.reachable and report.code is None
    assert (report.os, report.arch, report.python, report.cpus) == ("Linux", "x86_64", "3.12.7", 64)
    assert report.memory_gb == pytest.approx(503.5, abs=0.1)
    assert [g.name for g in report.gpus] == ["NVIDIA A100-SXM4-80GB"] * 2
    assert report.gpus[0].memory_mb == 81920 and report.gpus[0].vendor == "nvidia"
    assert report.details["driver"] == "550.54.15" and report.details["target"] == "alice@gpu-box:2222"
    assert report.warnings == ["no_remote_workdir"]
    argv = fake_ssh.argv
    assert argv[:4] == ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    assert argv[argv.index("-p") + 1] == "2222"
    assert argv[argv.index("-i") + 1] == str(key) and "IdentitiesOnly=yes" in argv
    assert "-J" not in argv  # the hop would run without BatchMode / ConnectTimeout
    proxy = next(a for a in argv if a.startswith("ProxyCommand="))
    assert shlex.split(proxy.removeprefix("ProxyCommand="))[1:] == [
        "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-p", "22", "-l", "alice",
        "-W", "[%h]:%p", "--", "bastion",
    ]  # fmt: skip
    assert argv[argv.index("-l") + 1] == "alice"
    assert argv[-4:] == ["--", "gpu-box", "sh", "-s"]
    assert not any("StrictHostKeyChecking" in a for a in argv)
    assert fake_ssh.stdin == PROBE_SCRIPT
    # clean environment: the agent socket passes, Orange's secrets do not
    assert "SSH_AUTH_SOCK=/tmp/agent.sock" in fake_ssh.env
    assert "ORANGE_SECRET" not in fake_ssh.env and "secret-value" not in fake_ssh.env
    # ProxyCommand runs through $SHELL -c: the POSIX shell the quoting is written for
    assert "SHELL=/bin/sh" in fake_ssh.env.splitlines()


def test_jump_hops_get_batch_mode_and_timeouts_at_every_level() -> None:
    argv = build_ssh_argv(
        "/usr/bin/ssh", host="gpu", jump_host="me@a.example:2222,[fe80::1%en0]", connect_timeout=7
    )
    outer = shlex.split(argv[argv.index("-o", 4) + 1].removeprefix("ProxyCommand="))
    # the hop next to the server: through the second jump host, its own hop nested inside
    assert outer[:5] == ["/usr/bin/ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=7"]
    assert outer[-4:] == ["-W", "[%h]:%p", "--", "fe80::1%%en0"]  # literal % escaped for ssh
    inner_value = outer[outer.index("-o", 4) + 1]
    assert inner_value.startswith("ProxyCommand=")
    inner = shlex.split(inner_value.removeprefix("ProxyCommand="))
    # nested once more: its tokens and literal % are doubled for the outer ssh's expansion
    assert inner[1:] == [
        "-o", "BatchMode=yes", "-o", "ConnectTimeout=7", "-p", "2222", "-l", "me",
        "-W", "[%%h]:%%p", "--", "a.example",
    ]  # fmt: skip
    assert not any("StrictHostKeyChecking" in a for a in [*argv, *outer, *inner])


def test_check_time_limit_counts_every_hop() -> None:
    assert ssh_mod.check_time_limit(10) == 10 + ssh_mod.PROBE_GRACE_S
    assert ssh_mod.check_time_limit(10, "a,b") == 30 + ssh_mod.PROBE_GRACE_S
    assert ssh_mod.check_time_limit(500, "a,b,c,d") == ssh_mod.MAX_CHECK_SECONDS


@pytest.mark.parametrize(
    ("stderr", "code"),
    [
        (
            "No ED25519 host key is known for gpu-box and you have requested strict checking.\n"
            "Host key verification failed.\n",
            "compute.ssh_host_key_unknown",
        ),
        (
            "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
            "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
            "Host key verification failed.\n",
            "compute.ssh_host_key_changed",
        ),
        ("alice@gpu-box: Permission denied (publickey,password).\n", "compute.ssh_auth_failed"),
        ("ssh: connect to host gpu-box port 22: Operation timed out\n", "compute.ssh_timeout"),
        (
            "ssh: Could not resolve hostname gpu-box: nodename nor servname provided, or not known\n",
            "compute.ssh_dns_failed",
        ),
        ("ssh: Could not resolve hostname gpu-box: Name or service not known\n", "compute.ssh_dns_failed"),
        ("ssh: connect to host gpu-box port 22: Connection refused\n", "compute.ssh_connection_refused"),
        ("ssh: connect to host gpu-box port 22: No route to host\n", "compute.ssh_unreachable"),
        ("kex_exchange_identification: read: Connection reset by peer\n", "compute.ssh_failed"),
    ],
)
def test_failures_map_to_distinct_codes(fake_ssh: FakeSsh, stderr: str, code: str) -> None:
    fake_ssh.install(stderr=stderr, code=255)
    report = backend().check()
    assert not report.ok and not report.reachable
    assert report.code == code
    assert report.details["host"] == "gpu-box" and report.details["stderr"]


def test_timeout_of_the_whole_check(fake_ssh: FakeSsh, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ssh_mod, "PROBE_GRACE_S", 0.5)
    fake_ssh.install(sleep=10)
    report = backend(connect_timeout_s=1).check()
    assert report.code == "compute.ssh_timeout" and not report.reachable


def test_unreadable_probe_is_reachable_but_not_ok(fake_ssh: FakeSsh) -> None:
    fake_ssh.install(stdout="this is not the probe\n", code=0)
    report = backend().check()
    assert report.reachable and not report.ok and report.code == "compute.ssh_probe_failed"


def test_partial_probe_warns(fake_ssh: FakeSsh) -> None:
    fake_ssh.install(stdout=f"{PROBE_BEGIN}\nuname Linux aarch64\npython sh: python3: not found\n", code=0)
    report = backend(remote_workdir="/scratch/orange").check()
    assert report.ok and report.python is None and report.cpus is None
    assert report.warnings == ["probe_incomplete", "python3_missing"]


def test_missing_identity_file_and_missing_ssh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    report = backend(identity_file=str(tmp_path / "nope")).check()
    assert report.code == "compute.ssh_identity_missing"
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    report = backend().check()
    assert report.code == "compute.ssh_not_installed"


def test_execution_is_not_available(fake_ssh: FakeSsh) -> None:
    b = backend()
    info = b.describe()
    assert info.execution == "planned" and not info.capabilities.execute and info.capabilities.remote
    handle = RunHandle(backend_id="gpu", run_id="R0001")
    calls = [
        lambda: b.submit(RunSpec(argv=["python", "train.py"]), run_id="R0001"),
        lambda: b.status(handle),
        lambda: b.logs(handle),
        lambda: b.fetch(handle, Path("/tmp/x")),
        lambda: b.cancel(handle),
    ]
    for call in calls:
        with pytest.raises(ExecutionNotAvailable) as exc:
            call()
        assert exc.value.code == "compute.execution_not_available" and exc.value.http_status == 501
        assert exc.value.details["command"] == "orange run import"


@pytest.mark.parametrize(
    "values",
    [
        {"host": "-oProxyCommand=touch /tmp/pwned"},
        {"host": "gpu", "user": "-oProxyCommand=x"},
        {"host": "gpu", "jump_host": "-oProxyCommand=x"},
        {"host": "gpu", "identity_file": "-F/etc/passwd"},
        {"host": "gpu box"},
    ],
)
def test_argv_builder_refuses_option_injection(values: dict) -> None:
    with pytest.raises(InvalidBackendConfig):
        build_ssh_argv("ssh", **values)  # type: ignore[arg-type]


def test_ipv6_host_and_ssh_config_alias() -> None:
    argv = build_ssh_argv("ssh", host="[2001:db8::1]")
    assert argv[-3:] == ["2001:db8::1", "sh", "-s"]
    assert build_ssh_argv("ssh", host="labgpu")[-3] == "labgpu"


def test_classify_and_parse_are_defensive() -> None:
    assert classify_ssh_failure("") is ssh_mod.SshFailed
    huge = PROBE_BEGIN + "\n" + ("gpu " + "x" * 10_000 + "\n") * 500 + "nproc 99999999999\n"
    facts = parse_probe(huge)
    assert facts is not None and len(facts.gpus) <= 64 and facts.cpus is None
    assert all(len(g.name) <= 200 for g in facts.gpus)
    assert parse_probe("no marker") is None
    escaped = parse_probe(f"{PROBE_BEGIN}\nuname \x1b[31mLinux\x1b[0m x86_64\n")
    assert escaped is not None and escaped.os is not None and "\x1b" not in escaped.os
