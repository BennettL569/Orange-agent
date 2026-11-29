"""``[compute.backends.<id>]`` in the app config and ``[executors] default`` in orange.toml."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from orange_core.compute import (
    BackendExists,
    BackendNotFound,
    BuiltinBackend,
    InvalidBackendConfig,
    UnknownBackendKind,
    list_backends,
    remove_backend,
    save_backend,
)
from orange_core.config import (
    AppConfig,
    ComputeBackendConfig,
    ConfigError,
    ProjectConfig,
    load_app_config,
    load_project_config,
    save_app_config,
    save_project_config,
    validate_project_config,
)
from pydantic import ValidationError


def test_app_config_round_trip(tmp_path: Path) -> None:
    app = save_backend(
        AppConfig(),
        "gpu",
        {
            "host": "gpu-box.lab.example.org",
            "user": "alice",
            "port": 2222,
            "identity_file": "~/.ssh/id_ed25519",
            "jump_host": "alice@bastion.example.org",
            "remote_workdir": "/scratch/alice/orange",
            "label": "Lab A100",
            "notes": "4x A100 80GB",
        },
    )
    path = tmp_path / "config.toml"
    save_app_config(app, path)
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    assert raw["compute"]["backends"]["gpu"]["host"] == "gpu-box.lab.example.org"
    assert "password" not in path.read_text(encoding="utf-8")
    loaded = load_app_config(path)
    assert loaded.compute.backends["gpu"] == app.compute.backends["gpu"]
    assert loaded.compute.backends["gpu"].connect_timeout_s == 10


def test_unknown_plugin_keys_survive_a_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[compute.backends.cluster]\nkind = "slurm"\npartition = "gpu"\n', encoding="utf-8")
    loaded = load_app_config(path)
    assert loaded.compute.backends["cluster"].model_extra == {"partition": "gpu"}
    save_app_config(loaded, path)
    assert 'partition = "gpu"' in path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "table",
    [
        {"kind": "ssh"},  # no host
        {"kind": "ssh", "host": "-oProxyCommand=x"},
        {"kind": "ssh", "host": "gpu box"},
        {"kind": "ssh", "host": "gpu", "user": "a b"},
        {"kind": "ssh", "host": "gpu", "port": 70000},
        {"kind": "ssh", "host": "gpu", "jump_host": "-x"},
        {"kind": "ssh", "host": "gpu", "identity_file": "-----BEGIN RSA PRIVATE KEY-----"},
        {"kind": "ssh", "host": "gpu", "connect_timeout_s": 0},
        {"kind": "local"},
        {"kind": "Bad Kind", "host": "x"},
    ],
)
def test_invalid_backend_tables(table: dict) -> None:
    with pytest.raises(ValidationError):
        ComputeBackendConfig.model_validate(table)


def test_invalid_backend_ids_in_config(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[compute.backends.local]\nkind = "ssh"\nhost = "x"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_app_config(path)
    path.write_text('[compute.backends."Big Box"]\nhost = "x"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_app_config(path)


def test_save_backend_errors() -> None:
    app = save_backend(AppConfig(), "gpu", {"host": "gpu-box"})
    with pytest.raises(BackendExists):
        save_backend(app, "gpu", {"host": "other"}, replace=False)
    with pytest.raises(BuiltinBackend):
        save_backend(app, "local", {"host": "x"})
    with pytest.raises(InvalidBackendConfig) as exc:
        save_backend(app, "Bad", {"host": "x"})
    assert exc.value.details["field"] == "id"
    with pytest.raises(InvalidBackendConfig) as exc:
        save_backend(app, "gpu2", {"host": "a b"})
    assert exc.value.details["field"] == "host"
    with pytest.raises(InvalidBackendConfig) as exc:
        save_backend(app, "gpu2", {"host": "x", "password": "hunter2"})
    assert exc.value.details["reason"] == "unknown_field"
    with pytest.raises(UnknownBackendKind):
        save_backend(app, "gpu2", {"kind": "nope", "host": "x"})
    replaced = save_backend(app, "gpu", {"host": "gpu-box", "user": "bob", "port": ""})
    assert replaced.compute.backends["gpu"].user == "bob" and replaced.compute.backends["gpu"].port is None


def test_list_and_remove() -> None:
    app = save_backend(AppConfig(), "gpu", {"host": "gpu-box", "label": "GPU"})
    project = ProjectConfig()
    project.executors.default = "gpu"
    views = list_backends(app, project)
    assert [v.id for v in views] == ["local", "gpu"]
    assert views[0].builtin and not views[0].configured and views[0].execution == "planned"
    assert views[1].is_default and not views[0].is_default and views[1].label == "GPU"
    app = remove_backend(app, "gpu")
    assert app.compute.backends == {}
    with pytest.raises(BackendNotFound):
        remove_backend(app, "gpu")
    with pytest.raises(BuiltinBackend):
        remove_backend(app, "local")


def test_executors_default_keeps_working(tmp_path: Path) -> None:
    path = tmp_path / "orange.toml"
    save_project_config(path, ProjectConfig())
    assert load_project_config(path).executors.default == "local"
    # files written by v0.1 (documented values, or anything hand-edited) still load unchanged
    for value in ("local", "docker", "ssh", "gpu-box", "My Server"):
        assert validate_project_config({"executors": {"default": value}}).executors.default == value
    app = save_backend(AppConfig(), "gpu-box", {"host": "gpu-box"})
    project = validate_project_config({"executors": {"default": "My Server"}})
    assert not any(v.is_default for v in list_backends(app, project))  # names no server: nothing marked
