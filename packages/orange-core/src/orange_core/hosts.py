"""Host names, user names and URLs given by the user (compute servers, model servers).

Pure helpers with no Orange imports, so :mod:`orange_core.config` can validate with them.

The SSH rules are strict on purpose (plan §5.17): every value ends up as one element of an
``argv`` list for the system ``ssh``, never in a shell string, and a value that starts with ``-``
could still be read as an option. Accepted:

* host: a DNS name or an ssh-config alias (letters, digits, ``.``, ``-``, ``_``), an IPv4 address,
  or an IPv6 address (bare or in brackets);
* user: letters, digits, ``.``, ``-``, ``_``, ``@`` (domain accounts), not starting with ``-``; a
  ``$`` only as the last character (Windows machine accounts);
* jump host: ``[user@]host[:port]``, several hops separated by commas (``ssh -J``); a jump user
  takes no ``@`` and no ``$``.

IPv6 zone ids (``fe80::1%eth0``) are limited to letters, digits, ``.``, ``-``, ``_``.

Rejected everywhere: an empty value, a leading ``-``, whitespace and control characters. Shell
metacharacters (``$``, ``;``, ``(``, quotes, backquotes …) never pass: OpenSSH itself puts the jump
user and host into a ``sh -c`` ProxyCommand and the destination into ``%h`` of a user's
ProxyCommand / ``Match exec``, and OpenSSH before 9.6 does not refuse such names itself.
"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlparse

__all__ = [
    "MAX_JUMPS",
    "HostValueError",
    "host_of_url",
    "is_loopback_host",
    "parse_jump_hosts",
    "validate_identity_file",
    "validate_jump_host",
    "validate_remote_path",
    "validate_ssh_host",
    "validate_ssh_user",
]

_LABEL = r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?"
_HOSTNAME_RE = re.compile(rf"^{_LABEL}(?:\.{_LABEL})*\.?$")
_USER_RE = re.compile(r"^[A-Za-z0-9_.@][A-Za-z0-9_.@-]{0,62}\$?$")
_JUMP_USER_RE = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_.-]{0,63}$")
_ZONE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAX_HOST = 253
MAX_JUMPS = 4
"""Jump hosts (``ssh -J`` hops) a compute server may name."""


class HostValueError(ValueError):
    """A host, user, jump host or path is not acceptable. ``reason`` is a stable key."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _common(value: str, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise HostValueError("empty", f"the {what} is empty")
    if value.startswith("-"):
        raise HostValueError("leading_dash", f"the {what} must not start with '-'")
    if _CONTROL_RE.search(value):
        raise HostValueError("control_character", f"the {what} contains a control character")
    if any(ch.isspace() for ch in value):
        raise HostValueError("whitespace", f"the {what} contains whitespace")
    return value


def validate_ssh_host(value: str) -> str:
    """``value`` if it is a host name, ssh-config alias, IPv4 or IPv6 address; else :class:`HostValueError`.

    IPv6 addresses are returned without brackets (``[::1]`` → ``::1``).
    """
    _common(value, "host")
    if "@" in value:
        raise HostValueError("user_in_host", "put the user name in the user field, not in the host")
    if len(value) > _MAX_HOST:
        raise HostValueError("too_long", "the host name is too long")
    inner = value[1:-1] if value.startswith("[") and value.endswith("]") else value
    if ":" in inner:
        address, sep, zone = inner.partition("%")
        try:
            ipaddress.IPv6Address(address)
        except ValueError:
            raise HostValueError("invalid", f"{value!r} is not a valid host name or address") from None
        if sep and not _ZONE_RE.match(zone):
            raise HostValueError("invalid", f"{value!r} has an invalid IPv6 zone id")
        return inner
    if inner != value:
        raise HostValueError("invalid", f"{value!r} is not a valid host name or address")
    if _HOSTNAME_RE.match(value):
        return value
    raise HostValueError("invalid", f"{value!r} is not a valid host name or address")


def validate_ssh_user(value: str) -> str:
    """``value`` if it is an acceptable remote user name; else :class:`HostValueError`."""
    _common(value, "user name")
    if not _USER_RE.match(value):
        raise HostValueError("invalid", f"{value!r} is not a valid user name")
    return value


def _split_port(hop: str) -> tuple[str, int | None]:
    if hop.startswith("["):
        end = hop.find("]")
        if end == -1:
            raise HostValueError("invalid", f"{hop!r} is not a valid jump host")
        host, rest = hop[: end + 1], hop[end + 1 :]
        if not rest:
            return host, None
        if not rest.startswith(":"):
            raise HostValueError("invalid", f"{hop!r} is not a valid jump host")
        port_text = rest[1:]
    elif hop.count(":") == 1:
        host, port_text = hop.split(":", 1)
    else:
        return hop, None  # a bare IPv6 address has several colons and no port
    if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        raise HostValueError("invalid_port", f"{hop!r} has an invalid port")
    return host, int(port_text)


def parse_jump_hosts(value: str) -> list[tuple[str | None, str, int | None]]:
    """``[(user, host, port), ...]`` of an ``ssh -J`` value; raises :class:`HostValueError`."""
    _common(value, "jump host")
    hops = value.split(",")
    if len(hops) > MAX_JUMPS:
        raise HostValueError("too_many_jumps", f"at most {MAX_JUMPS} jump hosts are supported")
    out: list[tuple[str | None, str, int | None]] = []
    for hop in hops:
        if not hop or hop.startswith("-"):
            raise HostValueError("invalid", f"{value!r} is not a valid jump host")
        user: str | None = None
        if "@" in hop:
            user, hop = hop.rsplit("@", 1)
            if not _JUMP_USER_RE.match(user):
                raise HostValueError("invalid", f"{user!r} is not a valid user name for a jump host")
        host, port = _split_port(hop)
        out.append((user, validate_ssh_host(host), port))
    return out


def validate_jump_host(value: str) -> str:
    """``value`` if it is a valid ``ssh -J`` specification (``[user@]host[:port][,...]``)."""
    parse_jump_hosts(value)
    return value


_KEY_MATERIAL_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|PuTTY-User-Key-File", re.IGNORECASE)


def validate_identity_file(value: str) -> str:
    """``value`` if it looks like a path to a key file; key *contents* are refused (never stored)."""
    if not isinstance(value, str) or not value.strip():
        raise HostValueError("empty", "the identity file path is empty")
    if _KEY_MATERIAL_RE.search(value):
        raise HostValueError("key_material", "give the path of the key file, never the key itself")
    if value.startswith("-"):
        raise HostValueError("leading_dash", "the identity file path must not start with '-'")
    if _CONTROL_RE.search(value):
        raise HostValueError("control_character", "the identity file path contains a control character")
    if len(value) > 4096:
        raise HostValueError("too_long", "the identity file path is too long")
    return value


def validate_remote_path(value: str) -> str:
    """A working directory on a server: no control characters, no leading ``-``, at most 4096 chars."""
    if not isinstance(value, str) or not value.strip():
        raise HostValueError("empty", "the remote directory is empty")
    if value.startswith("-"):
        raise HostValueError("leading_dash", "the remote directory must not start with '-'")
    if _CONTROL_RE.search(value):
        raise HostValueError("control_character", "the remote directory contains a control character")
    if len(value) > 4096:
        raise HostValueError("too_long", "the remote directory is too long")
    return value


def host_of_url(url: str | None) -> str | None:
    """Lower-case host of an absolute URL (``None`` when there is none)."""
    if not url:
        return None
    try:
        host = urlparse(url.strip()).hostname
    except ValueError:
        return None
    return host.lower() if host else None


def is_loopback_host(host: str | None) -> bool:
    """True only for this machine: ``localhost``, ``127.0.0.0/8`` and ``::1``.

    Private-network addresses (``10.x``, ``192.168.x``, ``gpu-box``) are *not* loopback: a server
    on the network may be run by somebody else.
    """
    if not host:
        return False
    name = host.strip().strip("[]").rstrip(".").lower()
    if name in {"localhost", "localhost.localdomain"} or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name.split("%", 1)[0]).is_loopback
    except ValueError:
        return False
