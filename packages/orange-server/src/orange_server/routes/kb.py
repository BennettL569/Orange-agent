"""The knowledge base (plan §5.8, §D8).

* ``GET /kb`` — knowledge packs of every layer.
* ``POST /kb`` — add a pack folder (``kind="pack"``), Markdown / text / PDF files or folders of them
  (``kind="files"``), or let Orange decide (``kind="auto"``: a folder with ``kbpack.toml`` is a pack) to the
  ``user`` layer (``~/.orange/knowledge``) or the ``project`` layer (``<workspace>/knowledge``). With a
  workspace the change is indexed in the background right away (``"indexing": true``); otherwise on
  the next refresh. ``path`` is a file or folder on this machine chosen by the (authenticated) user.
* ``GET /kb/status?workspace=`` — index health per layer, the embedder / reranker wiring, the last
  background refresh.
* ``POST /kb/refresh`` — refresh (``rebuild``: from scratch) now; ``wait`` returns the report, else
  ``202`` while it runs in the background.
* ``GET / POST / DELETE /workspaces/{ws}/chat/{thread}/attachments[/{name}]`` — files attached to one chat
  conversation (the ``session`` layer, :mod:`orange_core.kb.session`): searchable by that
  conversation's agent only, dropped when the user starts a new conversation (``DELETE`` without a
  name) or after a day without use. ``POST`` takes the file as base64 (``name`` + ``content_base64``)
  or a ``path`` on this machine.
"""

from __future__ import annotations

import base64
import binascii
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from orange_core.errors import BudgetExceeded, PriceUnknown, ValidationFailed
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, LocalPath, StateDep, items
from orange_server.state import AppState

router = APIRouter(tags=["knowledge"])

#: Largest base64 attachment body (the security middleware caps every request at 16 MiB).
_MAX_BASE64_CHARS = 14 * 1024 * 1024


class AddPackRequest(BaseModel):
    path: LocalPath = Field(description="A pack folder (or its kbpack.toml), a file, or a folder of files")
    scope: Literal["user", "project"] = "project"
    workspace: str | None = Field(default=None, description="Workspace id (required for scope=project)")
    replace: bool = Field(default=False, description="Packs: replace an installed pack with the same id")
    kind: Literal["auto", "pack", "files"] = Field(
        default="auto", description="auto: a folder with kbpack.toml is a pack, anything else is files"
    )
    subdir: str | None = Field(default=None, max_length=512, description="Files: a folder inside the layer")
    overwrite: bool = Field(default=False, description="Files: replace different files of the same name")


class RefreshRequest(BaseModel):
    workspace: str | None = Field(
        default=None, description="Workspace id (else the user and built-in layers)"
    )
    rebuild: bool = Field(default=False, description="Rebuild every index from scratch")
    wait: bool = Field(default=False, description="Wait for the refresh and return its report")
    locale: str | None = Field(default=None, max_length=16, description="Language of the report's texts")


class AttachRequest(BaseModel):
    name: str | None = Field(default=None, max_length=255, description="File name (with content_base64)")
    content_base64: str | None = Field(default=None, max_length=_MAX_BASE64_CHARS)
    path: LocalPath | None = Field(default=None, description="Or a file on this machine")
    overwrite: bool = Field(default=False, description="Replace a different attached file of the same name")


def pack_json(pack: Any, locale: str | None = None) -> dict[str, Any]:
    manifest = pack.manifest
    return {
        "id": manifest.id,
        "name": manifest.name,
        "version": manifest.version,
        "description": manifest.description.get(locale) if hasattr(manifest.description, "get") else None,
        "license": manifest.license,
        "source": manifest.source,
        "layer": pack.layer.value,
        "path": str(pack.path),
        "relpath": pack.relpath,
        "files": pack.files,
        "content_sha256": pack.content_sha256,
    }


def _knowledge_base(state: AppState, workspace: str | None) -> Any:
    """The workspace's live knowledge base (its embedder and reranker), or the user + built-in layers."""
    from orange_server.knowledge import home_knowledge_base, knowledge_base_for

    if workspace:
        return knowledge_base_for(state.workspaces.get(workspace), state)
    return home_knowledge_base(state)


def _status_json(kb: Any, locale: str | None) -> list[dict[str, Any]]:
    out = []
    for status in kb.status():
        data = status.model_dump(mode="json")
        data["label"] = _layer_label(status.layer.value, locale)
        out.append(data)
    return out


def _layer_label(layer: str, locale: str | None) -> str:
    from orange_core.i18n import t

    return t(f"kb.layer.{layer}", locale)


def _report_json(report: Any, locale: str | None) -> dict[str, Any]:
    return {
        "changed": report.changed,
        "totals": report.totals(),
        "summary": report.summary(locale),
        "problems": [
            {
                "code": p.code.value,
                "layer": p.layer.value if p.layer else None,
                "path": p.path,
                "message": p.localized(locale),
            }
            for p in report.all_problems()
        ],
        "lock_written": report.lock_written,
    }


@router.get("/kb")
def list_packs(
    state: StateDep,
    workspace: Annotated[str | None, Query(description="Include the project layer of this workspace")] = None,
    locale: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    kb = _knowledge_base(state, workspace)
    loc = locale or state.app_config.locale.ui_locale
    return items([pack_json(p, loc) for p in kb.list_packs()], layers=[layer.value for layer in kb.layers()])


@router.post("/kb", status_code=201)
async def add_pack(
    state: StateDep, actor: ActorDep, body: Annotated[AddPackRequest, Body()]
) -> dict[str, Any]:
    loc = state.app_config.locale.ui_locale
    kb = await run_in_threadpool(_knowledge_base, state, body.workspace)
    kind = body.kind
    if kind == "auto":
        kind = "pack" if await run_in_threadpool(_is_pack, body.path) else "files"
    if kind == "pack":
        info = await run_in_threadpool(
            lambda: kb.add_pack(body.path, body.scope, replace=body.replace, actor=actor)
        )
        out: dict[str, Any] = {"kind": "pack", **pack_json(info, loc)}
    else:
        added = await run_in_threadpool(
            lambda: kb.add_files(
                [body.path], body.scope, subdir=body.subdir, overwrite=body.overwrite, actor=actor
            )
        )
        root = kb.layer_root(body.scope)
        out = {
            "kind": "files",
            "layer": body.scope,
            "files": [p.relative_to(root).as_posix() if root is not None else p.name for p in added],
        }
    out["indexing"] = await _refresh_soon(state, body.workspace)
    return out


def _is_pack(path: str) -> bool:
    """``kind="auto"``: a pack folder or its manifest — or nothing at all, which stays the error it was
    before files could be added (``kb.pack_invalid``)."""
    from orange_core.kb.model import MANIFEST_FILE

    source = Path(path).expanduser()
    if not source.exists():
        return True
    return source.name == MANIFEST_FILE or (source.is_dir() and (source / MANIFEST_FILE).is_file())


async def _refresh_soon(state: AppState, workspace: str | None) -> bool:
    """Index a workspace's knowledge base in the background now (single-flight)."""
    if not workspace:
        return False
    kb = await run_in_threadpool(_knowledge_base, state, workspace)
    await kb.refresh_if_needed(wait_s=0)
    return True


@router.get("/kb/status")
async def kb_status(
    state: StateDep,
    workspace: Annotated[
        str | None, Query(description="Workspace id (else the user and built-in layers)")
    ] = None,
    locale: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    loc = locale or state.app_config.locale.ui_locale
    kb = await run_in_threadpool(_knowledge_base, state, workspace)
    layers = await run_in_threadpool(_status_json, kb, loc)
    out: dict[str, Any] = {
        "workspace": workspace,
        "layers": layers,
        "refreshing": bool(getattr(kb, "refreshing", False)),
        "stale": [layer.value for layer in await run_in_threadpool(kb.stale_layers)] if workspace else [],
        "last_refresh_at": getattr(kb, "last_refresh_at", None),
        "last_error": getattr(kb, "last_error", None),
        # next automatic retry of a failed layer or of vectors the embedding model did not return
        "retry_at": getattr(kb, "next_retry_at", None),
        "last_report": _report_json(kb.last_report, loc) if getattr(kb, "last_report", None) else None,
    }
    from orange_server.knowledge import home_wiring, wiring_for, wiring_json

    if workspace:
        ow = await run_in_threadpool(state.workspaces.get, workspace)
        out.update(wiring_json(await run_in_threadpool(wiring_for, ow, state), loc))
    else:
        out.update(wiring_json(await run_in_threadpool(home_wiring, state), loc))
    return out


@router.post("/kb/refresh", responses={202: {"description": "Refresh started in the background"}})
async def kb_refresh(state: StateDep, actor: ActorDep, body: Annotated[RefreshRequest, Body()]) -> Any:
    loc = body.locale or state.app_config.locale.ui_locale
    try:
        if body.workspace:
            from orange_server.knowledge import refresh_workspace

            ow = await run_in_threadpool(state.workspaces.get, body.workspace)
            report = await refresh_workspace(
                ow,
                state,
                rebuild=body.rebuild,
                wait_s=None if body.wait else 0,
                actor=actor,
            )
        else:
            kb = await run_in_threadpool(_knowledge_base, state, None)
            report = await kb.refresh_now(rebuild=body.rebuild, actor=actor)
    except (BudgetExceeded, PriceUnknown) as exc:
        from orange_core.i18n import error_message

        from orange_server.errors import error_response

        return error_response(
            exc.http_status,
            exc.code,
            error_message(exc.code, loc, **exc.details),
            exc.details,
        )
    if body.wait or not body.workspace:
        return _report_json(report, loc)
    return JSONResponse({"started": True}, status_code=202)


# --- chat attachments (the session layer) -------------------------------------------------------


def _attachments_json(ow: Any, thread: str) -> dict[str, Any]:
    from orange_core.kb.session import (
        MAX_SESSION_BYTES,
        MAX_SESSION_FILE_BYTES,
        MAX_SESSION_FILES,
        list_attachments,
    )

    found = list_attachments(ow.workspace, thread)
    return items(
        [a.model_dump(mode="json") for a in found],
        limits={
            "files": MAX_SESSION_FILES,
            "file_bytes": MAX_SESSION_FILE_BYTES,
            "total_bytes": MAX_SESSION_BYTES,
        },
    )


@router.get("/workspaces/{ws}/chat/{thread}/attachments")
async def list_chat_attachments(state: StateDep, ws: str, thread: str) -> dict[str, Any]:
    from orange_core.kb.session import validate_session_id

    validate_session_id(thread)
    ow = await run_in_threadpool(state.workspaces.get, ws)
    return await run_in_threadpool(_attachments_json, ow, thread)


@router.post("/workspaces/{ws}/chat/{thread}/attachments", status_code=201)
async def add_chat_attachment(
    state: StateDep, ws: str, thread: str, body: Annotated[AttachRequest, Body()]
) -> dict[str, Any]:
    from orange_core.kb.session import add_attachment, validate_session_id

    validate_session_id(thread)
    ow = await run_in_threadpool(state.workspaces.get, ws)
    if body.content_base64 is not None:
        if not body.name:
            raise ValidationFailed("name is required with content_base64", details={"field": "name"})
        try:
            data = base64.b64decode(body.content_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValidationFailed(
                "content_base64 is not valid base64", details={"field": "content_base64"}
            ) from exc
        name = body.name
    elif body.path is not None:
        data = await run_in_threadpool(_read_capped, Path(body.path))
        name = body.name or Path(body.path).name
    else:
        raise ValidationFailed("give content_base64 or path", details={"field": "content_base64"})
    info = await run_in_threadpool(
        lambda: add_attachment(ow.workspace, thread, name, data, overwrite=body.overwrite)
    )
    kb = (await run_in_threadpool(_knowledge_base, state, ws)).with_session(thread)
    await kb.refresh_if_needed(wait_s=0)
    return {**info.model_dump(mode="json"), "indexing": True}


def _read_capped(path: Path) -> bytes:
    from orange_core.kb.session import MAX_SESSION_FILE_BYTES, SessionAttachmentRejected

    path = path.expanduser()
    if not path.is_absolute() or not path.is_file():
        raise ValidationFailed("path must be an existing file", details={"field": "path"})
    if path.stat().st_size > MAX_SESSION_FILE_BYTES:
        raise SessionAttachmentRejected(
            f"{path.name} is larger than {MAX_SESSION_FILE_BYTES} bytes",
            details={"reason": "too_large", "name": path.name, "max": MAX_SESSION_FILE_BYTES},
        )
    return path.read_bytes()


@router.delete("/workspaces/{ws}/chat/{thread}/attachments/{name}", status_code=204)
async def remove_chat_attachment(state: StateDep, ws: str, thread: str, name: str) -> None:
    from orange_core.kb.session import remove_attachment, validate_session_id

    validate_session_id(thread)
    ow = await run_in_threadpool(state.workspaces.get, ws)
    await run_in_threadpool(remove_attachment, ow.workspace, thread, name)


@router.delete("/workspaces/{ws}/chat/{thread}/attachments", status_code=204)
async def drop_chat_attachments(state: StateDep, ws: str, thread: str) -> None:
    """End the session's knowledge: every attached file and its index are deleted."""
    from orange_core.kb.session import drop_session, validate_session_id

    validate_session_id(thread)
    ow = await run_in_threadpool(state.workspaces.get, ws)
    await run_in_threadpool(drop_session, ow.workspace, thread)
    kb = await run_in_threadpool(_knowledge_base, state, ws)
    kb.forget_session(thread)
