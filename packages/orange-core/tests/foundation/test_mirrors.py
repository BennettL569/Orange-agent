"""Download mirrors (plan §5.16 "国内网络"): ``[mirrors]`` settings, the installer's record, presets."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
from orange_core.config import (
    AppConfig,
    ConfigError,
    MirrorsSection,
    check_mirror_url,
    load_app_config,
    patch_config,
    save_app_config,
)
from orange_core.mirrors import (
    PRESETS,
    InstallRecord,
    component_env,
    effective_mirrors,
    install_record_path,
    installer_args,
    read_install_record,
)

REPO = Path(__file__).resolve().parents[4]
CN = PRESETS["cn"]


def _write_record(home: Path, text: str) -> Path:
    path = install_record_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# --------------------------------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "url",
    [
        "https://pypi.tuna.tsinghua.edu.cn/simple",
        "https://mirrors.aliyun.com/pypi/simple/",
        "http://10.0.0.5:3141/root/pypi/+simple/",
        "https://registry.npmmirror.com/-/binary/python-build-standalone",
        "https://hf-mirror.com",
    ],
)
def test_mirror_urls_that_are_accepted(url: str) -> None:
    assert check_mirror_url(f" {url} ") == url


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("https://alice:s3cret@mirror.example/simple", "user name or password"),
        ("https://token@mirror.example/simple", "user name or password"),
        ("ftp://mirror.example/simple", "not a mirror URL"),
        ("pypi.tuna.tsinghua.edu.cn/simple", "not a mirror URL"),
        ('https://mirror.example/a"b', "not a mirror URL"),
        ("https://mirror.example/a b", "not a mirror URL"),
        ("https://mirror.example/$(id)", "not a mirror URL"),
    ],
)
def test_mirror_urls_that_are_refused(url: str, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        check_mirror_url(url)


def test_mirrors_section_round_trips_and_refuses_bad_urls(orange_home: Path) -> None:
    config = patch_config(
        AppConfig(),
        {"mirrors": {"hf_endpoint": "https://hf-mirror.com", "model_source": "modelscope", "preset": "cn"}},
    )
    save_app_config(config)
    loaded = load_app_config()
    assert loaded.mirrors.hf_endpoint == "https://hf-mirror.com"
    assert loaded.mirrors.model_source == "modelscope"
    assert loaded.mirrors.preset == "cn"
    assert loaded.mirrors.pypi_index is None
    with pytest.raises(ConfigError, match="user name or password"):
        patch_config(AppConfig(), {"mirrors": {"pypi_index": "https://u:p@mirror.example/simple"}})
    with pytest.raises(ConfigError):
        patch_config(AppConfig(), {"mirrors": {"preset": "us"}})


# ---------------------------------------------------------------------------------- installer record


def test_no_record_means_none(orange_home: Path) -> None:
    assert read_install_record() is None
    assert install_record_path() == orange_home / "runtime" / "install.toml"


def test_record_written_by_the_installer_is_read(orange_home: Path) -> None:
    # exactly the format packaging/install.sh writes (every key, empty strings for "not set")
    _write_record(
        orange_home,
        "# Written by Orange's install.sh\n"
        "schema_version = 1\n"
        'orange_version = "0.1.0"\n'
        'installed_at = "2026-11-28T19:30:00Z"\n'
        'source_kind = "wheels"\n'
        'python = "3.12"\n'
        'uv_version = "0.13.9"\n'
        'uv_origin = "downloaded"\n'
        'mirror = "cn"\n'
        f'pypi_mirror = "{CN.pypi_index}"\n'
        f'python_mirror = "{CN.python_downloads}"\n'
        'uv_mirror = "pypi"\n',
    )
    record = read_install_record()
    assert record is not None
    assert record.mirror == "cn"
    assert record.pypi_mirror == CN.pypi_index
    assert record.uv_mirror == "pypi"
    assert record.orange_version == "0.1.0"


def test_empty_values_mean_not_set(orange_home: Path) -> None:
    _write_record(orange_home, 'mirror = ""\npypi_mirror = ""\npython_mirror = ""\nuv_mirror = ""\n')
    record = read_install_record()
    assert record == InstallRecord()
    assert installer_args(record) == []


@pytest.mark.parametrize(
    "text",
    [
        "mirror = [not toml",
        'pypi_mirror = "https://u:p@mirror.example/simple"\n',
        'mirror = "mars"\n',
        'uv_mirror = "javascript:alert(1)"\n',
    ],
)
def test_unusable_record_is_ignored_and_logged(
    orange_home: Path, text: str, caplog: pytest.LogCaptureFixture
) -> None:
    _write_record(orange_home, text)
    with caplog.at_level(logging.WARNING, logger="orange_core.mirrors"):
        assert read_install_record() is None
    assert "installer record" in caplog.text


# ------------------------------------------------------------------------------------------- merging


def test_nothing_configured_means_no_mirrors() -> None:
    mirrors = effective_mirrors(AppConfig(), None)
    assert mirrors.items() == []
    assert component_env(mirrors) == {}


def test_installer_preset_fills_in_the_model_hubs() -> None:
    record = InstallRecord(mirror="cn", pypi_mirror=CN.pypi_index, python_mirror=CN.python_downloads)
    mirrors = effective_mirrors(AppConfig(), record)
    assert mirrors.preset == "cn"
    assert mirrors.sources == {
        "pypi_index": "installer",
        "python_downloads": "installer",
        "hf_endpoint": "preset",
        "modelscope_endpoint": "preset",
        "model_source": "preset",
    }
    assert component_env(mirrors) == {
        "UV_DEFAULT_INDEX": CN.pypi_index,
        "UV_PYTHON_INSTALL_MIRROR": CN.python_downloads,
        "HF_ENDPOINT": "https://hf-mirror.com",
        "MODELSCOPE_ENDPOINT": "https://modelscope.cn",
        "MODELSCOPE_DOMAIN": "modelscope.cn",
        "MINERU_MODEL_SOURCE": "modelscope",
    }


def test_config_keys_win_over_the_installer_and_the_preset() -> None:
    record = InstallRecord(mirror="cn", pypi_mirror="https://mirrors.aliyun.com/pypi/simple/")
    config = MirrorsSection(pypi_index="https://pypi.example/simple", hf_endpoint="https://huggingface.co/")
    mirrors = effective_mirrors(config, record)
    assert mirrors.pypi_index == "https://pypi.example/simple"
    assert mirrors.sources["pypi_index"] == "config"
    assert mirrors.hf_endpoint == "https://huggingface.co/"
    assert component_env(mirrors)["HF_ENDPOINT"] == "https://huggingface.co"  # trailing slash dropped
    assert mirrors.modelscope_endpoint == CN.modelscope_endpoint  # still from the installer's preset


def test_preset_none_ignores_what_the_installer_remembered() -> None:
    record = InstallRecord(mirror="cn", pypi_mirror=CN.pypi_index, python_mirror=CN.python_downloads)
    mirrors = effective_mirrors(MirrorsSection(preset="none", hf_endpoint="https://hf-mirror.com"), record)
    assert mirrors.preset is None
    assert [key for key, _, _ in mirrors.items()] == ["hf_endpoint"]


def test_config_preset_without_an_installer_record() -> None:
    """Developers install with `uv tool install` (no record) and can still ask for the cn mirrors."""
    mirrors = effective_mirrors(MirrorsSection(preset="cn"), None)
    assert {key: source for key, _, source in mirrors.items()} == dict.fromkeys(
        ("pypi_index", "python_downloads", "hf_endpoint", "modelscope_endpoint", "model_source"), "preset"
    )


# ------------------------------------------------------------------------------------ installer args


def test_installer_args_repeat_the_preset() -> None:
    record = InstallRecord(
        mirror="cn", pypi_mirror=CN.pypi_index, python_mirror=CN.python_downloads, uv_mirror="pypi"
    )
    assert installer_args(record) == ["--mirror", "cn"]


def test_installer_args_spell_out_custom_mirrors() -> None:
    aliyun = "https://mirrors.aliyun.com/pypi/simple/"
    record = InstallRecord(
        mirror="cn", pypi_mirror=aliyun, python_mirror=CN.python_downloads, uv_mirror="pypi"
    )
    assert installer_args(record) == ["--mirror", "cn", "--pypi-mirror", aliyun]
    custom = InstallRecord(pypi_mirror=aliyun, uv_mirror="https://uv.example/releases")
    assert installer_args(custom) == ["--pypi-mirror", aliyun, "--uv-mirror", "https://uv.example/releases"]
    assert installer_args(None) == []


# --------------------------------------------------------------------------- install.sh stays in step


def test_install_sh_uses_the_same_cn_preset() -> None:
    script = (REPO / "packaging" / "install.sh").read_text(encoding="utf-8")

    def shell_value(name: str) -> str:
        match = re.search(rf'^{name}="([^"]*)"$', script, re.MULTILINE)
        assert match, f"{name} not found in packaging/install.sh"
        return match.group(1)

    assert shell_value("CN_PYPI_MIRROR") == CN.pypi_index
    assert shell_value("CN_PYTHON_MIRROR") == CN.python_downloads
    assert shell_value("CN_UV_MIRROR") == CN.uv_download
    # the help text names the same URLs
    assert CN.pypi_index in script.split("set -eu", 1)[0]
    assert CN.python_downloads in script.split("set -eu", 1)[0]
