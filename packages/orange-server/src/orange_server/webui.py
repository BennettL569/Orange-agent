"""Static web UI: serves ``orange_server/static`` (built by ``scripts/build_web.sh``) at ``/``.

* existing files are served as is (real-path containment: nothing outside the web root);
  ``/assets/*`` (content-hashed names) are cached long, everything else is revalidated;
* any other ``GET`` outside ``/api`` gets ``index.html`` (SPA client-side routing);
* under ``/api`` the catch-all only produces errors: ``405 method_not_allowed`` (with ``Allow``) when
  an API route exists for the path with other methods, else ``404 not_found``;
* without a build, a small page (English or Chinese, from ``Accept-Language``) explains how to
  build the UI with ``scripts/build_web.sh``.
"""

from __future__ import annotations

import html
import os
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from orange_core.i18n import normalize_locale, t
from starlette.routing import Match

from orange_server.errors import error_response

__all__ = ["build_outdated", "missing_page", "pick_locale", "web_router"]

_INDEX = "index.html"
_IMMUTABLE = "public, max-age=31536000, immutable"
_REVALIDATE = "no-cache"


def pick_locale(accept_language: str | None, default: str = "en") -> str:
    """``en`` or ``zh-CN`` from an ``Accept-Language`` header (first supported language wins)."""
    if not accept_language:
        return default
    for part in accept_language.split(","):
        tag = part.split(";", 1)[0].strip()
        if not tag or tag == "*":
            continue
        loc = normalize_locale(tag)
        if loc in ("en", "zh-CN"):
            return loc
    return default


def build_outdated(web_root: Path) -> bool:
    """True when ``web_root`` is the build of a source checkout and a web source or message catalog changed
    after it (tests excluded). An installed Orange has no sources next to it: always ``False``."""
    try:
        repo = web_root.resolve().parents[4]  # <repo>/packages/orange-server/src/orange_server/static
        built = (web_root / _INDEX).stat().st_mtime
    except (IndexError, OSError):
        return False
    if not (repo / "web" / "app" / "src").is_dir():
        return False
    for source in (repo / "web" / "app" / "src", repo / "web" / "sdk" / "src", repo / "content" / "locales"):
        for folder, dirs, files in os.walk(source):
            dirs[:] = [d for d in dirs if d != "__tests__"]
            for name in files:
                try:
                    if os.stat(os.path.join(folder, name)).st_mtime > built:
                        return True
                except OSError:
                    continue
    return False


def missing_page(locale: str) -> str:
    title = html.escape(t("server.web_missing.title", locale))
    body = html.escape(t("server.web_missing.body", locale))
    hint = html.escape(t("server.web_missing.cli_hint", locale))
    lang = "zh-CN" if locale == "zh-CN" else "en"
    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer"><title>{title}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:40rem;margin:4rem auto;padding:0 1rem;line-height:1.5}}
code{{background:#8881;padding:.1rem .3rem;border-radius:.2rem}}</style></head>
<body><h1>{title}</h1><p>{body}</p><p><code>scripts/build_web.sh</code></p><p>{hint}</p></body></html>
"""


def _resolve(root: Path, rel: str) -> Path | None:
    """File ``rel`` inside ``root`` (symlinks / ``..`` resolved first), or ``None``."""
    if "\x00" in rel:
        return None
    try:
        root_real = root.resolve()
        candidate = (root_real / rel.lstrip("/")).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if candidate != root_real and root_real not in candidate.parents:
        return None
    return candidate if candidate.is_file() else None


_PROBE_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")


def _allowed_methods(request: Request, skip: Callable[[object], bool]) -> set[str]:
    """Methods for which another (non catch-all) route fully matches this request's path.

    Each method is probed with a fresh minimal scope (the live scope carries the catch-all's routing
    state); a route that cannot be probed counts as no match.
    """
    allowed: set[str] = set()
    path = request.scope.get("path", "")
    root_path = request.scope.get("root_path", "")
    routes = [route for route in request.app.router.routes if not skip(route)]
    for method in _PROBE_METHODS:
        probe = {"type": "http", "method": method, "path": path, "root_path": root_path, "headers": []}
        for route in routes:
            try:
                match, _ = route.matches(dict(probe))
            except Exception:  # pragma: no cover - defensive: unknown route types
                continue
            if match is Match.FULL:
                allowed.add(method)
                break
    if "GET" in allowed:
        allowed.add("HEAD")
    return allowed


def web_router(web_root: Path) -> APIRouter:
    """Catch-all route for every method; register it after every API router."""
    router = APIRouter(include_in_schema=False)

    def is_catch_all(route: object) -> bool:
        return getattr(route, "original_router", None) is router or getattr(route, "endpoint", None) is serve

    async def serve(request: Request, full_path: str = "") -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            allowed = _allowed_methods(request, is_catch_all)
            if allowed and request.method not in allowed:
                return error_response(
                    405,
                    "method_not_allowed",
                    f"{request.method} is not allowed for /{full_path}",
                    {"allowed": sorted(allowed)},
                    headers={"Allow": ", ".join(sorted(allowed))},
                )
            return error_response(404, "not_found", f"no API route {request.method} /{full_path}")
        if request.method not in ("GET", "HEAD"):
            return error_response(405, "method_not_allowed", f"{request.method} is not allowed here")
        if full_path and full_path != _INDEX:
            found = _resolve(web_root, full_path)
            if found is not None and found.name != ".gitkeep":
                cache = _IMMUTABLE if full_path.startswith("assets/") else _REVALIDATE
                return FileResponse(found, headers={"Cache-Control": cache})
            if full_path.startswith("assets/") or "." in full_path.rsplit("/", 1)[-1]:
                return error_response(404, "not_found", "file not found")
        index = _resolve(web_root, _INDEX)
        if index is not None:
            return FileResponse(index, media_type="text/html", headers={"Cache-Control": _REVALIDATE})
        locale = pick_locale(request.headers.get("accept-language"))
        return HTMLResponse(missing_page(locale), status_code=200, headers={"Cache-Control": _REVALIDATE})

    methods = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]
    router.add_api_route("/", serve, methods=methods)
    router.add_api_route("/{full_path:path}", serve, methods=methods)
    return router
