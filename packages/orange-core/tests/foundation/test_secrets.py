from __future__ import annotations

import importlib.util
import logging
import stat

import pytest
from orange_core import secrets as sec
from orange_core.secrets import (
    EncryptedFileBackend,
    InvalidKeyRef,
    KeyringBackend,
    MemoryBackend,
    RedactingFilter,
    SecretNotFound,
    SecretsBadPassphrase,
    SecretStore,
    SecretsUnavailable,
    UnavailableBackend,
    default_backend,
    env_var_name,
    redact,
    register_secret_value,
)

HAS_CRYPTOGRAPHY = importlib.util.find_spec("cryptography") is not None


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ("key is sk-abcdefghijklmnopqrstuvwxyz123456", "abcdefghijklmnop"),
        ("anthropic sk-ant-api03-AbCdEf0123456789xyz", "AbCdEf0123456789"),
        ("Authorization: Bearer abc.def-ghi_jkl123456", "abc.def-ghi_jkl123456"),
        ("https://x.org/api?api_key=SUPERSECRET123&q=graph", "SUPERSECRET123"),
        ('{"apiKey": "zzzzzzzzzz1"}', "zzzzzzzzzz1"),
        ('{"password": "hunter2hunter2"}', "hunter2hunter2"),
        ("client_secret=abcd1234efgh", "abcd1234efgh"),
        ("hex 0123456789abcdef0123456789abcdef0123", "0123456789abcdef0123456789abcdef0123"),
        ("tok QWxhZGRpbjpvcGVuIHNlc2FtZQ12AbCdEfGh99", "QWxhZGRpbjpvcGVuIHNlc2FtZQ12AbCdEfGh99"),
        (
            "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.sflKxwRJSMeKKF2QT4fwpMeJf36",
            "sflKxwRJSMeKKF2QT4fwpMeJf36",
        ),
        ("google AIzaSyA-1234567890abcdefghijklmnopqrs", "1234567890abcdefghij"),
        ("gh ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", "ABCDEFGHIJKLMNOP"),
        ("aws AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
        ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA=="),
        ("Proxy-Authorization: Bearer abcdefghijklmnop", "abcdefghijklmnop"),
        ('curl -H "authorization: token ghx_abcdefgh"', "ghx_abcdefgh"),
        ("sent Bearer abc123def456ghi to the proxy", "abc123def456ghi"),
        ("basic auth Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
        ("Using proxy http://bob:hunter2@proxy.corp:3128", "hunter2"),
        ("Looking in indexes: https://user:p%40ss@pypi.corp/simple", "p%40ss"),
        ("ALL_PROXY=socks5h://alice:pa@ss@10.0.0.1:1080 set", "pa@ss"),
    ],
)
def test_redact_masks_secrets(text, leak):
    out = redact(text)
    assert leak not in out
    assert "[REDACTED]" in out


@pytest.mark.parametrize(
    "text",
    [
        "/Volumes/CF700/Work/CC/Orange-agent/packages/orange-core/src/orange_core/workspace.py",
        "test_concurrent_threads_never_duplicate_seq_or_display_ids",
        "input_tokens=1200 output_tokens=300",
        "Created workspace P0007 with 12 points in 2026-11-27T12:00:00Z",
        "evt_01M8EM5RBGCZYJ6QQQGZ4N0TQ8",
        "token counting is enabled",
        "",
        "a basic understanding of the problem",
        "Bearer instruments and basic arithmetic",
        "trace trace_01M8ENNBMXETPBV79HERMNFBBS failed",
        "job explore_01M8ENNBMXETPBV79HERMNFBBT resumed",
        "model Qwen3-Coder-480B-A35B-Instruct-FP8 selected",
        "model Llama-4-Maverick-17B-128E-Instruct-FP8",
        "listening on http://127.0.0.1:8765/api, mail admin@example.org",
        "ssh://git@github.com/org/repo.git",
    ],
)
def test_redact_leaves_ordinary_text(text):
    assert redact(text) == text


def test_url_credentials_keep_the_rest_of_the_url():
    assert redact("Using proxy http://bob:hunter2@proxy.corp:3128") == "Using proxy http://[REDACTED]@proxy.corp:3128"
    assert redact("https://user:p%40ss@pypi.corp/simple") == "https://[REDACTED]@pypi.corp/simple"


def test_registered_values_are_masked():
    register_secret_value("my-very-own-key")
    register_secret_value("abc")  # too short: ignored
    assert redact("using my-very-own-key now") == "using [REDACTED] now"
    assert redact("abc") == "abc"


def test_redacting_filter(caplog):
    logger = logging.getLogger("orange_core.test.redact")
    handler = logging.Handler()
    records = []
    handler.emit = records.append  # type: ignore[method-assign]
    handler.addFilter(RedactingFilter())
    logger.addHandler(handler)
    try:
        logger.warning("calling with %s", "Bearer abcdefgh12345678")
        try:
            raise ValueError("api_key=TOPSECRET999")
        except ValueError:
            logger.exception("failed")
    finally:
        logger.removeHandler(handler)
    assert records[0].getMessage() == "calling with Bearer [REDACTED]"
    assert "TOPSECRET999" not in records[1].exc_text
    assert sec.install_log_redaction(logging.getLogger("orange_core.test.empty")) is not None


def test_env_var_name():
    assert env_var_name("deepseek") == "ORANGE_SECRET_DEEPSEEK"
    assert env_var_name("openai.main-2") == "ORANGE_SECRET_OPENAI_MAIN_2"


def test_store_memory_backend_and_env_override(monkeypatch):
    store = SecretStore(MemoryBackend())
    assert store.get("deepseek") is None
    assert not store.has("deepseek")
    store.set("deepseek", "sk-local-1234567890")
    assert store.get("deepseek") == "sk-local-1234567890"
    assert store.source("deepseek") == "memory"
    monkeypatch.setenv("ORANGE_SECRET_DEEPSEEK", "sk-from-env-999999")
    assert store.get("deepseek") == "sk-from-env-999999"
    assert store.source("deepseek") == "env"
    assert SecretStore(MemoryBackend(), env_override=False).get("deepseek") is None
    monkeypatch.delenv("ORANGE_SECRET_DEEPSEEK")
    assert store.delete("deepseek") is True
    assert store.delete("deepseek") is False
    with pytest.raises(SecretNotFound) as exc:
        store.require("deepseek")
    assert exc.value.details["env"] == "ORANGE_SECRET_DEEPSEEK"
    assert "sk-local" not in repr(store)


def test_store_validates_key_refs_and_values():
    store = SecretStore(MemoryBackend())
    for bad in ("", "has space", "-leading", "x" * 200, "a/b"):
        with pytest.raises(InvalidKeyRef):
            store.get(bad)
    with pytest.raises(Exception, match="empty secret"):
        store.set("ok", "")


def test_values_read_are_redacted_in_logs():
    store = SecretStore(MemoryBackend({"svc": "plainvalue-without-pattern"}))
    store.get("svc")
    assert redact("leaked plainvalue-without-pattern") == "leaked [REDACTED]"


def test_set_does_not_log_value(caplog):
    caplog.set_level(logging.DEBUG)
    SecretStore(MemoryBackend()).set("svc", "VALUE-should-not-appear")
    assert "VALUE-should-not-appear" not in caplog.text
    assert "svc" in caplog.text


def test_default_backend_selection(monkeypatch):
    assert isinstance(default_backend(), MemoryBackend)  # tests force the memory backend
    assert default_backend() is MemoryBackend.shared()
    monkeypatch.setenv("ORANGE_SECRETS_BACKEND", "keyring")
    assert isinstance(default_backend(), KeyringBackend)
    monkeypatch.setenv("ORANGE_SECRETS_BACKEND", "bogus")
    with pytest.raises(SecretsUnavailable):
        default_backend()


def test_default_store_uses_shared_memory_backend():
    SecretStore().set("shared", "value-123456")
    assert SecretStore().get("shared") == "value-123456"


class FakeKeyring:
    """Stands in for a keyring backend (the real OS keyring is never touched in tests)."""

    def __init__(self):
        self.data = {}

    def get_password(self, service, user):
        return self.data.get((service, user))

    def set_password(self, service, user, password):
        self.data[(service, user)] = password

    def delete_password(self, service, user):
        import keyring.errors

        if (service, user) not in self.data:
            raise keyring.errors.PasswordDeleteError("missing")
        del self.data[(service, user)]


def test_keyring_backend_with_fake_impl():
    fake = FakeKeyring()
    store = SecretStore(KeyringBackend(keyring_impl=fake))
    store.set("openai", "sk-xyz-1234567890")
    assert fake.data == {("orange", "openai"): "sk-xyz-1234567890"}
    assert store.get("openai") == "sk-xyz-1234567890"
    assert store.source("openai") == "keyring"
    assert store.delete("openai") is True
    assert store.delete("openai") is False
    assert KeyringBackend(keyring_impl=fake).available()


def test_keyring_failure_becomes_orange_error():
    import keyring.errors

    class Broken(FakeKeyring):
        def get_password(self, service, user):
            raise keyring.errors.KeyringLocked("locked")

    with pytest.raises(SecretsUnavailable):
        KeyringBackend(keyring_impl=Broken()).get("x")


def test_keyring_unusable_detection():
    from keyring.backends import fail

    assert not KeyringBackend(keyring_impl=fail.Keyring()).available()


def test_unavailable_backend_explains():
    store = SecretStore(UnavailableBackend("install a keyring backend or set ORANGE_SECRET_<ID>"))
    assert store.get("x") is None
    with pytest.raises(SecretsUnavailable, match="ORANGE_SECRET_"):
        store.set("x", "value")


@pytest.mark.skipif(not HAS_CRYPTOGRAPHY, reason="cryptography not installed")
def test_encrypted_file_backend_roundtrip(tmp_path):
    path = tmp_path / "secrets.enc"
    backend = EncryptedFileBackend(path, "correct horse", kdf_n=2**10)
    store = SecretStore(backend)
    store.set("deepseek", "sk-secret-abcdef123")
    store.set("openalex", "oa-key-xyz789")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert b"sk-secret" not in path.read_bytes()
    again = SecretStore(EncryptedFileBackend(path, "correct horse"))
    assert again.get("deepseek") == "sk-secret-abcdef123"
    assert again.delete("openalex") is True
    assert again.delete("openalex") is False
    with pytest.raises(SecretsBadPassphrase) as exc:
        EncryptedFileBackend(path, "wrong").get("deepseek")
    assert exc.value.code == "secrets.bad_passphrase"
    path.write_text("garbage")
    with pytest.raises(SecretsUnavailable):
        backend.get("deepseek")


def test_encrypted_file_backend_requires_passphrase(tmp_path):
    with pytest.raises(SecretsUnavailable, match="passphrase"):
        EncryptedFileBackend(tmp_path / "s.enc", "")


def test_encrypted_file_backend_without_cryptography(tmp_path, monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("cryptography"):
            raise ImportError("no cryptography")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(SecretsUnavailable, match="ORANGE_SECRET_"):
        EncryptedFileBackend(tmp_path / "s.enc", "pw")


def test_file_backend_selected_by_env(monkeypatch, orange_home):
    if not HAS_CRYPTOGRAPHY:
        pytest.skip("cryptography not installed")
    monkeypatch.setenv("ORANGE_SECRETS_BACKEND", "file")
    monkeypatch.setenv("ORANGE_SECRETS_PASSPHRASE", "pw")
    backend = default_backend()
    assert isinstance(backend, EncryptedFileBackend)
    assert backend.path == orange_home / "secrets.enc"


def test_orange_ids_from_new_id_survive_redaction():
    from orange_core.ids import new_id

    for prefix in ("trace", "explore", "session", "job", "abcdefghijklmnop"):
        value = new_id(prefix)
        assert redact(f"running {value}.") == f"running {value}."
        assert redact(value) == value


def test_long_random_tokens_are_still_masked():
    # base64url secrets with a few dashes / underscores are not mistaken for names
    for token in (
        "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789-_",
        "q8Zr-T2mVb9KxW4pLs7NdF3hJ6gYc1Ue",
        "Zx9-Pq8-Lm7Kn6Jh5Gf4Ds3Aa2Bb1CcDdEeFf",
    ):
        assert redact(f"key {token}") == "key [REDACTED]", token
