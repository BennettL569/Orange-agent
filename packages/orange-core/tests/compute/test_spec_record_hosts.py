"""RunSpec validation, run.json provenance rules and the host / user / jump-host validators."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from orange_core.compute import (
    PROVENANCE_FIELDS,
    EnvLock,
    InvalidRunSpec,
    Provenance,
    Resources,
    RunRecord,
    RunSpec,
    check_relative_path,
    current_provenance,
    missing_provenance,
    normalize_sha256,
    parse_run_spec,
)
from orange_core.compute.record import Hardware
from orange_core.hosts import (
    HostValueError,
    is_loopback_host,
    parse_jump_hosts,
    validate_identity_file,
    validate_ssh_host,
    validate_ssh_user,
)
from pydantic import ValidationError

SHA = "a" * 64


# --- RunSpec ------------------------------------------------------------------------------------


def test_run_spec_full_example_round_trips() -> None:
    spec = RunSpec(
        argv=["uv", "run", "python", "train.py", "--lr", "3e-4"],
        cwd="code",
        env_lock=EnvLock(path="env/uv.lock", sha256=f"sha256:{SHA.upper()}"),
        inputs=["./configs/base.yaml"],
        workspace_inputs=["data/processed", "./data/MANIFEST.sha256"],
        outputs=["runs/R0003"],
        network_allowlist=["HuggingFace.co", "*.example.org"],
        resources=Resources(cpus=8, memory_gb=32, gpus=1, gpu_type="A100"),
        timeout_s=7200,
        labels={"seed": "1"},
    )
    assert (
        spec.env_lock is not None and spec.env_lock.sha256 == SHA and spec.env_lock.effective_kind() == "uv"
    )
    assert spec.inputs == ["configs/base.yaml"]
    assert spec.workspace_inputs == ["data/processed", "data/MANIFEST.sha256"]
    assert spec.network_allowlist == ["huggingface.co", "*.example.org"]
    assert RunSpec.model_validate_json(spec.model_dump_json()) == spec


@pytest.mark.parametrize(
    "bad",
    [
        {"argv": []},
        {"argv": [""]},
        {"argv": ["python", "a\x00b"]},
        {"argv": "python train.py"},  # a shell string, not a list
        {"argv": ["python"], "cwd": "/abs"},
        {"argv": ["python"], "cwd": "../up"},
        {"argv": ["python"], "cwd": "~/x"},
        {"argv": ["python"], "inputs": ["data/../../etc"]},
        {"argv": ["python"], "workspace_inputs": ["../outside"]},
        {"argv": ["python"], "workspace_inputs": ["/data"]},
        {"argv": ["python"], "workspace_inputs": ["."]},
        {"argv": ["python"], "workspace_inputs": [".orange/events"]},
        {"argv": ["python"], "workspace_inputs": ["./.orange-cache/state.db"]},
        {"argv": ["python"], "workspace_inputs": [".GIT/config"]},
        {"argv": ["python"], "outputs": ["C:\\out"]},
        {"argv": ["python"], "outputs": ["a\\b"]},
        {"argv": ["python"], "network_allowlist": ["https://x.org"]},
        {"argv": ["python"], "resources": {"gpus": -1}},
        {"argv": ["python"], "timeout_s": 0},
        {"argv": ["python"], "labels": {"bad key": "x"}},
        {"argv": ["python"], "env_lock": {"path": "env/uv.lock", "sha256": "nothex"}},
        {"argv": ["python"], "unknown": 1},
    ],
)
def test_run_spec_rejects(bad: dict) -> None:
    with pytest.raises(InvalidRunSpec) as exc:
        parse_run_spec(bad)
    assert exc.value.code == "compute.invalid_spec" and exc.value.details["errors"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [("a/./b", "a/b"), (".", "."), ("runs/R0001/", "runs/R0001"), ("x", "x")],
)
def test_relative_paths(value: str, expected: str) -> None:
    assert check_relative_path(value) == expected


def test_normalize_sha256() -> None:
    assert normalize_sha256("sha256:" + "B" * 64) == "b" * 64
    assert normalize_sha256(" " + "c" * 64 + " ") == "c" * 64
    with pytest.raises(ValueError):
        normalize_sha256("abc")


# --- run.json provenance ------------------------------------------------------------------------


def _complete() -> RunRecord:
    return RunRecord(
        run_id="R0001",
        experiment_id="E0001",
        started_at=datetime(2026, 11, 1, tzinfo=UTC),
        ended_at=datetime(2026, 11, 1, 1, tzinfo=UTC),
        exit_code=0,
        provenance=Provenance(
            git_commit="ABCDEF1",
            git_dirty=False,
            config_sha256=SHA,
            env_lock_sha256=SHA,
            data_manifest_sha256=SHA,
            seeds={"seed": 1},
            hardware=Hardware(cpus=8),
        ),
    )


def test_complete_record() -> None:
    rec = _complete().with_provenance_status()
    assert rec.provenance_status == "complete" and rec.missing_provenance == []


@pytest.mark.parametrize("hardware", [Hardware(), Hardware(hostname="gpu-box"), Hardware(python="3.12")])
def test_hardware_without_facts_is_missing(hardware: Hardware) -> None:
    base = _complete()
    rec = base.model_copy(
        update={"provenance": base.provenance.model_copy(update={"hardware": hardware})}
    ).with_provenance_status()
    assert rec.provenance_status == "partial" and rec.missing_provenance == ["hardware"]
    assert rec.provenance.git_commit == "abcdef1"


def test_partial_record_lists_missing_fields_in_order() -> None:
    rec = RunRecord(run_id="R0001", experiment_id="E0001").with_provenance_status()
    assert rec.provenance_status == "partial"
    assert rec.missing_provenance == list(PROVENANCE_FIELDS)
    dirty = _complete()
    dirty = dirty.model_copy(update={"provenance": dirty.provenance.model_copy(update={"git_dirty": True})})
    assert missing_provenance(dirty) == ["git_dirty"]  # dirty without the diff hash
    fixed = dirty.model_copy(
        update={"provenance": dirty.provenance.model_copy(update={"git_dirty_sha256": SHA})}
    )
    assert missing_provenance(fixed) == []


def test_record_rejects_bad_hashes_and_commits() -> None:
    with pytest.raises(ValidationError):
        Provenance(config_sha256="xyz")
    with pytest.raises(ValidationError):
        Provenance(git_commit="not-a-commit")


def test_contract_hash_is_kept_but_not_required() -> None:
    base = _complete()
    assert base.provenance.contract_sha256 is None
    assert base.with_provenance_status().provenance_status == "complete"
    with_contract = base.model_copy(
        update={"provenance": base.provenance.model_copy(update={"contract_sha256": SHA})}
    ).with_provenance_status()
    assert with_contract.provenance.contract_sha256 == SHA
    assert with_contract.provenance_status == "complete" and with_contract.missing_provenance == []
    with pytest.raises(ValidationError):
        Provenance(contract_sha256="not-a-hash")


@pytest.mark.parametrize(
    ("status", "missing", "expected"),
    [
        ("partial", ["contract_sha256"], ("complete", [])),
        ("partial", ["contract_sha256", "git_commit"], ("partial", ["git_commit"])),
        ("partial", [], ("partial", [])),
        ("complete", [], ("complete", [])),
    ],
)
def test_current_provenance(status: str, missing: list[str], expected: tuple[str, list[str]]) -> None:
    assert current_provenance(status, missing) == expected  # type: ignore[arg-type]


# --- hosts --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    [
        "gpu-box",
        "gpu.lab.example.org",
        "my_alias",
        "10.0.0.5",
        "::1",
        "[fe80::1]",
        "2001:db8::1",
        "host.",
        "fe80::1%eth0",
        "[fe80::1%en0.5]",
    ],
)
def test_valid_hosts(host: str) -> None:
    assert validate_ssh_host(host) == host.strip("[]")


@pytest.mark.parametrize(
    ("host", "reason"),
    [
        ("", "empty"),
        ("-oProxyCommand=evil", "leading_dash"),
        ("gpu box", "whitespace"),
        ("gpu\tbox", "control_character"),
        ("gpu\nbox", "control_character"),
        ("me@gpu", "user_in_host"),
        ("gpu;rm", "invalid"),
        ("$(id)", "invalid"),
        ("[notipv6]", "invalid"),
        ("a" * 300, "too_long"),
        # shell metacharacters in an IPv6 zone id (OpenSSH < 9.6 passes them to sh -c)
        ("fe80::1%h;id", "invalid"),
        ("fe80::1%$(id)", "invalid"),
        ("[fe80::1%`id`]", "invalid"),
        ("fe80::1%", "invalid"),
    ],
)
def test_invalid_hosts(host: str, reason: str) -> None:
    with pytest.raises(HostValueError) as exc:
        validate_ssh_host(host)
    assert exc.value.reason == reason


@pytest.mark.parametrize("user", ["alice", "a.b-c_d", "DOMAIN$", "alice@corp.example", "PC01$"])
def test_valid_users(user: str) -> None:
    assert validate_ssh_user(user) == user


@pytest.mark.parametrize(
    "user", ["", "-l", "a b", "a\x00", "a;b", "x" * 80, "a$IFS", "$(id)", "$USER", "a$b$", "a`id`"]
)
def test_invalid_users(user: str) -> None:
    with pytest.raises(HostValueError):
        validate_ssh_user(user)


def test_jump_hosts() -> None:
    assert parse_jump_hosts("bastion") == [(None, "bastion", None)]
    assert parse_jump_hosts("me@bastion.example.org:2222,gw") == [
        ("me", "bastion.example.org", 2222),
        (None, "gw", None),
    ]
    assert parse_jump_hosts("[2001:db8::1]:22") == [(None, "2001:db8::1", 22)]
    for bad in (
        "-J",
        "a b",
        "host:99999",
        "a,,b",
        "x@-y",
        "a,b,c,d,e",
        "bad;host",
        "a$IFS@bastion",
        "PC$@bastion",
        "[fe80::1%h$(touch${IFS}/tmp/x)]:22",
        "[fe80::1%h;id]",
    ):
        with pytest.raises(HostValueError):
            parse_jump_hosts(bad)


def test_identity_file_is_a_path_never_a_key() -> None:
    assert validate_identity_file("~/.ssh/id_ed25519") == "~/.ssh/id_ed25519"
    with pytest.raises(HostValueError) as exc:
        validate_identity_file("-----BEGIN OPENSSH PRIVATE KEY-----\nabc")
    assert exc.value.reason == "key_material"
    with pytest.raises(HostValueError):
        validate_identity_file("-i")


@pytest.mark.parametrize(
    ("host", "loopback"),
    [
        ("localhost", True),
        ("127.0.0.1", True),
        ("127.1.2.3", True),
        ("::1", True),
        ("[::1]", True),
        ("10.0.0.5", False),
        ("192.168.1.2", False),
        ("gpu-box", False),
        ("gpu.local", False),
        ("api.deepseek.com", False),
        (None, False),
    ],
)
def test_loopback(host: str | None, loopback: bool) -> None:
    assert is_loopback_host(host) is loopback
