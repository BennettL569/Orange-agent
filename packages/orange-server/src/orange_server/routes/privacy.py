"""Privacy (plan §5.18): the data-flow report and the local crash reports.

* ``GET /privacy/dataflow?workspace=`` — :func:`orange_core.privacy.dataflow.data_flow` for the app
  configuration and, with ``workspace``, that project's ``orange.toml`` (literature mode, privacy
  modes, project routing). Stable keys only; the clients render labels from the ``privacy`` catalog.
* ``GET /crash-reports``, ``GET /crash-reports/{id}``, ``DELETE /crash-reports`` — the scrubbed
  reports :mod:`orange_core.privacy.crash` keeps on this computer when ``[telemetry] crash_reports``
  is on (``PATCH /config``). Nothing is ever sent anywhere.
* ``GET /permissions?workspace=`` — the chat agent's permission settings (plan D1′; ``[permissions]``):
  app and project levels, the effective policy and each tool's decision per mode.

All routes sit behind the same authentication and Host / Origin checks as every other route.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Path, Query
from orange_core.mirrors import effective_mirrors, read_install_record
from orange_core.privacy.crash import clear_crash_reports, list_crash_reports, read_crash_report
from orange_core.privacy.dataflow import data_flow

from orange_server.routes import StateDep, items
from orange_server.routes.models import catalog_for

router = APIRouter(tags=["privacy"])


@router.get("/privacy/dataflow")
def get_dataflow(
    state: StateDep,
    workspace: Annotated[
        str | None, Query(description="Workspace id: include the project's settings")
    ] = None,
) -> dict[str, Any]:
    """Every feature that can contact something outside this computer: hosts, what is sent, when, and
    whether it is active, off (with the reason) or refused by a project privacy mode."""
    app = state.app_config
    project = state.workspaces.get(workspace).workspace.config if workspace else None
    record = read_install_record(state.settings.home)
    mirrors = effective_mirrors(app, record)
    report = data_flow(app, project, catalog=catalog_for(state), mirrors=mirrors, install_record=record)
    return {"workspace": workspace, **report.model_dump(mode="json")}


@router.get("/crash-reports")
def get_crash_reports(state: StateDep) -> dict[str, Any]:
    """Local crash reports, newest first, and whether recording is on."""
    reports = list_crash_reports(home=state.settings.home)
    return items(
        [r.model_dump(mode="json") for r in reports],
        enabled=state.app_config.telemetry.crash_reports,
        directory="~/.orange/crash-reports",
    )


@router.get("/crash-reports/{report_id}")
def get_crash_report(
    state: StateDep,
    report_id: Annotated[str, Path(description="Report id (12 hex characters)", max_length=64)],
) -> dict[str, Any]:
    """One report (404 ``privacy.crash_report_not_found``)."""
    return read_crash_report(report_id, home=state.settings.home).model_dump(mode="json")


@router.delete("/crash-reports")
def delete_crash_reports(state: StateDep) -> dict[str, Any]:
    """Delete every local crash report."""
    return {"removed": clear_crash_reports(home=state.settings.home)}


@router.get("/permissions")
def get_permissions(
    state: StateDep,
    workspace: Annotated[
        str | None, Query(description="Workspace id: include the project's overrides")
    ] = None,
) -> dict[str, Any]:
    """What the chat agent may do without asking: the app settings, the project's overrides, the
    effective policy, problems (rules naming unknown tools: side-effect tools are then denied) and
    every tool with its decision under each mode. Edits go through ``PATCH /config`` and
    ``PATCH /workspaces/{ws}/config`` (key ``permissions``)."""
    from orange_capabilities.permissions import tool_table

    from orange_server.approvals import REVIEWER_ROLE, workspace_policy

    app = state.app_config
    project = state.workspaces.get(workspace).workspace.config if workspace else None
    policy = workspace_policy(app, project)
    project_section = project.permissions if project is not None else None
    reviewer_routed = bool(
        (project is not None and project.models.roles.get(REVIEWER_ROLE))
        or app.models.roles.get(REVIEWER_ROLE)
    )
    return {
        "workspace": workspace,
        "app": app.permissions.model_dump(mode="json"),
        "project": project_section.model_dump(mode="json") if project_section is not None else None,
        "effective": policy.as_json(),
        "project_may_relax": app.permissions.project_may_relax,
        "ignored_project_settings": list(policy.ignored),
        "problems": list(policy.problems),
        "reviewer_routed": reviewer_routed,
        "tools": tool_table(policy, role="chat"),
    }
