"""``python -m orange_server`` (also the ``orange-server`` script).

::

    python -m orange_server [--host 127.0.0.1] [--port 0] [--insecure-remote] [--no-jobs]
    python -m orange_server --detach      # start in the background, print the URL
    python -m orange_server --status      # JSON status (exit 0 running, 3 not running)
    python -m orange_server --stop        # stop the running server

Exit codes: 0 ok, 1 error (e.g. already running), 2 usage error, 3 not running (``--status``).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from orange_core.errors import OrangeError
from orange_core.i18n import set_default_locale, t

from orange_server import __version__
from orange_server.errors import ServerAlreadyRunning
from orange_server.lifecycle import (
    OrangeServer,
    detach,
    main_settings,
    read_server_json,
    server_status,
    stop_server,
)
from orange_server.settings import apply_privacy_env

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NOT_RUNNING = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="orange-server", description="Orange local server")
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1)")
    parser.add_argument(
        "--port", type=int, default=None, help="TCP port (default: [server] port, 0 = the last one or a free one)"
    )
    parser.add_argument(
        "--insecure-remote",
        action="store_true",
        help="allow listening on a non-loopback address (prefer an SSH tunnel)",
    )
    parser.add_argument("--no-jobs", action="store_true", help="disable durable jobs (debugging)")
    parser.add_argument("--log-level", default="info", choices=["debug", "info", "warning", "error"])
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--detach", action="store_true", help="start in the background and return")
    action.add_argument("--stop", action="store_true", help="stop the running server")
    action.add_argument("--status", action="store_true", help="print the server status as JSON")
    parser.add_argument("--version", action="version", version=f"orange-server {__version__}")
    return parser


def _app_defaults() -> tuple[int, str | None]:
    """``([server] port, [locale] ui_locale)`` from ``~/.orange/config.toml`` (defaults if unreadable)."""
    try:
        from orange_core.config import load_app_config

        config = load_app_config()
        return int(config.server.port), config.locale.ui_locale
    except Exception:
        return 0, None


def localized_error(exc: OrangeError) -> str:
    """``errors.<code>`` in the current locale (scalar details as arguments); the raw message if the
    catalog has no entry."""
    args = {
        k: v
        for k, v in (exc.details or {}).items()
        if isinstance(v, str | int | float) and not isinstance(v, bool) and k != "locale"
    }
    key = f"errors.{exc.code}"
    text = t(key, **args)
    return exc.message if text == key else text


def _forward_args(args: argparse.Namespace, port: int) -> list[str]:
    argv = ["--host", args.host, "--port", str(port), "--log-level", args.log_level]
    if args.insecure_remote:
        argv.append("--insecure-remote")
    if args.no_jobs:
        argv.append("--no-jobs")
    return argv


def main(argv: list[str] | None = None) -> int:
    apply_privacy_env()
    args = build_parser().parse_args(argv)
    configured_port, ui_locale = _app_defaults()
    set_default_locale(ui_locale or os.environ.get("LC_ALL") or os.environ.get("LANG") or "en")
    port = args.port if args.port is not None else configured_port
    try:
        settings = main_settings(args.host, port, args.insecure_remote)
        settings.check_bind()
    except OrangeError as exc:
        print(localized_error(exc), file=sys.stderr)
        return EXIT_ERROR
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_ERROR
    home = settings.home

    if args.status:
        status = server_status(home)
        print(json.dumps(status, indent=2, sort_keys=True))
        return EXIT_OK if status["running"] else EXIT_NOT_RUNNING

    if args.stop:
        result = stop_server(home)
        print(t(f"server.cli.stop.{result}"))
        return EXIT_ERROR if result == "timeout" else EXIT_OK

    if args.detach:
        existing = read_server_json(home)
        if existing is not None and server_status(home, probe=False)["running"]:
            print(t("server.cli.already_running", url=str(existing.get("url"))), file=sys.stderr)
            return EXIT_ERROR
        code, info = detach(_forward_args(args, port), home)
        if code != EXIT_OK or info is None:
            print(t("server.cli.detach_failed", log=str(home / "logs" / "server.log")), file=sys.stderr)
            return code or EXIT_ERROR
        print(t("server.cli.started", url=str(info.get("url")), pid=int(info.get("pid") or 0)))
        return EXIT_OK

    server = OrangeServer(settings, enable_jobs=not args.no_jobs, log_level=args.log_level)
    try:
        server.prepare()
    except ServerAlreadyRunning as exc:
        print(t("server.cli.already_running", url=str(exc.details.get("url"))), file=sys.stderr)
        return EXIT_ERROR
    except OSError as exc:
        print(t("server.cli.bind_failed", error=str(exc)), file=sys.stderr)
        return EXIT_ERROR
    try:
        server.run()
    except KeyboardInterrupt:  # pragma: no cover - uvicorn handles SIGINT itself
        pass
    except Exception:
        logging.getLogger("orange_server").exception("the server stopped with an error")
        return EXIT_ERROR
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
