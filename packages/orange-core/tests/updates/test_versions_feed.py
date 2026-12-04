"""Release versions, the feed location and parsing, channels (orange_core.updates; plan §5.16)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest
import respx
from orange_core import __version__ as core_version
from orange_core.config import AppConfig
from orange_core.updates import (
    DEFAULT_FEED_URL,
    DEFAULT_REPOSITORY,
    ENV_UPDATE_FEED,
    FeedLocationInvalid,
    UpdateFeedInvalid,
    UpdateFeedNotFound,
    UpdateFeedUnavailable,
    UpdatesOffline,
    check_feed_location,
    demo_runtime,
    ensure_feed_allowed,
    feed_host,
    fetch_feed,
    parse_feed,
    parse_version,
    resolve_feed,
    select_release,
)
from orange_core.updates.feed import MAX_FEED_BYTES, fetch_release_file
from pydantic import ValidationError

REPO = Path(__file__).resolve().parents[4]


# ---------------------------------------------------------------------------------------------- versions


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        ("0.1.0", "0.2.0"),
        ("0.2.0.dev1", "0.2.0a1"),
        ("0.2.0a1", "0.2.0b1"),
        ("0.2.0b1", "0.2.0b2"),
        ("0.2.0b2", "0.2.0rc1"),
        ("0.2.0rc1", "0.2.0"),
        ("0.2.0", "0.2.0.post1"),
        ("0.9.0", "0.10.0"),
        ("v1.2.3", "1.2.4"),
    ],
)
def test_versions_order_like_pep440(older, newer):
    a, b = parse_version(older), parse_version(newer)
    assert a is not None and b is not None
    assert a < b and b > a and a != b


def test_version_normalization_and_equality():
    assert parse_version("v0.2") == parse_version("0.2.0")
    assert hash(parse_version("0.2")) == hash(parse_version("0.2.0"))
    assert parse_version("0.2.0-beta.3").public == "0.2.0b3"
    assert parse_version("1.0.0C1").public == "1.0.0rc1"
    assert parse_version("0.2.0b1").is_prerelease
    assert parse_version("0.2.0.dev3").is_prerelease
    assert not parse_version("0.2.0.post1").is_prerelease


@pytest.mark.parametrize("text", ["nightly", "", "v", "1.x", "latest", "0.2.0-final", None, 3])
def test_not_a_version(text):
    assert parse_version(text) is None


def test_the_package_version_parses():
    assert parse_version(core_version) is not None


# ---------------------------------------------------------------------------------------------- feed location


def test_feed_location_rules(tmp_path):
    assert check_feed_location("https://example.org/feed.json") == "https://example.org/feed.json"
    assert check_feed_location(str(tmp_path / "feed.json")) == str(tmp_path / "feed.json")
    assert check_feed_location("file:///srv/feed.json") == "file:///srv/feed.json"
    assert check_feed_location("~/feed.json") == str(Path.home() / "feed.json")
    for bad in (
        "http://example.org/feed.json",
        "ftp://example.org/feed.json",
        "https://user:pw@example.org/feed.json",
        "https://token@example.org/feed.json",
        "https://example.org/a b.json",
        "relative/feed.json",
        "file://otherhost/feed.json",
        "",
    ):
        with pytest.raises(ValueError):
            check_feed_location(bad)


def test_resolve_feed_precedence():
    assert resolve_feed(None, environ={}) == DEFAULT_FEED_URL
    assert resolve_feed("https://mirror.example/feed.json", environ={}) == "https://mirror.example/feed.json"
    env = {ENV_UPDATE_FEED: "/srv/feed.json"}
    assert resolve_feed("https://mirror.example/feed.json", environ=env) == "/srv/feed.json"
    with pytest.raises(FeedLocationInvalid) as info:
        resolve_feed(None, environ={ENV_UPDATE_FEED: "http://plain.example/feed"})
    assert info.value.details["origin"] == "env"
    assert info.value.code == "updates.feed_location_invalid"


def test_feed_host():
    assert feed_host(DEFAULT_FEED_URL) == "api.github.com"
    assert feed_host("/srv/feed.json") is None
    assert feed_host("file:///srv/feed.json") is None


def test_demo_mode_reads_only_local_release_lists(tmp_path):
    assert demo_runtime({"ORANGE_RUNTIME": " Demo "})
    assert not demo_runtime({}) and not demo_runtime({"ORANGE_RUNTIME": "real"})
    ensure_feed_allowed(DEFAULT_FEED_URL, demo=False)
    ensure_feed_allowed(str(tmp_path / "feed.json"), demo=True)
    ensure_feed_allowed((tmp_path / "feed.json").as_uri(), demo=True)
    with pytest.raises(UpdatesOffline) as info:
        ensure_feed_allowed(DEFAULT_FEED_URL, demo=True)
    assert info.value.code == "updates.offline" and info.value.http_status == 409
    assert info.value.details == {"feed": DEFAULT_FEED_URL}


def test_app_config_updates_section():
    config = AppConfig()
    assert config.updates.channel == "stable"
    assert config.updates.auto_check is False  # zero network traffic unless the user turns it on
    assert config.updates.remind is True
    assert config.updates.feed_url is None
    assert config.updates.keep_backups == 3
    assert AppConfig.model_validate({"updates": {"keep_backups": 0}}).updates.keep_backups == 0  # keep all
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"updates": {"keep_backups": -1}})
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"updates": {"feed_url": "http://example.org/feed.json"}})
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"updates": {"channel": "nightly"}})


def test_default_repository_matches_the_installer():
    script = (REPO / "packaging" / "install.sh").read_text(encoding="utf-8")
    match = re.search(r'ORANGE_REPO_URL="\$\{ORANGE_REPO_URL:-https://github.com/([^}"]+)\}"', script)
    assert match is not None
    assert match.group(1) == DEFAULT_REPOSITORY


# ---------------------------------------------------------------------------------------------- parsing


def _release(tag, *, prerelease=False, draft=False, assets=("SHA256SUMS", "install.sh"), base=None):
    base = base or f"https://github.com/o/r/releases/download/{tag}"
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "published_at": "2026-11-01T00:00:00Z",
        "html_url": f"https://github.com/o/r/releases/tag/{tag}",
        "assets": [{"name": a, "browser_download_url": f"{base}/{a}"} for a in assets],
    }


FEED = [
    _release("v0.4.0b1", prerelease=True),
    _release("v0.3.1rc1"),  # a pre-release version even though not flagged
    _release("v0.3.0"),
    _release("v0.5.0", draft=True),
    _release("nightly"),
    _release("v0.2.0", assets=()),
    "not an object",
]


def test_parse_feed_skips_drafts_and_non_versions():
    releases = parse_feed(FEED, feed="https://x.example/feed")
    assert [r.version for r in releases] == ["0.4.0b1", "0.3.1rc1", "0.3.0", "0.2.0"]
    by_version = {r.version: r for r in releases}
    assert by_version["0.3.0"].installable
    assert by_version["0.3.0"].source == "https://github.com/o/r/releases/download/v0.3.0"
    assert not by_version["0.2.0"].installable and by_version["0.2.0"].source is None
    assert by_version["0.4.0b1"].is_beta and by_version["0.3.1rc1"].is_beta
    assert not by_version["0.3.0"].is_beta


def test_parse_feed_rejects_a_wrong_shape():
    with pytest.raises(UpdateFeedInvalid):
        parse_feed({"message": "Not Found"}, feed="x")


def test_http_asset_urls_are_never_used():
    data = [_release("v1.0.0", base="http://insecure.example/v1.0.0")]
    (release,) = parse_feed(data, feed="https://x.example/feed")
    assert release.source is None and not release.installable


def test_channels():
    releases = parse_feed(FEED, feed="https://x.example/feed")
    assert select_release(releases, "stable").version == "0.3.0"
    assert select_release(releases, "beta").version == "0.4.0b1"
    assert select_release(releases, "stable", version="v0.4.0b1").version == "0.4.0b1"
    assert select_release(releases, "stable", version="9.9.9") is None
    assert select_release([], "stable") is None


# ---------------------------------------------------------------------------------------------- reading


def test_local_feed_with_relative_assets(tmp_path):
    folder = tmp_path / "rel"
    (folder / "v0.3.0").mkdir(parents=True)
    (folder / "v0.3.0" / "SHA256SUMS").write_text("x")
    feed = folder / "feed.json"
    data = [_release("v0.3.0")]
    for asset in data[0]["assets"]:
        asset["browser_download_url"] = f"v0.3.0/{asset['name']}"
    feed.write_text(json.dumps(data))
    (release,) = fetch_feed(str(feed))
    assert release.source == str(folder / "v0.3.0")
    assert fetch_release_file(release.source, "SHA256SUMS") == b"x"
    with pytest.raises(ValueError):
        fetch_release_file(release.source, "../secret")


def test_local_feed_errors(tmp_path):
    with pytest.raises(UpdateFeedNotFound):
        fetch_feed(str(tmp_path / "missing.json"))
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(UpdateFeedInvalid):
        fetch_feed(str(bad))


@respx.mock
def test_http_feed_success_and_privacy():
    route = respx.get("https://feed.example/releases").mock(
        return_value=httpx.Response(200, json=[_release("v0.3.0")])
    )
    (release,) = fetch_feed("https://feed.example/releases")
    assert release.version == "0.3.0"
    request = route.calls.last.request
    assert request.headers["user-agent"] == "orange-update-check"  # no version, no identifiers
    assert "authorization" not in request.headers and "cookie" not in request.headers


@respx.mock
def test_http_feed_missing_release_or_private_repository():
    respx.get("https://feed.example/releases").mock(return_value=httpx.Response(404, json={"message": "Not Found"}))
    with pytest.raises(UpdateFeedNotFound) as info:
        fetch_feed("https://feed.example/releases")
    assert info.value.details["status"] == 404


@respx.mock
def test_http_feed_unavailable():
    respx.get("https://feed.example/a").mock(return_value=httpx.Response(503))
    respx.get("https://feed.example/b").mock(side_effect=httpx.ConnectError("offline"))
    respx.get("https://feed.example/c").mock(return_value=httpx.Response(200, content=b"[" * (MAX_FEED_BYTES + 10)))
    for name in ("a", "b", "c"):
        with pytest.raises(UpdateFeedUnavailable):
            fetch_feed(f"https://feed.example/{name}")


@respx.mock
def test_redirect_to_plain_http_is_refused():
    respx.get("https://feed.example/releases").mock(
        return_value=httpx.Response(302, headers={"Location": "http://feed.example/releases"})
    )
    plain = respx.get("http://feed.example/releases").mock(return_value=httpx.Response(200, json=[]))
    with pytest.raises(UpdateFeedUnavailable) as info:
        fetch_feed("https://feed.example/releases")
    assert info.value.details["reason"] == "redirect"
    assert not plain.called  # refused before it was requested


@respx.mock
def test_https_redirects_are_followed():
    # GitHub answers a release download with a redirect to its file storage
    respx.get("https://feed.example/releases").mock(
        return_value=httpx.Response(302, headers={"Location": "https://files.example/r.json"})
    )
    respx.get("https://files.example/r.json").mock(return_value=httpx.Response(200, json=[_release("v0.3.0")]))
    (release,) = fetch_feed("https://feed.example/releases")
    assert release.version == "0.3.0"
    respx.get("https://feed.example/loop").mock(
        return_value=httpx.Response(302, headers={"Location": "https://feed.example/loop"})
    )
    with pytest.raises(UpdateFeedUnavailable) as info:
        fetch_feed("https://feed.example/loop")
    assert info.value.details["reason"] == "redirect"
