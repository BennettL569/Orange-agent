"""ComponentManager: install steps, environments, records, states, refusals, cancel, remove (plan §5.16).

Every test uses the fake runner of ``orange_core.components.testing``: no ``uv``/``docker`` runs and
nothing is downloaded; the self-test runs the real runner script with its fake backend.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest
from orange_core.components import (
    ComponentManager,
    DiskSpaceLow,
    DockerUnavailable,
    InstallRunning,
    LicenseNotAccepted,
    NotInstalled,
    UnknownComponent,
    UnsupportedPlatform,
    UvMissing,
)
from orange_core.components.definitions import EXCLUDE_NEWER
from orange_core.components.env import OFFLINE_ENV, PRIVACY_ENV
from orange_core.components.locks import fingerprint, lock_path
from orange_core.components.model import InstallState
from orange_core.components.testing import FAKE_UV, FakeRunner, fake_manager, write_install_record
from orange_core.config import AppConfig, MirrorsSection


def _record(manager: ComponentManager, cid: str) -> dict[str, Any]:
    return json.loads(manager.record_path(cid).read_text(encoding="utf-8"))


# --- listing ---------------------------------------------------------------------------------------
def test_list_shows_every_component_not_installed(manager: ComponentManager) -> None:
    views = {v.id: v for v in manager.list()}
    assert list(views) == ["qwen3-embedding", "qwen3-reranker", "mineru", "grobid", "texlive"]
    assert all(v.state == "not_installed" for v in views.values())
    assert views["mineru"].license_review is True
    assert views["qwen3-embedding"].model_ids == ["local:qwen3-embedding-0.6b"]
    assert views["qwen3-embedding"].download_sources["packages"] == "https://pypi.org/simple"
    assert "huggingface.co" in views["qwen3-embedding"].download_sources["models"]
    assert views["grobid"].download_sources["image"].startswith("docker.io/grobid/grobid:0.9.1-crf@sha256:")
    assert views["qwen3-embedding"].isolation == "env_only"  # the fake manager runs without a sandbox
    assert views["grobid"].isolation is None


def test_unsupported_platform_and_missing_docker_are_unavailable(orange_home: Path) -> None:
    mgr = fake_manager(orange_home, platform="win32-x86_64", docker=None)
    views = {v.id: v for v in mgr.list()}
    assert views["qwen3-embedding"].state == "unavailable"
    assert views["qwen3-embedding"].unavailable_reason == "platform"
    with pytest.raises(UnsupportedPlatform) as exc:
        mgr.install("qwen3-embedding")
    assert exc.value.details == {"component": "qwen3-embedding", "platform": "win32-x86_64"}
    mgr = fake_manager(orange_home, docker=None)  # ORANGE_DOCKER=off in tests: not found
    assert mgr.status("grobid").state == "unavailable"
    assert mgr.status("grobid").unavailable_reason == "docker"
    with pytest.raises(DockerUnavailable) as exc2:
        mgr.install("grobid")
    assert exc2.value.details["reason"] == "not_found"


def test_unknown_component(manager: ComponentManager) -> None:
    with pytest.raises(UnknownComponent) as exc:
        manager.status("nope")
    assert exc.value.details["component"] == "nope" and "mineru" in exc.value.details["known"]


# --- uv install --------------------------------------------------------------------------------------
def test_uv_install_runs_the_pinned_steps(manager: ComponentManager, runner: FakeRunner) -> None:
    view = manager.install("qwen3-embedding", background=False)
    assert view.state == "installed", view.error
    kinds = runner.kinds()
    assert kinds[:2] == ["uv-venv", "python-version"]
    assert kinds.index("uv-sync") < kinds.index("runner-download") < kinds.index("runner-selftest")
    cdir = manager.component_dir("qwen3-embedding")
    venv = runner.find("uv-venv").argv
    assert venv == [FAKE_UV, "venv", "--managed-python", "--python", "3.12", str(cdir / "env")]
    sync = runner.find("uv-sync").argv
    spec = manager.spec("qwen3-embedding")
    assert sync == [
        FAKE_UV,
        "pip",
        "sync",
        "--python",
        str(cdir / "env" / "bin" / "python"),
        "--require-hashes",
        str(lock_path(spec)),
    ]
    download = runner.find("runner-download").argv
    assert download[0] == str(cdir / "env" / "bin" / "python") and download[1:4] == ["-I", "-X", "utf8"]
    assert json.loads(download[download.index("--spec") + 1]) == {
        "name": "Qwen3-Embedding-0.6B",
        "source": "huggingface",
        "repo": "Qwen/Qwen3-Embedding-0.6B",
        "revision": "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3",
        "files": sorted(spec.models[0].verify_sha256),  # only the pinned files are fetched
    }
    record = _record(manager, "qwen3-embedding")
    assert record["schema_version"] == 1 and record["id"] == "qwen3-embedding"
    assert record["fingerprint"] == fingerprint(spec)
    assert record["python"] == "3.12.9" and record["uv_version"] == "0.9.9"
    assert record["packages"]["torch"] == "2.15.0"
    assert record["lock_sha256"] and record["license_accepted"] is None
    [model] = record["models"]
    assert (
        model["source"] == "huggingface" and model["revision"] == "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
    )
    assert model["files"]["model.safetensors"]["sha256"] == spec.models[0].verify_sha256["model.safetensors"]
    assert "config.json" in model["files"] and "1_Pooling/config.json" in model["files"]
    assert not [f for f in model["files"] if f.startswith(".")]  # download bookkeeping is not recorded
    assert not manager.state_path("qwen3-embedding").exists()
    log = manager.log_path("qwen3-embedding").read_text(encoding="utf-8")
    assert "step 1/6: prepare" in log and "installed" in log
    status = manager.status("qwen3-embedding")
    assert status.state == "installed" and status.record is not None and status.disk_bytes
    assert manager.is_installed("qwen3-embedding")


def test_install_environment_has_mirrors_and_privacy_switches_but_no_secrets(
    orange_home: Path, runner: FakeRunner, defs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORANGE_SECRET_OPENAI", "sk-test-secret-value")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-another-secret")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    monkeypatch.setenv("ORANGE_LOCALE", "zh-CN")
    config = AppConfig(
        mirrors=MirrorsSection(
            pypi_index="https://mirrors.example.cn/pypi/simple",
            hf_endpoint="https://hf-mirror.example.cn",
            model_source="modelscope",
        )
    )
    mgr = fake_manager(orange_home, runner=runner, definitions=defs, app_config=lambda: config)
    view = mgr.status("qwen3-embedding")
    assert view.download_sources["packages"] == "https://mirrors.example.cn/pypi/simple"
    assert view.download_sources["models"] == "https://modelscope.cn"
    assert mgr.install("qwen3-embedding", background=False).state == "installed"
    for kind in ("uv-venv", "uv-sync", "runner-download"):
        env = runner.find(kind).env
        assert env["UV_DEFAULT_INDEX"] == "https://mirrors.example.cn/pypi/simple"
        assert env["HF_ENDPOINT"] == "https://hf-mirror.example.cn"
        assert env["HTTPS_PROXY"] == "http://proxy.example:3128"
        assert env["UV_EXCLUDE_NEWER"] == EXCLUDE_NEWER
        for key, value in PRIVACY_ENV.items():
            assert env[key] == value
        assert not [k for k in env if k.startswith("ORANGE_")], env
        assert "OPENAI_API_KEY" not in env
        assert all("secret" not in v for v in env.values())
        assert env["HF_HOME"].startswith(str(mgr.component_dir("qwen3-embedding")))
    download = runner.find("runner-download").argv
    assert json.loads(download[download.index("--spec") + 1])["source"] == "modelscope"
    record = _record(mgr, "qwen3-embedding")
    assert record["mirrors"]["pypi_index"] == "https://mirrors.example.cn/pypi/simple"
    assert record["mirrors"]["model_source"] == "modelscope"
    assert record["models"][0]["source"] == "modelscope"


def test_runtime_environment_is_offline_and_proxy_free(manager: ComponentManager, monkeypatch: Any) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    monkeypatch.setenv("ORANGE_SECRET_X", "secret")
    env = manager.runtime_env(manager.spec("qwen3-embedding"))
    for key, value in OFFLINE_ENV.items():
        assert env[key] == value
    assert "HTTPS_PROXY" not in env and "https_proxy" not in env
    assert not [k for k in env if k.startswith("ORANGE_SECRET")]
    assert env["ORANGE_COMPONENT_DEVICE"] == "auto"


def test_selftest_runs_offline(manager: ComponentManager, runner: FakeRunner) -> None:
    manager.install("qwen3-embedding", background=False)
    call = runner.find("runner-selftest")
    assert call.env["HF_HUB_OFFLINE"] == "1" and call.env["NO_PROXY"] == "*"
    assert "--backend" in call.argv and call.argv[call.argv.index("--backend") + 1] == "fake"


def test_huggingface_failure_falls_back_to_modelscope(manager: ComponentManager, runner: FakeRunner) -> None:
    sources: list[str] = []
    original = runner.run

    def flaky(argv: list[str], **kw: Any) -> int:
        if runner.classify(argv) == "runner-download":
            source = json.loads(argv[argv.index("--spec") + 1])["source"]
            sources.append(source)
            if source == "huggingface":
                return 1
        return original(argv, **kw)

    runner.run = flaky  # type: ignore[method-assign]
    assert manager.install("qwen3-reranker", background=False).state == "installed"
    assert sources == ["huggingface", "modelscope"]
    assert _record(manager, "qwen3-reranker")["models"][0]["source"] == "modelscope"


def test_model_hash_mismatch_fails_without_a_record(manager: ComponentManager, runner: FakeRunner) -> None:
    runner.model_files["Qwen3-Embedding-0.6B"]["model.safetensors"] = b"tampered"
    view = manager.install("qwen3-embedding", background=False)
    assert view.state == "failed"
    assert view.error is not None and view.error.code == "components.model_hash_mismatch"
    assert view.error.details["file"] == "model.safetensors" and view.error.details["got"] != "missing"
    assert not manager.record_path("qwen3-embedding").exists()
    assert [k for k in runner.kinds() if k == "runner-download"] == [
        "runner-download"
    ] * 2  # HF, then ModelScope


def test_a_modified_config_file_fails_the_install(manager: ComponentManager, runner: FakeRunner) -> None:
    # a mirror serving another pooling setting: the self-test would still pass, the pins do not
    runner.model_files["Qwen3-Embedding-0.6B"]["1_Pooling/config.json"] = b'{"pooling_mode_mean_tokens": true}'
    view = manager.install("qwen3-embedding", background=False)
    assert view.state == "failed" and view.error is not None
    assert view.error.code == "components.model_hash_mismatch"
    assert view.error.details["file"] == "1_Pooling/config.json"
    assert not manager.record_path("qwen3-embedding").exists()


def test_an_unpinned_file_fails_the_install(manager: ComponentManager, runner: FakeRunner) -> None:
    runner.model_files["Qwen3-Embedding-0.6B"]["added_tokens.json"] = b'{"<x>": 1}'
    view = manager.install("qwen3-embedding", background=False)
    assert view.state == "failed" and view.error is not None
    assert view.error.code == "components.model_hash_mismatch"
    assert view.error.details["file"] == "added_tokens.json" and view.error.details["got"] == "unexpected"
    # a later download that brings only the pinned files succeeds: the stale extra file is removed first
    del runner.model_files["Qwen3-Embedding-0.6B"]["added_tokens.json"]
    assert manager.install("qwen3-embedding", background=False).state == "installed"
    mdir = manager.component_dir("qwen3-embedding") / "models" / "Qwen3-Embedding-0.6B"
    assert not (mdir / "added_tokens.json").exists()


def test_models_are_kept_across_a_reinstall(manager: ComponentManager, runner: FakeRunner) -> None:
    assert manager.install("qwen3-embedding", background=False).state == "installed"
    runner.calls.clear()
    assert manager.install("qwen3-embedding", background=False).state == "installed"
    assert "runner-download" not in runner.kinds()  # intact files are not downloaded again
    assert "uv-venv" in runner.kinds()  # the environment is rebuilt


def test_failed_step_leaves_no_record_and_reports_step_and_log(
    manager: ComponentManager, runner: FakeRunner
) -> None:
    runner.exit_codes["uv-sync"] = 2
    view = manager.install("qwen3-reranker", background=False)
    assert view.state == "failed"
    assert view.error is not None and view.error.code == "components.install_failed"
    assert view.error.details["step"] == "packages" and view.error.details["exit_code"] == 2
    assert not manager.record_path("qwen3-reranker").exists()
    state = InstallState.model_validate_json(manager.state_path("qwen3-reranker").read_text(encoding="utf-8"))
    assert state.state == "failed" and state.step == "packages"
    status = manager.status("qwen3-reranker")
    assert any("fake uv-sync failed" in line for line in status.log_tail)
    assert status.log_path and status.log_path.endswith("install.log")
    # the next attempt starts over and succeeds
    runner.exit_codes.clear()
    assert manager.install("qwen3-reranker", background=False).state == "installed"
    assert not manager.state_path("qwen3-reranker").exists()


def test_selftest_failure_fails_the_verify_step(manager: ComponentManager, runner: FakeRunner) -> None:
    runner.exit_codes["runner-selftest"] = 1
    view = manager.install("qwen3-embedding", background=False)
    assert view.state == "failed"
    assert view.error is not None and view.error.details["step"] == "verify"


def test_install_log_is_redacted(manager: ComponentManager, runner: FakeRunner, tmp_path: Path) -> None:
    from orange_core.components.commands import SubprocessRunner

    log = tmp_path / "install.log"
    code = SubprocessRunner().run(
        [
            "/bin/sh",
            "-c",
            "echo 'proxy https://user:hunter2@proxy.example:3128'; "
            "printf 'progress 10%%\\rprogress 100%%\\r\\n'; echo done",
        ],
        env={"PATH": "/usr/bin:/bin"},
        log_path=log,
        timeout=30,
    )
    text = log.read_text(encoding="utf-8")
    assert code == 0
    assert "hunter2" not in text and "https://[REDACTED]@proxy.example:3128" in text
    assert "progress 100%" in text and "progress 10%" not in text
    assert text.rstrip().endswith("done")


# --- refusals ---------------------------------------------------------------------------------------
def test_licence_must_be_accepted_for_mineru(manager: ComponentManager, runner: FakeRunner) -> None:
    with pytest.raises(LicenseNotAccepted) as exc:
        manager.install("mineru")
    assert exc.value.details == {
        "component": "mineru",
        "license": "LicenseRef-MinerU-Open-Source-License",
        "license_url": "https://github.com/opendatalab/MinerU/blob/master/LICENSE.md",
    }
    assert runner.calls == []
    view = manager.install("mineru", accept_license=True, background=False)
    assert view.state == "installed", view.error
    record = _record(manager, "mineru")
    assert record["license_accepted"]["license"] == "LicenseRef-MinerU-Open-Source-License"
    assert record["license_accepted"]["at"]
    tool = runner.find("mineru-models").argv
    assert tool[0].endswith("env/bin/mineru-kit") and tool[1:] == ["models", "download", "--tier", "basic"]
    [model] = record["models"]
    assert model["source"] == "mineru"
    files = model["files"]
    assert files["home/models/layout.bin"]["sha256"]  # ≥ 1 MiB: hashed
    assert files["home/models/config.json"]["sha256"] is None


def test_mineru_model_source_follows_the_mirror_setting(orange_home: Path, runner: FakeRunner) -> None:
    config = AppConfig(mirrors=MirrorsSection(model_source="modelscope"))
    mgr = fake_manager(orange_home, runner=runner, app_config=lambda: config)
    mgr.install("mineru", accept_license=True, background=False)
    assert runner.find("mineru-models").env["MINERU_MODEL_SOURCE"] == "modelscope"


def test_disk_space_refusal(orange_home: Path) -> None:
    mgr = fake_manager(orange_home, disk_free=100 * 1024 * 1024)
    with pytest.raises(DiskSpaceLow) as exc:
        mgr.install("qwen3-embedding")
    assert exc.value.details["needed_mb"] == 3450 and exc.value.details["free_mb"] == 100


def test_uv_missing(orange_home: Path) -> None:
    mgr = fake_manager(orange_home, uv=None, which=lambda _name: None)
    with pytest.raises(UvMissing):
        mgr.install("qwen3-embedding")


def test_one_install_at_a_time_and_cancel(manager: ComponentManager, runner: FakeRunner) -> None:
    runner.block = "uv-sync"
    view = manager.install("qwen3-embedding")
    assert view.state == "installing"
    assert runner.started.wait(10)
    status = manager.status("qwen3-embedding")
    assert status.state == "installing" and status.progress is not None
    assert status.progress.step == "packages" and status.progress.total == 6
    with pytest.raises(InstallRunning) as exc:
        manager.install("qwen3-reranker")
    assert exc.value.details["running"] == "qwen3-embedding"
    with pytest.raises(InstallRunning):
        manager.remove("qwen3-embedding")
    assert not manager.is_installed("qwen3-embedding")
    view = manager.cancel("qwen3-embedding")
    assert view.state == "failed"
    assert view.error is not None and view.error.code == "components.install_cancelled"
    assert not manager.record_path("qwen3-embedding").exists()


def test_cancel_kills_a_running_selftest(manager: ComponentManager, runner: FakeRunner) -> None:
    killed = threading.Event()
    original = runner.capture

    def slow_selftest(argv: list[str], **kw: Any) -> tuple[int, str, str]:
        if runner.classify(argv) == "runner-selftest":
            on_start = kw.get("on_start")

            class Handle:
                def kill(self) -> None:
                    killed.set()

            assert on_start is not None, "the self-test must be cancellable"
            on_start(Handle())
            runner.started.set()
            killed.wait(10)
            return -9, "", "killed"
        return original(argv, **kw)

    runner.capture = slow_selftest  # type: ignore[method-assign]
    manager.install("qwen3-embedding")
    assert runner.started.wait(10)
    view = manager.cancel("qwen3-embedding")
    assert killed.is_set()
    assert view.error is not None and view.error.code == "components.install_cancelled"


def test_interrupted_install_is_reported_after_a_restart(orange_home: Path, defs: dict[str, Any]) -> None:
    mgr = fake_manager(orange_home, definitions=defs)
    state = mgr.state_path("qwen3-embedding")
    state.parent.mkdir(parents=True)
    state.write_text(
        InstallState(
            state="installing",
            step="models",
            started_at="2026-12-01T10:00:00Z",
            updated_at="2026-12-01T10:05:00Z",
            pid=99999,
        ).model_dump_json(),
        encoding="utf-8",
    )
    view = mgr.status("qwen3-embedding")
    assert view.state == "failed"
    assert view.error is not None and view.error.code == "components.install_interrupted"
    assert view.error.details == {"component": "qwen3-embedding", "step": "models"}


def test_outdated_record_is_still_usable(manager: ComponentManager) -> None:
    write_install_record(manager, "qwen3-embedding", fingerprint="0" * 64)
    view = manager.status("qwen3-embedding")
    assert view.state == "outdated"
    assert manager.is_installed("qwen3-embedding")
    manager.require_installed("qwen3-embedding")


def test_require_installed_names_the_install_command(manager: ComponentManager) -> None:
    with pytest.raises(NotInstalled) as exc:
        manager.require_installed("qwen3-reranker", model="local:qwen3-reranker-0.6b")
    assert exc.value.details == {"component": "qwen3-reranker", "model": "local:qwen3-reranker-0.6b"}
    assert "orange component install qwen3-reranker" in exc.value.message


# --- remove -----------------------------------------------------------------------------------------
def test_remove_is_idempotent(manager: ComponentManager) -> None:
    manager.remove("qwen3-embedding")  # never installed: no error
    write_install_record(manager, "qwen3-embedding")
    assert manager.component_dir("qwen3-embedding").exists()
    manager.remove("qwen3-embedding")
    assert not manager.component_dir("qwen3-embedding").exists()
    assert manager.status("qwen3-embedding").state == "not_installed"
    manager.remove("qwen3-embedding")


def test_remove_is_refused_while_another_process_installs(
    orange_home: Path, runner: FakeRunner, defs: dict[str, Any]
) -> None:
    """Two managers on one home stand for two Orange processes (a second server)."""
    installer = fake_manager(orange_home, runner=runner, definitions=defs)
    other = fake_manager(orange_home, runner=FakeRunner(), definitions=defs)
    runner.block = "uv-sync"
    installer.install("qwen3-embedding")
    try:
        assert runner.started.wait(10)
        assert other.status("qwen3-embedding").state == "installing"
        with pytest.raises(InstallRunning):
            other.install("qwen3-embedding")
        with pytest.raises(InstallRunning) as exc:
            other.remove("qwen3-embedding")
        assert exc.value.details == {"component": "qwen3-embedding", "running": "qwen3-embedding"}
        cdir = other.component_dir("qwen3-embedding")
        assert (cdir / "logs" / "install.log").is_file() and other.state_path("qwen3-embedding").is_file()
    finally:
        installer.cancel("qwen3-embedding")
    # the installation has ended: removing works and takes everything
    other.remove("qwen3-embedding")
    assert not other.component_dir("qwen3-embedding").exists()
    assert installer.status("qwen3-embedding").state == "not_installed"


def test_no_install_starts_while_a_removal_holds_the_lock(
    manager: ComponentManager, runner: FakeRunner, orange_home: Path, defs: dict[str, Any]
) -> None:
    write_install_record(manager, "qwen3-embedding")
    other = fake_manager(orange_home, runner=FakeRunner(), definitions=defs)
    seen: list[str] = []

    def hook() -> None:  # runs inside remove(), while the lock is held
        with pytest.raises(InstallRunning):
            other.install("qwen3-embedding")
        seen.append("refused")

    manager.add_stop_hook("qwen3-embedding", hook)
    manager.remove("qwen3-embedding")
    assert seen == ["refused"] and not manager.component_dir("qwen3-embedding").exists()


# --- docker components ------------------------------------------------------------------------------
def test_docker_install_pulls_the_pinned_image(manager: ComponentManager, runner: FakeRunner) -> None:
    view = manager.install("grobid", background=False)
    assert view.state == "installed", view.error
    spec = manager.spec("grobid")
    assert spec.docker is not None
    reference = f"grobid/grobid:0.9.1-crf@{spec.docker.digest}"
    pull = runner.find("docker-pull")
    assert pull.argv[1:] == ["pull", reference]
    assert "ORANGE_SECRET_X" not in pull.env
    record = _record(manager, "grobid")
    assert record["docker"]["image"] == reference and record["docker"]["digest"] == runner.digest
    manager.remove("grobid")
    assert runner.find("docker-image-rm").argv[-1] == reference
    assert reference not in runner.images
    assert manager.status("grobid").state == "not_installed"


def test_texlive_install_and_check(manager: ComponentManager, runner: FakeRunner) -> None:
    from orange_core.components.definitions import TEX_DOCKER_DIGEST

    reference = f"texlive/texlive:TL2025-historic@{TEX_DOCKER_DIGEST}"  # pinned by digest
    assert manager.install("texlive", background=False).state == "installed"
    assert runner.find("docker-pull").argv[-1] == reference
    result = manager.check("texlive")
    assert result["ok"] is True and result["details"]["image"] == reference
    runner.images.clear()
    assert manager.check("texlive")["ok"] is False


def test_docker_daemon_down_refuses_install(manager: ComponentManager, runner: FakeRunner) -> None:
    runner.exit_codes["docker-version"] = 1
    with pytest.raises(DockerUnavailable) as exc:
        manager.install("texlive")
    assert exc.value.details["reason"] == "daemon"


# --- check ------------------------------------------------------------------------------------------
def test_check_runs_the_selftest(manager: ComponentManager) -> None:
    write_install_record(manager, "qwen3-embedding")
    result = manager.check("qwen3-embedding")
    assert result["ok"] is True, result
    assert result["details"]["dimensions"] == 1024
    write_install_record(manager, "qwen3-reranker")
    assert manager.check("qwen3-reranker")["ok"] is True
    with pytest.raises(NotInstalled):
        manager.check("mineru")


# --- isolation --------------------------------------------------------------------------------------
def test_workers_and_selftests_run_in_the_network_sandbox(orange_home: Path, monkeypatch: Any) -> None:
    from orange_core.components import manager as manager_module

    monkeypatch.setattr(
        manager_module, "network_sandbox_prefix", lambda: ["/usr/bin/sandbox-exec", "-p", "P"]
    )
    mgr = fake_manager(orange_home, sandbox=True)
    spec = mgr.spec("qwen3-embedding")
    assert mgr.status("qwen3-embedding").isolation == "sandbox"
    assert mgr.runner_argv(spec, "serve")[:3] == ["/usr/bin/sandbox-exec", "-p", "P"]
    assert mgr.runner_argv(spec, "selftest")[0] == "/usr/bin/sandbox-exec"
    assert mgr.runner_argv(spec, "download")[0].endswith("env/bin/python")  # downloads need the network
    monkeypatch.setattr(manager_module, "network_sandbox_prefix", lambda: [])
    assert mgr.status("qwen3-embedding").isolation == "env_only"


def test_sandbox_profile_denies_outbound_network() -> None:
    from orange_core.components.env import SANDBOX_PROFILE, network_sandbox_prefix

    assert "deny network-outbound" in SANDBOX_PROFILE
    prefix = network_sandbox_prefix()
    assert prefix == [] or prefix[0].endswith(("sandbox-exec", "unshare"))


def test_device_setting_reaches_the_worker(orange_home: Path) -> None:
    from orange_core.config import ComponentsSection

    config = AppConfig(components=ComponentsSection(device="cpu", worker_idle_s=60))
    mgr = fake_manager(orange_home, app_config=lambda: config)
    spec = mgr.spec("qwen3-embedding")
    argv = mgr.runner_argv(spec, "serve")
    assert argv[argv.index("--device") + 1] == "cpu"
    assert mgr.runtime_env(spec)["ORANGE_COMPONENT_DEVICE"] == "cpu"
    # MinerU does not read Orange's switch: it gets its own (MINERU_DEVICE_MODE & co.)
    mineru = mgr.spec("mineru")
    env = mgr.runtime_env(mineru)
    assert env["MINERU_DEVICE_MODE"] == "cpu" and env["MINERU_TABLE_DEVICE"] == "cpu"
    assert env["MINERU_LLAMA_CPP_BACKEND"] == "cpu"
    argv = mgr.runner_argv(mineru, "serve")
    assert argv[argv.index("--device") + 1] == "cpu"
    auto = fake_manager(orange_home)  # device = "auto": MinerU chooses itself
    assert "MINERU_DEVICE_MODE" not in auto.runtime_env(mineru)
