#!/usr/bin/env python3
"""Shared helper of the paid eval workflows of plan §5.14 (evals-weekly.yml, the real-model-smoke job
of nightly.yml, evals-pr.yml). Stdlib only.

    python3 .github/scripts/evals_weekly.py preflight --config ORANGE_HOME/config.toml [--profile P]
    python3 .github/scripts/evals_weekly.py budget --out-dir DIR [--workflow W] [--no-baseline]
    python3 .github/scripts/evals_weekly.py report --results DIR --archive DIR [--harness-exit N] [...]
    python3 .github/scripts/evals_weekly.py ledger --archive DIR --workflow W [--summary PATH ...]
        [--cost-usd X] --estimate-usd E
    python3 .github/scripts/evals_weekly.py --self-test

preflight
    Is the real run configured? Reads the model configuration the run will use (the
    ``~/.orange/config.toml`` written from a repository variable) and which ``ORANGE_SECRET_<ID>``
    repository secrets are set. The workflow passes only ``HAS_ORANGE_SECRET_<ID>=true|false`` to this
    step, never the key values. Not configured (no configuration, no key, a routed provider whose
    secret is not set) means ``configured=false`` and exit 0: the run is skipped. Misconfigured
    (invalid TOML, a route to a provider that is undefined, disabled or local, or a key id the workflow
    does not pass) means exit 1. ``--profile weekly|smoke|pr`` (default weekly) selects the variable
    named in messages, the roles warned about when unrouted, and the summary title / workflow name.
budget
    One monthly eval budget for ALL paid eval workflows (PAID_WORKFLOWS). Adds up what every registry
    workflow's earlier runs in the current UTC month spent: the ``charge_usd`` of their
    ``<prefix>-summary`` artifact's ``ledger.json``. A run that started the paid step
    (``<prefix>-started`` artifact) but left no ledger (cancelled, timed out, runner lost) is charged
    its own workflow's estimate: max(registry default, the most expensive measured charge of that
    workflow this month); for the current workflow the configured estimate variable replaces the
    registry default. This run is allowed only if spent + estimate <= the monthly budget. With a
    baseline (weekly only, unless ``--no-baseline``) the step also fetches the newest ``summary.json``
    of a full real run on the default branch as the ``--baseline`` of this run. It fails closed: if the
    earlier runs cannot be read, the run does not start and the step fails. A workflow's run list may
    return 404 (it has never run, or is not yet on this branch): that is counted as zero runs, but only
    accepted if at least one other registry workflow's run list was read successfully in the same pass
    (proving the token and endpoint work); if every workflow 404s, the guard fails closed.
report
    Job summary from ``summary.json`` (not ``summary.md``, which quotes gold items), plus the
    ``ledger.json`` the next guard reads. Exit 1 (red run) when the eval produced no summary, a set
    errored, or the harness reported a regression against the baseline. Failing absolute gates are
    annotated by ``evals/run.py`` itself and do not fail the job; they are the known state, and the
    PR gate tracks them.
ledger
    The ``ledger.json`` of a paid run that has no evals/run.py summary (nightly smoke, PR gate): the
    charge is the summed cost of the given ``summary.json`` files plus ``--cost-usd``, or the estimate
    when nothing is known. Shares the charge logic with ``report``.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, Protocol

WORKFLOW_FILE = "evals-weekly.yml"
STARTED_ARTIFACT = "evals-weekly-started"
ARCHIVE_ARTIFACT = "evals-weekly-summary"
SECRET_PREFIX = "ORANGE_SECRET_"
HAS_PREFIX = "HAS_"

#: Every paid eval workflow: file -> (artifact prefix, default per-run estimate CNY). One monthly
#: budget (ORANGE_EVALS_MONTHLY_BUDGET_CNY) is shared by all of them; a paid run's artifacts are
#: ``<prefix>-started`` (marker) and ``<prefix>-summary`` (holds ``ledger.json``).
PAID_WORKFLOWS: dict[str, tuple[str, float]] = {
    "evals-weekly.yml": ("evals-weekly", 30.0),
    "nightly.yml": ("nightly-smoke", 3.0),
    "evals-pr.yml": ("evals-pr", 15.0),
}

#: The repository variable each workflow's step passes as RUN_ESTIMATE_CNY (named in error messages).
ESTIMATE_VARIABLES = {
    "evals-weekly.yml": "ORANGE_EVALS_RUN_ESTIMATE_CNY",
    "nightly.yml": "ORANGE_SMOKE_RUN_ESTIMATE_CNY",
    "evals-pr.yml": "ORANGE_EVALS_PR_RUN_ESTIMATE_CNY",
}

#: Roles the gold sets need (``evals/orange_evals/runners``); unrouted ones make the harness skip the set.
EVAL_ROLES = {
    "direction_clarifier": "ask-or-not",
    "novelty_critic": "the novelty critic (novelty-prior critic metrics, novelty-fresh)",
    "judge": "score-stability (judge panel)",
}
#: Weekly = the eval roles plus the venue-tier assessor (Gap 4).
WEEKLY_ROLES = {**EVAL_ROLES, "venue_assessor": "venue-tier"}
#: The roles a direction analysis and a quick point verification use (orange_core.explore.pipelines:
#: analyze_direction_pipeline, _verify_body — scout expansion, critic screen, judge panel, venue fit).
SMOKE_ROLES = {
    "direction_clarifier": "the direction analysis",
    "literature_scout": "the search-term expansion of the point verification",
    "novelty_critic": "the novelty screen of the point verification",
    "judge": "the judge panel (scoring and reasoning verification)",
    "venue_assessor": "the venue fit of the point verification",
}
#: The roles of the default PR sets (ask-or-not, score-stability, novelty-fresh).
PR_ROLES = dict(EVAL_ROLES)

#: preflight --profile: the variable named in messages, the roles warned about when unrouted, the
#: summary title and the workflow named in "not passed by the workflow" messages.
PROFILES: dict[str, dict[str, Any]] = {
    "weekly": {
        "variable": "ORANGE_EVALS_CONFIG_TOML",
        "roles": WEEKLY_ROLES,
        "title": "Weekly full eval (plan §5.14)",
        "workflow": "evals-weekly.yml",
    },
    "smoke": {
        "variable": "ORANGE_SMOKE_CONFIG_TOML",
        "roles": SMOKE_ROLES,
        "title": "Nightly real-model smoke (plan §5.14)",
        "workflow": "nightly.yml",
    },
    "pr": {
        "variable": "ORANGE_EVALS_PR_CONFIG_TOML",
        "roles": PR_ROLES,
        "title": "Real-model regression gate (plan §5.14)",
        "workflow": "evals-pr.yml",
    },
}

DEFAULT_BUDGET_CNY = 300.0  # plan §5.14: monthly eval budget, e.g. 300-800 RMB
DEFAULT_RUN_ESTIMATE_CNY = 30.0
DEFAULT_USD_TO_CNY = 7.2  # orange_core.config.BudgetSection.usd_to_cny default
DEFAULT_TOLERANCE = 0.05  # evals/README.md: sampling noise of real runs until M0 calibrates it
MAX_ARTIFACT_BYTES = 5_000_000
MAX_RUN_PAGES = 5
BASELINE_MAX_AGE_DAYS = 90  # = artifact retention in evals-weekly.yml
EPS = 1e-9


# --------------------------------------------------------------------------------------------
# GitHub Actions I/O
# --------------------------------------------------------------------------------------------


def _gh_escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def annotate(level: str, title: str, message: str) -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::{level} title={title}::{_gh_escape(message)}")
    else:
        print(f"{level.upper()}: {message}")


def set_outputs(**values: Any) -> None:
    lines = [f"{k}={_one_line('' if v is None else v)}" for k, v in values.items()]
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    else:
        for line in lines:
            print(f"output {line}")


def write_summary(text: str) -> None:
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text if text.endswith("\n") else text + "\n")


def _number(raw: str | None, default: float, name: str, *, minimum: float = 0.0) -> float:
    """A repository variable as a number (empty = default); raises ValueError naming the variable."""
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw.strip()!r}") from None
    if value != value or value < minimum:  # NaN or below the minimum
        raise ValueError(f"{name} must be >= {minimum:g}, got {raw.strip()!r}")
    return value


def _fmt(v: Any) -> str:
    if v is None:
        return "–"
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


# --------------------------------------------------------------------------------------------
# preflight: model configuration + which provider keys are set
# --------------------------------------------------------------------------------------------


def env_name(key_ref: str) -> str:
    """Same rule as ``orange_core.secrets.env_var_name``: ``"openai.main"`` -> ``ORANGE_SECRET_OPENAI_MAIN``."""
    return SECRET_PREFIX + re.sub(r"[^A-Za-z0-9]", "_", key_ref).upper()


def passed_secrets(environ: Mapping[str, str]) -> dict[str, bool]:
    """``HAS_ORANGE_SECRET_<ID>=true|false`` -> ``{"ORANGE_SECRET_<ID>": bool}`` (the names the workflow passes)."""
    prefix = HAS_PREFIX + SECRET_PREFIX
    return {
        k[len(HAS_PREFIX) :]: v.strip().lower() == "true" for k, v in environ.items() if k.startswith(prefix)
    }


@dataclass
class Preflight:
    configured: bool = False
    errors: list[str] = field(default_factory=list)
    """Misconfiguration: the step fails."""
    skip: list[str] = field(default_factory=list)
    """Not configured (yet): the run is skipped, the step passes."""
    warnings: list[str] = field(default_factory=list)
    rows: list[tuple[str, str, str, str]] = field(default_factory=list)
    """(provider, routed as, secret, status) for the job summary."""
    roles: dict[str, Any] = field(default_factory=dict)
    panels: dict[str, Any] = field(default_factory=dict)


def _provider_of(ref: Any) -> str | None:
    if not isinstance(ref, str) or ":" not in ref:
        return None
    provider = ref.split(":", 1)[0].strip()
    return provider or None


def preflight(config_text: str | None, secrets: Mapping[str, bool], *, profile: str = "weekly") -> Preflight:
    prof = PROFILES[profile]
    variable = str(prof["variable"])
    workflow = str(prof["workflow"])
    role_map: dict[str, str] = prof["roles"]  # type: ignore[assignment]
    p = Preflight()
    if not config_text or not config_text.strip():
        p.skip.append(
            f"no model configuration: the repository variable {variable} is not set "
            "(the ~/.orange/config.toml of the run; docs/dev/CI.md §2)"
        )
        return p
    try:
        import tomllib
    except ImportError:  # Python < 3.11
        p.errors.append("preflight needs Python >= 3.11 (tomllib)")
        return p
    try:
        cfg = tomllib.loads(config_text)
    except tomllib.TOMLDecodeError as exc:
        p.errors.append(f"{variable} is not valid TOML: {exc}")
        return p
    providers = cfg.get("providers") or {}
    models = cfg.get("models") or {}
    if not isinstance(providers, dict) or not isinstance(models, dict):
        p.errors.append(f"{variable}: [providers] and [models] must be tables")
        return p
    roles, panels, fallbacks = (models.get(k) or {} for k in ("roles", "panels", "fallbacks"))
    if not all(isinstance(x, dict) for x in (roles, panels, fallbacks)):
        p.errors.append(f"{variable}: [models.roles], [models.panels], [models.fallbacks] must be tables")
        return p
    p.roles, p.panels = dict(roles), dict(panels)

    required: dict[str, list[str]] = {}
    optional: dict[str, list[str]] = {}

    def add(ref: Any, where: str, target: dict[str, list[str]]) -> None:
        provider = _provider_of(ref)
        if provider is None:
            p.errors.append(f"{where} = {ref!r} is not a 'provider:model' reference")
            return
        target.setdefault(provider, []).append(where)

    for role, ref in roles.items():
        add(ref, f"models.roles.{role}", required)
    for name, refs in panels.items():
        for ref in refs if isinstance(refs, list) else [refs]:
            add(ref, f"models.panels.{name}", required)
    for role, refs in fallbacks.items():
        for ref in refs if isinstance(refs, list) else [refs]:
            add(ref, f"models.fallbacks.{role}", optional)

    # A providers-only config (no [models.roles]/[models.panels]) is a SKIP, not a run with defaults:
    # Orange has no built-in role routing (orange_core.models.routing.resolve_role raises
    # models.role_unset when nothing is configured), so the harness would skip every LLM set. For the pr
    # profile we still check that every enabled hosted provider has its secret, then skip.
    providers_only = profile == "pr" and not required and bool(providers)
    if providers_only:
        for provider in sorted(providers):
            cfg_p = providers.get(provider)
            if not isinstance(cfg_p, dict) or cfg_p.get("enabled", True) is False:
                continue
            if cfg_p.get("kind") == "local":
                continue
            name = env_name(str(cfg_p.get("key_ref") or provider))
            if name not in secrets:
                p.errors.append(
                    f"provider {provider!r} reads its key from {name}, which {workflow} does not pass: "
                    "use a documented provider id / key id (docs/dev/CI.md §2) or add the secret to the workflow"
                )
                p.rows.append((provider, "providers only (no routing)", name, "not passed by the workflow"))
            elif not secrets[name]:
                p.rows.append((provider, "providers only (no routing)", name, "**not set**"))
            else:
                p.rows.append((provider, "providers only (no routing)", name, "set"))
        p.skip.append(
            f"{variable} routes no model ([models.roles] and [models.panels] are empty). Orange has no "
            "built-in role routing (orange_core.models.routing.resolve_role raises models.role_unset), "
            "so the LLM sets would be skipped: route the roles to measure them."
        )
        p.configured = not p.errors and not p.skip
        return p

    if not required:
        p.skip.append(f"{variable} routes no model ([models.roles] and [models.panels] are empty)")
    for role, what in role_map.items():
        if role not in roles and role not in panels:
            p.warnings.append(f"role {role} is not routed: the harness skips {what}")
    if "judge" in roles and "judge" not in panels:
        p.warnings.append("[models.panels] judge is not set: score-stability needs a panel of >= 3 models")

    missing: list[str] = []
    for provider in sorted({**optional, **required}):
        is_required = provider in required
        used = ", ".join(sorted(set(required.get(provider, []) + optional.get(provider, []))))
        problems = p.errors if is_required else p.warnings
        cfg_p = providers.get(provider)
        if not isinstance(cfg_p, dict):
            problems.append(
                f"{used} routes to provider {provider!r}, which has no [providers.{provider}] table"
            )
            p.rows.append((provider, used, "–", "undefined"))
            continue
        if cfg_p.get("enabled", True) is False:
            problems.append(f"provider {provider!r} is disabled but routed ({used})")
            p.rows.append((provider, used, "–", "disabled"))
            continue
        if cfg_p.get("kind") == "local":
            problems.append(
                f"provider {provider!r} is a local runtime ({used}); a hosted runner has no local models"
            )
            p.rows.append((provider, used, "–", "local"))
            continue
        name = env_name(str(cfg_p.get("key_ref") or provider))
        if name not in secrets:
            problems.append(
                f"provider {provider!r} reads its key from {name}, which {workflow} does not pass: "
                "use a documented provider id / key id (docs/dev/CI.md §2) or add the secret to the workflow"
            )
            p.rows.append((provider, used, name, "not passed by the workflow"))
        elif not secrets[name]:
            if is_required:
                missing.append(name)
            else:
                p.warnings.append(f"repository secret {name} is not set: fallback route(s) {used} will fail")
            p.rows.append((provider, used, name, "**not set**"))
        else:
            p.rows.append((provider, used, name, "set"))
    if missing:
        p.skip.append("repository secret(s) not set: " + ", ".join(missing))
    p.configured = not p.errors and not p.skip
    return p


def render_preflight(p: Preflight, *, profile: str = "weekly") -> str:
    prof = PROFILES[profile]
    variable = str(prof["variable"])
    lines = [f"## {prof['title']}: configuration", ""]
    if p.rows:
        lines += ["| provider | routed as | secret | status |", "|---|---|---|---|"]
        lines += [f"| {a} | {b} | `{c}` | {d} |" for a, b, c, d in p.rows]
        lines.append("")
    if p.roles:
        lines.append("Roles: " + ", ".join(f"`{k}` = `{json.dumps(v)}`" for k, v in sorted(p.roles.items())))
    if p.panels:
        lines.append(
            "Panels: " + ", ".join(f"`{k}` = `{json.dumps(v)}`" for k, v in sorted(p.panels.items()))
        )
    if p.roles or p.panels:
        lines.append("")
    for title, items in (("Misconfigured", p.errors), ("Skipped", p.skip), ("Warnings", p.warnings)):
        if items:
            lines += [f"**{title}**", ""] + [f"- {i}" for i in items] + [""]
    if p.configured:
        lines += ["Configured: the budget guard decides whether the run starts.", ""]
    elif not p.errors:
        lines += [
            "**The real run is skipped** (nothing is installed, no API is called). Set it up as described "
            f"in docs/dev/CI.md §2 (repository variable `{variable}`, secrets "
            "`ORANGE_SECRET_<PROVIDER ID>`).",
            "",
        ]
    return "\n".join(lines) + "\n"


def cmd_preflight(ns: argparse.Namespace) -> int:
    profile = ns.profile
    prof = PROFILES[profile]
    path = Path(ns.config)
    text = path.read_text(encoding="utf-8") if path.is_file() else None
    p = preflight(text, passed_secrets(os.environ), profile=profile)
    write_summary(render_preflight(p, profile=profile))
    title = str(prof["title"])
    for e in p.errors:
        annotate("error", f"{title} configuration", e)
    level = "warning" if any(passed_secrets(os.environ).values()) else "notice"
    for s in p.skip:
        annotate(level, f"{title} skipped", s)
    for w in p.warnings:
        annotate("warning", f"{title} configuration", w)
    set_outputs(configured="true" if p.configured else "false")
    return 1 if p.errors else 0


# --------------------------------------------------------------------------------------------
# budget guard + baseline
# --------------------------------------------------------------------------------------------


class Api(Protocol):
    def runs(self, page: int) -> list[dict[str, Any]]: ...

    def artifacts(self, run_id: int) -> list[dict[str, Any]]: ...

    def download(self, artifact: dict[str, Any]) -> bytes: ...


class GitHubApi:
    """The REST calls the guard needs (token: ``actions: read``; repository metadata is always readable)."""

    def __init__(self, api_url: str, repo: str, token: str, workflow: str = WORKFLOW_FILE) -> None:
        self.repo_url = f"{api_url.rstrip('/')}/repos/{repo}"
        self.base = f"{self.repo_url}/actions"
        self.token = token
        self.workflow = workflow
        self.runs_not_found = False
        """Set when the run list returned 404 (workflow never run / not on this branch). The budget guard
        accepts that only if another registry workflow's run list was read successfully (see cmd_budget)."""

    def default_branch(self) -> str:
        return str(json.loads(self._get(self.repo_url))["default_branch"])

    def _get(self, url: str) -> bytes:
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "orange-evals-weekly",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        # Not forwarded on redirects: artifact downloads redirect to signed blob-storage URLs.
        req.add_unredirected_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read(MAX_ARTIFACT_BYTES + 1)
        if len(body) > MAX_ARTIFACT_BYTES:
            raise ValueError(f"response larger than {MAX_ARTIFACT_BYTES} bytes: {url}")
        return body

    def runs(self, page: int) -> list[dict[str, Any]]:
        try:
            data = json.loads(
                self._get(f"{self.base}/workflows/{self.workflow}/runs?per_page=100&page={page}")
            )
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                # A workflow that has never run (or is not yet on this branch) returns 404. Count it as
                # zero runs, but flag it: cmd_budget accepts this only if another registry workflow's run
                # list was read successfully in the same pass (proving the token/endpoint work); if every
                # workflow 404s it fails closed. Any other HTTP error (e.g. 403) propagates -> fail closed.
                self.runs_not_found = True
                return []
            raise
        self.runs_not_found = False
        return list(data.get("workflow_runs") or [])

    def artifacts(self, run_id: int) -> list[dict[str, Any]]:
        data = json.loads(self._get(f"{self.base}/runs/{run_id}/artifacts?per_page=100"))
        return list(data.get("artifacts") or [])

    def download(self, artifact: dict[str, Any]) -> bytes:
        if int(artifact.get("size_in_bytes") or 0) > MAX_ARTIFACT_BYTES:
            raise ValueError(f"artifact {artifact.get('name')} is larger than {MAX_ARTIFACT_BYTES} bytes")
        return self._get(str(artifact["archive_download_url"]))


def read_member(blob: bytes | None, name: str) -> dict[str, Any] | None:
    """A JSON object from an artifact zip, read in memory (nothing is extracted to disk)."""
    if not blob:
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            if zf.getinfo(name).file_size > MAX_ARTIFACT_BYTES:
                return None
            data = json.loads(zf.read(name).decode("utf-8"))
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


@dataclass
class Charge:
    run_id: int
    created: datetime
    usd: float | None
    """``None``: no ledger (charged the estimate)."""
    basis: str
    url: str = ""
    workflow: str = WORKFLOW_FILE


@dataclass
class Ledger:
    month: str
    charges: list[Charge] = field(default_factory=list)
    baseline: dict[str, Any] | None = None
    baseline_run: dict[str, Any] | None = None
    baseline_charge_usd: float | None = None


def collect(
    api: Api,
    *,
    current_run_id: int | None,
    default_branch: str,
    now: datetime,
    workflow: str = WORKFLOW_FILE,
    started_artifact: str = STARTED_ARTIFACT,
    archive_artifact: str = ARCHIVE_ARTIFACT,
    want_baseline: bool = True,
) -> Ledger:
    """This month's charges of one workflow's earlier runs, and (optionally) the newest usable baseline
    on the default branch. ``want_baseline`` is True only for the weekly run (``--no-baseline`` off)."""
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    oldest_baseline = now - timedelta(days=BASELINE_MAX_AGE_DAYS)
    out = Ledger(month=month_start.strftime("%Y-%m"))
    for page in range(1, MAX_RUN_PAGES + 1):
        runs = api.runs(page)
        if not runs:
            break
        oldest_on_page: datetime | None = None
        for run in runs:
            created = _parse_time(run.get("created_at"))
            if created is None:
                continue
            oldest_on_page = created if oldest_on_page is None else min(oldest_on_page, created)
            run_id = int(run.get("id") or 0)
            if current_run_id is not None and run_id == current_run_id:
                continue
            in_month = created >= month_start
            want_this_baseline = (
                want_baseline
                and out.baseline is None
                and run.get("head_branch") == default_branch
                and created >= oldest_baseline
            )
            if not (in_month or want_this_baseline):
                continue
            arts = {a.get("name"): a for a in api.artifacts(run_id) if not a.get("expired")}
            archive = arts.get(archive_artifact)
            blob = api.download(archive) if archive else None
            ledger = read_member(blob, "ledger.json")
            charge = ledger.get("charge_usd") if ledger else None
            charge = (
                float(charge) if isinstance(charge, int | float) and not isinstance(charge, bool) else None
            )
            url = str(run.get("html_url") or "")
            if in_month:
                if charge is not None:
                    basis = str(ledger.get("charge_basis") or "ledger") if ledger else "ledger"
                    out.charges.append(Charge(run_id, created, charge, basis, url, workflow))
                elif started_artifact in arts:
                    out.charges.append(
                        Charge(
                            run_id,
                            created,
                            None,
                            "started the evals but left no ledger: the estimate",
                            url,
                            workflow,
                        )
                    )
            if want_this_baseline:
                summary = read_member(blob, "summary.json")
                if summary and summary.get("runtime") == "real" and summary.get("limit") is None:
                    out.baseline, out.baseline_run, out.baseline_charge_usd = summary, run, charge
        if oldest_on_page is not None and oldest_on_page < month_start:
            if out.baseline is not None or oldest_on_page < oldest_baseline or not want_baseline:
                break
    return out


@dataclass
class BudgetDecision:
    allowed: bool
    spent_usd: float
    estimate_usd: float
    budget_usd: float
    estimates: dict[str, float] = field(default_factory=dict)
    """Per-workflow estimate (USD) used to charge that workflow's runs without a ledger."""


def workflow_estimates(
    ledger: Ledger,
    *,
    current_workflow: str,
    configured_estimate_usd: float,
    rate: float,
) -> dict[str, float]:
    """Each workflow's per-run estimate: max(its default, its most expensive measured charge this
    month). For the current workflow the configured estimate variable replaces the registry default,
    and the baseline's cost informs it (weekly)."""
    est: dict[str, float] = {}
    for wf, (_prefix, default_cny) in PAID_WORKFLOWS.items():
        measured = [c.usd for c in ledger.charges if c.workflow == wf and c.usd is not None]
        default_usd = configured_estimate_usd if wf == current_workflow else default_cny / rate
        candidates = [default_usd, *measured]
        if wf == current_workflow and ledger.baseline_charge_usd is not None:
            candidates.append(ledger.baseline_charge_usd)
        est[wf] = max(candidates)
    return est


def decide_budget(
    ledger: Ledger,
    *,
    budget_usd: float,
    configured_estimate_usd: float,
    current_workflow: str = WORKFLOW_FILE,
    rate: float = DEFAULT_USD_TO_CNY,
) -> BudgetDecision:
    est = workflow_estimates(
        ledger,
        current_workflow=current_workflow,
        configured_estimate_usd=configured_estimate_usd,
        rate=rate,
    )
    spent = sum(c.usd if c.usd is not None else est[c.workflow] for c in ledger.charges)
    estimate = est[current_workflow]
    return BudgetDecision(
        allowed=spent + estimate <= budget_usd + EPS,
        spent_usd=round(spent, 6),
        estimate_usd=round(estimate, 6),
        budget_usd=budget_usd,
        estimates={k: round(v, 6) for k, v in est.items()},
    )


def render_budget(ledger: Ledger, d: BudgetDecision, rate: float, *, dry_run: bool) -> str:
    def cny(usd: float) -> str:
        return f"¥{usd * rate:.2f} (${usd:.2f})"

    lines = [f"## Monthly eval budget ({ledger.month}, UTC)", ""]
    lines += [
        "| | amount |",
        "|---|---|",
        f"| spent by earlier runs this month | {cny(d.spent_usd)} |",
        f"| estimate for this run | {cny(d.estimate_usd)} |",
        f"| monthly budget | {cny(d.budget_usd)} |",
        "",
    ]
    if ledger.charges:
        lines += ["| earlier run | workflow | started (UTC) | charged | basis |", "|---|---|---|---|---|"]
        for c in ledger.charges:
            amount = cny(c.usd if c.usd is not None else d.estimates.get(c.workflow, d.estimate_usd))
            run = f"[{c.run_id}]({c.url})" if c.url else str(c.run_id)
            lines.append(f"| {run} | {c.workflow} | {c.created:%Y-%m-%d %H:%M} | {amount} | {c.basis} |")
        lines.append("")
    if d.allowed:
        verdict = "within budget" + (": a dry run, so nothing runs" if dry_run else ": the run starts")
    else:
        verdict = (
            "**over budget: the run is skipped** until next month (or raise ORANGE_EVALS_MONTHLY_BUDGET_CNY)"
        )
    lines += [f"Decision: {verdict}.", ""]
    if ledger.baseline_run:
        r = ledger.baseline_run
        lines.append(
            f"Baseline: run [{r.get('id')}]({r.get('html_url')}) on `{r.get('head_branch')}` "
            f"({ledger.baseline.get('started') if ledger.baseline else '?'})."
        )
    else:
        lines.append(
            "Baseline: none (no earlier full real run on the default branch with an archived summary)."
        )
    counted = ", ".join(PAID_WORKFLOWS)
    lines += [
        "",
        f"Counted workflows: {counted} — all paid eval runs share this one monthly budget. Real-model "
        "evals run by hand are paid from the same budget and are not seen here. Two runs starting at the "
        "same moment can overshoot the budget by one estimate (the guard decides only whether a run starts).",
        "",
    ]
    return "\n".join(lines) + "\n"


def cmd_budget(ns: argparse.Namespace) -> int:
    env = os.environ
    if ns.workflow not in PAID_WORKFLOWS:
        annotate(
            "error",
            "Eval budget guard",
            f"--workflow must be one of {', '.join(PAID_WORKFLOWS)}, got {ns.workflow!r}",
        )
        set_outputs(run="false")
        return 1
    estimate_var = ESTIMATE_VARIABLES[ns.workflow]
    default_estimate_cny = PAID_WORKFLOWS[ns.workflow][1]
    try:
        rate = _number(env.get("USD_TO_CNY"), DEFAULT_USD_TO_CNY, "ORANGE_EVALS_USD_TO_CNY", minimum=EPS)
        budget_cny = _number(
            env.get("MONTHLY_BUDGET_CNY"), DEFAULT_BUDGET_CNY, "ORANGE_EVALS_MONTHLY_BUDGET_CNY"
        )
        estimate_cny = _number(
            env.get("RUN_ESTIMATE_CNY"),
            default_estimate_cny,
            estimate_var,
            minimum=EPS,
        )
        tolerance = _number(env.get("TOLERANCE"), DEFAULT_TOLERANCE, "ORANGE_EVALS_TOLERANCE")
    except ValueError as exc:
        annotate("error", "Eval budget guard", str(exc))
        set_outputs(run="false")
        return 1
    token = env.get("GH_TOKEN") or env.get("GITHUB_TOKEN") or ""
    repo = env.get("GITHUB_REPOSITORY") or ""
    if not token or not repo:
        annotate(
            "error",
            "Eval budget guard",
            "GH_TOKEN and GITHUB_REPOSITORY are required; the run is not started",
        )
        set_outputs(run="false")
        return 1
    api_url = env.get("GITHUB_API_URL") or "https://api.github.com"
    current = int(env["GITHUB_RUN_ID"]) if (env.get("GITHUB_RUN_ID") or "").isdigit() else None
    try:
        # A schedule event's payload has no repository object: ask the API.
        probe = GitHubApi(api_url, repo, token, ns.workflow)
        branch = env.get("DEFAULT_BRANCH") or probe.default_branch()
        now = datetime.now(UTC)
        combined = Ledger(month=now.replace(day=1).strftime("%Y-%m"))
        ok_reads = 0
        not_found_wfs: list[str] = []
        for wf, (prefix, _default) in PAID_WORKFLOWS.items():
            api_wf = GitHubApi(api_url, repo, token, wf)
            want_baseline = wf == WORKFLOW_FILE and not ns.no_baseline
            lg = collect(
                api_wf,
                current_run_id=current,
                default_branch=branch,
                now=now,
                workflow=wf,
                started_artifact=f"{prefix}-started",
                archive_artifact=f"{prefix}-summary",
                want_baseline=want_baseline,
            )
            if getattr(api_wf, "runs_not_found", False):
                not_found_wfs.append(wf)
            else:
                ok_reads += 1
            combined.charges.extend(lg.charges)
            if lg.baseline is not None:
                combined.baseline = lg.baseline
                combined.baseline_run = lg.baseline_run
                combined.baseline_charge_usd = lg.baseline_charge_usd
        # A 404 run list is accepted (counted as zero) only if at least one other registry workflow's run
        # list was read successfully in this pass — that proves the token and endpoint work. If every
        # workflow 404s, fail closed like any other API error.
        if not_found_wfs and ok_reads == 0:
            raise ValueError(
                f"every paid workflow's run list returned 404 ({', '.join(not_found_wfs)}); cannot prove "
                "the token/endpoint work, so the spend this month is unknown"
            )
        ledger = combined
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as exc:
        annotate(
            "error",
            "Eval budget guard",
            f"could not read the paid workflows' earlier runs ({exc}); the spend this month is unknown, "
            "so the run is not started (needs `actions: read`)",
        )
        set_outputs(run="false")
        return 1
    d = decide_budget(
        ledger,
        budget_usd=budget_cny / rate,
        configured_estimate_usd=estimate_cny / rate,
        current_workflow=ns.workflow,
        rate=rate,
    )
    write_summary(render_budget(ledger, d, rate, dry_run=ns.dry_run))
    if not d.allowed:
        annotate(
            "warning",
            "Eval budget guard",
            f"monthly eval budget {ledger.month}: spent ¥{d.spent_usd * rate:.2f} + estimate "
            f"¥{d.estimate_usd * rate:.2f} > budget ¥{budget_cny:.2f}; the run is skipped",
        )
    baseline_path = ""
    if ledger.baseline is not None and ns.out_dir:
        out_dir = Path(ns.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "summary.json"
        path.write_text(json.dumps(ledger.baseline, ensure_ascii=False, indent=2), encoding="utf-8")
        baseline_path = str(path)
    r = ledger.baseline_run or {}
    set_outputs(
        run="true" if d.allowed and not ns.dry_run else "false",
        allowed="true" if d.allowed else "false",
        spent_usd=f"{d.spent_usd:.6f}",
        estimate_usd=f"{d.estimate_usd:.6f}",
        budget_usd=f"{d.budget_usd:.6f}",
        usd_to_cny=f"{rate:g}",
        tolerance=f"{tolerance:g}",
        baseline=baseline_path,
        baseline_run=r.get("id") or "",
        baseline_url=r.get("html_url") or "",
    )
    return 0


# --------------------------------------------------------------------------------------------
# report: job summary, ledger, verdict
# --------------------------------------------------------------------------------------------


def find_summary(results: Path) -> Path | None:
    found = sorted(results.glob("*/summary.json")) if results.is_dir() else []
    return found[-1] if found else None


def usage_of(summary: dict[str, Any], run_dir: Path | None) -> tuple[int, float, int]:
    """(LLM calls, priced cost in USD, calls without a price) of a run. The per-set reports carry the
    ledger split (``config.llm_usage``); without them a set whose cost is null counts as unpriced."""
    calls, cost, unknown = 0, 0.0, 0
    demo = summary.get("runtime") == "demo"  # simulated prices, not eval budget
    for s in summary.get("sets") or []:
        n = int(s.get("llm_calls") or 0)
        calls += n
        usage = None
        if demo:
            continue
        if run_dir is not None and s.get("set"):
            per_set = run_dir / f"{s['set']}.json"
            try:
                usage = json.loads(per_set.read_text(encoding="utf-8")).get("config", {}).get("llm_usage")
            except (OSError, json.JSONDecodeError, AttributeError):
                usage = None
        if isinstance(usage, dict):
            cost += float(usage.get("cost_usd") or 0.0)
            unknown += int(usage.get("unknown_cost_calls") or 0)
        elif s.get("llm_cost_usd") is None:
            unknown += n
        else:
            cost += float(s["llm_cost_usd"])
    return calls, round(cost, 6), unknown


def _charge_for(cost: float, unknown: int, *, estimate_usd: float) -> tuple[float, str]:
    """The charge of a run whose cost is (partly) known: unpriced calls are charged at least the
    estimate. Shared by ``report`` (make_ledger) and ``ledger``."""
    if unknown:
        return max(cost, estimate_usd), f"{unknown} LLM calls without a price: at least the estimate"
    return cost, "measured"


def make_ledger(
    summary: dict[str, Any] | None,
    run_dir: Path | None,
    *,
    estimate_usd: float,
    harness_exit: int | None,
    run_id: str,
    branch: str,
    now: datetime,
) -> dict[str, Any]:
    ledger: dict[str, Any] = {
        "schema": 1,
        "run_id": run_id,
        "head_branch": branch,
        "month": now.strftime("%Y-%m"),
        "written": now.replace(microsecond=0).isoformat(),
        "summary": summary is not None,
        "harness_exit": harness_exit,
        "overall": summary.get("overall") if summary else None,
        "llm_calls": 0,
        "cost_usd": 0.0,
        "unknown_cost_calls": 0,
    }
    if summary is None:
        ledger["charge_usd"] = estimate_usd
        ledger["charge_basis"] = "no summary.json: the estimate"
        return ledger
    calls, cost, unknown = usage_of(summary, run_dir)
    ledger.update(llm_calls=calls, cost_usd=cost, unknown_cost_calls=unknown)
    charge, basis = _charge_for(cost, unknown, estimate_usd=estimate_usd)
    ledger["charge_usd"] = charge
    ledger["charge_basis"] = basis
    return ledger


def cmd_ledger(ns: argparse.Namespace) -> int:
    """The ledger.json of a paid run without an evals/run.py summary (nightly smoke, PR gate)."""
    if ns.workflow not in PAID_WORKFLOWS:
        annotate(
            "error",
            "Eval ledger",
            f"--workflow must be one of {', '.join(PAID_WORKFLOWS)}, got {ns.workflow!r}",
        )
        return 1
    estimate = _float_or_none(ns.estimate_usd)
    if estimate is None:
        estimate = PAID_WORKFLOWS[ns.workflow][1] / DEFAULT_USD_TO_CNY
    extra = _float_or_none(ns.cost_usd) or 0.0
    calls, cost, unknown, have = 0, 0.0, 0, False
    for path in ns.summary or []:
        p = Path(path)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        c, k, u = usage_of(data, p.parent)
        calls += c
        cost += k
        unknown += u
        have = True
    if extra:
        cost += extra
        have = True
    now = datetime.now(UTC)
    if not have:
        charge, basis = estimate, "estimate (cost unknown)"
    else:
        charge, basis = _charge_for(round(cost, 6), unknown, estimate_usd=estimate)
    ledger = {
        "workflow": ns.workflow,
        "run_id": os.environ.get("GITHUB_RUN_ID", ""),
        "month": now.strftime("%Y-%m"),
        "charge_usd": round(charge, 6),
        "charge_basis": basis,
        "written": now.replace(microsecond=0).isoformat(),
        "llm_calls": calls,
        "cost_usd": round(cost, 6),
        "unknown_cost_calls": unknown,
    }
    archive = Path(ns.archive)
    archive.mkdir(parents=True, exist_ok=True)
    (archive / "ledger.json").write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    print(f"ledger: charge ${charge:.4f} ({basis}); wrote {archive / 'ledger.json'}")
    return 0


def verdict(summary: dict[str, Any] | None) -> list[str]:
    """Why the weekly run is red (empty: green)."""
    if summary is None:
        return ["the eval run produced no summary.json (evals/run.py crashed, was cancelled or timed out)"]
    problems = [
        f"set {s.get('set')} errored: {s.get('reason')}"
        for s in summary.get("sets") or []
        if s.get("status") == "error"
    ]
    for reg in summary.get("regressions") or []:
        problems.append(
            f"regression against the baseline: {reg.get('set')} `{reg.get('metric')}` "
            f"{_fmt(reg.get('baseline'))} -> {_fmt(reg.get('current'))}"
        )
    return problems


def _not_compared(nc: dict[str, Any]) -> str:
    what = f"{nc.get('set')} `{nc['metric']}`" if nc.get("metric") else str(nc.get("set"))
    if "baseline" in nc:
        what += f" {_fmt(nc.get('baseline'))} -> {_fmt(nc.get('current'))}"
    elif isinstance(nc.get("differs"), dict):
        what += " (" + ", ".join(sorted(nc["differs"])) + " differ)"
    return f"{what}: {nc.get('reason')}"


def render_report(
    summary: dict[str, Any] | None,
    ledger: dict[str, Any],
    *,
    problems: list[str],
    rate: float,
    spent_before_usd: float | None,
    budget_usd: float | None,
    baseline: str,
) -> str:
    state = "FAIL" if problems else "PASS"
    lines = [f"## Weekly full eval (plan §5.14): {state}", ""]
    if summary is None:
        lines += [f"- {p}" for p in problems] + [""]
    else:
        info = summary.get("runtime_info") or {}
        lines += [
            f"- started {summary.get('started')}; runtime `{summary.get('runtime')}` "
            f"({info.get('runtime', '?')} {info.get('version', '')}); literature `{summary.get('literature_mode')}` "
            f"(privacy `{summary.get('privacy')}`); harness overall **{summary.get('overall')}**",
            f"- models: roles `{json.dumps(info.get('roles') or {}, ensure_ascii=False)}`, panels "
            f"`{json.dumps(info.get('panels') or {}, ensure_ascii=False)}`",
            f"- baseline: {baseline or 'none (first full run on the default branch, or none archived)'}",
            "",
            "| set | status | gate | value | threshold | result | LLM calls | cost (USD) |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for s in summary.get("sets") or []:
            gates = s.get("gates") or [{}]
            for i, g in enumerate(gates):
                result = g.get("status", "")
                if result == "n/a" and g.get("enforced", True):
                    result = "**FAIL** (not computed)"
                elif result == "fail":
                    result = "**FAIL**"
                first = i == 0
                lines.append(
                    f"| {s.get('set') if first else ''} | {s.get('status') if first else ''} | "
                    f"{g.get('metric', '–')} | {_fmt(g.get('value'))} | "
                    f"{(str(g.get('op', '')) + ' ' + _fmt(g.get('threshold'))) if g else '–'} | "
                    f"{result or (s.get('reason') or '') if first else result} | "
                    f"{s.get('llm_calls', 0) if first else ''} | {_fmt(s.get('llm_cost_usd')) if first else ''} |"
                )
        lines.append("")
        if problems:
            lines += ["**Why this run is red**", ""] + [f"- {p}" for p in problems] + [""]
        nc = summary.get("baseline_not_compared") or []
        if nc:
            lines += ["**Not compared with the baseline (warnings)**", ""]
            lines += [f"- {_not_compared(x)}" for x in nc if isinstance(x, dict)] + [""]
        notes = [(s.get("set"), n) for s in summary.get("sets") or [] for n in s.get("notes") or []]
        if notes:
            lines += ["**Notes**", ""] + [f"- {name}: {str(n)[:400]}" for name, n in notes] + [""]
    charge = float(ledger.get("charge_usd") or 0.0)
    cost_line = (
        f"Cost of this run: ¥{charge * rate:.2f} (${charge:.4f}; {ledger.get('llm_calls')} LLM calls, "
        f"{ledger.get('charge_basis')})"
    )
    if spent_before_usd is not None and budget_usd is not None:
        month_total = spent_before_usd + charge
        cost_line += f"; month to date ¥{month_total * rate:.2f} of ¥{budget_usd * rate:.2f}"
    lines += [cost_line + ".", ""]
    lines += [
        "Archived: `summary.json` and `ledger.json` (artifact `evals-weekly-summary`). The per-item reports "
        "(`summary.md`, `<set>.json`) stay on the runner: they quote gold items, including the fabricated "
        "references that must not leave evals/. Reproduce an item locally with `evals/run.py <set> "
        "--runtime real`.",
        "",
    ]
    return "\n".join(lines) + "\n"


def _float_or_none(raw: str | None) -> float | None:
    try:
        return float(raw) if raw not in (None, "") else None
    except ValueError:
        return None


def cmd_report(ns: argparse.Namespace) -> int:
    results = Path(ns.results)
    summary_path = find_summary(results)
    summary = None
    if summary_path is not None:
        try:
            data = json.loads(summary_path.read_text(encoding="utf-8"))
            summary = data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError):
            summary = None
    rate = _float_or_none(ns.usd_to_cny) or DEFAULT_USD_TO_CNY
    estimate = _float_or_none(ns.estimate_usd)
    if estimate is None:
        estimate = DEFAULT_RUN_ESTIMATE_CNY / rate
    harness_exit = int(ns.harness_exit) if (ns.harness_exit or "").lstrip("-").isdigit() else None
    ledger = make_ledger(
        summary,
        summary_path.parent if summary_path else None,
        estimate_usd=estimate,
        harness_exit=harness_exit,
        run_id=os.environ.get("GITHUB_RUN_ID", ""),
        branch=os.environ.get("GITHUB_REF_NAME", ""),
        now=datetime.now(UTC),
    )
    archive = Path(ns.archive)
    archive.mkdir(parents=True, exist_ok=True)
    (archive / "ledger.json").write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    if summary_path is not None and summary is not None:
        shutil.copyfile(summary_path, archive / "summary.json")
    problems = verdict(summary)
    baseline = f"run [{ns.baseline_run}]({ns.baseline_url})" if ns.baseline_run else ""
    write_summary(
        render_report(
            summary,
            ledger,
            problems=problems,
            rate=rate,
            spent_before_usd=_float_or_none(ns.spent_usd),
            budget_usd=_float_or_none(ns.budget_usd),
            baseline=baseline,
        )
    )
    if summary is None:
        annotate("error", "Weekly eval", problems[0])
    else:
        for reg in summary.get("regressions") or []:
            annotate(
                "error",
                "Weekly eval regression",
                f"{reg.get('set')} {reg.get('metric')} {_fmt(reg.get('baseline'))} -> {_fmt(reg.get('current'))} "
                "(worse than the baseline run by more than the tolerance)",
            )
        for nc in summary.get("baseline_not_compared") or []:
            if isinstance(nc, dict):
                annotate("warning", "Weekly eval (not compared with the baseline)", _not_compared(nc))
        for s in summary.get("sets") or []:
            if s.get("status") == "skipped":
                annotate("warning", "Weekly eval", f"set {s.get('set')} skipped: {s.get('reason')}")
        if ledger.get("unknown_cost_calls"):
            annotate(
                "warning",
                "Weekly eval cost",
                f"{ledger['unknown_cost_calls']} LLM calls have no price (model not in content/catalog); "
                "the budget guard charges this run at least the estimate",
            )
    return 1 if problems else 0


# --------------------------------------------------------------------------------------------
# self-test
# --------------------------------------------------------------------------------------------


class _FakeApi:
    def __init__(self, runs: list[dict[str, Any]], artifacts: dict[int, dict[str, bytes | None]]) -> None:
        self._runs, self._artifacts = runs, artifacts
        self.calls = 0

    def runs(self, page: int) -> list[dict[str, Any]]:
        self.calls += 1
        return self._runs[(page - 1) * 100 : page * 100]

    def artifacts(self, run_id: int) -> list[dict[str, Any]]:
        self.calls += 1
        return [
            {"name": name, "expired": False, "size_in_bytes": len(blob or b""), "blob": blob}
            for name, blob in self._artifacts.get(run_id, {}).items()
        ]

    def download(self, artifact: dict[str, Any]) -> bytes:
        self.calls += 1
        return artifact["blob"] or b""


def _zip(**members: Any) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name.replace("_json", ".json"), json.dumps(data))
    return buf.getvalue()


def _workflow_secret_names(text: str) -> tuple[set[str], set[str]]:
    """(names passed as HAS_ORANGE_SECRET_<ID> booleans, names passed as values) in the workflow."""
    has = set(re.findall(r"HAS_(ORANGE_SECRET_[A-Z0-9_]+):\s*\$\{\{\s*secrets\.\1\s*!=\s*''\s*\}\}", text))
    values = set(re.findall(r"^\s+(ORANGE_SECRET_[A-Z0-9_]+):\s*\$\{\{\s*secrets\.\1\s*\}\}", text, re.M))
    return has, values


def _provider_preset_secrets() -> set[str]:
    """The ORANGE_SECRET_<ID> names of the cloud (keyless: false) presets of
    content/catalog/providers.yaml. Stdlib-only line scan (no yaml): a preset starts at ``- id:`` and
    its ``keyless:`` flag follows before the next preset."""
    path = Path(__file__).resolve().parents[2] / "content" / "catalog" / "providers.yaml"
    names: set[str] = set()
    current: str | None = None
    keyless = False
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\s*-\s*id:\s*([A-Za-z0-9_-]+)\s*$", line)
        if m:
            if current is not None and not keyless:
                names.add(env_name(current))
            current, keyless = m.group(1), False
            continue
        k = re.match(r"^\s*keyless:\s*(true|false)\s*$", line)
        if k and current is not None:
            keyless = k.group(1) == "true"
    if current is not None and not keyless:
        names.add(env_name(current))
    return names


def self_test() -> int:
    checks: list[tuple[str, bool]] = []

    def check(name: str, ok: bool) -> None:
        checks.append((name, bool(ok)))

    # --- preflight
    keys = {"ORANGE_SECRET_DEEPSEEK": True, "ORANGE_SECRET_MOONSHOT": True, "ORANGE_SECRET_ZAI": True}
    good = """
[providers.deepseek]
kind = "openai-compatible"
preset = "deepseek"
[providers.moonshot]
kind = "openai-compatible"
preset = "moonshot"
[providers.zai]
kind = "openai-compatible"
preset = "zai"
[models.roles]
direction_clarifier = "deepseek:deepseek-v4-flash"
novelty_critic = "zai:glm-5.1"
judge = "deepseek:deepseek-v4-pro"
venue_assessor = "deepseek:deepseek-v4-pro"
[models.panels]
judge = ["deepseek:deepseek-v4-pro", "moonshot:kimi-k3", "zai:glm-5.1"]
"""
    p = preflight(good, keys)
    check("preflight: complete configuration", p.configured and not p.warnings and not p.errors)
    p = preflight(None, keys)
    check("preflight: no configuration skips", not p.configured and p.skip and not p.errors)
    p = preflight(good, {k: False for k in keys})
    check("preflight: no key skips", not p.configured and not p.errors and "ORANGE_SECRET_ZAI" in p.skip[-1])
    p = preflight(good, {**keys, "ORANGE_SECRET_MOONSHOT": False})
    check(
        "preflight: one routed key missing skips and names it",
        not p.configured
        and not p.errors
        and p.skip == ["repository secret(s) not set: ORANGE_SECRET_MOONSHOT"],
    )
    p = preflight("[models.roles\n", keys)
    check("preflight: invalid TOML fails", p.errors and not p.configured)
    p = preflight(good.replace("[providers.zai]", "[providers.zhipu]"), keys)
    check("preflight: route to an undefined provider fails", p.errors and "'zai'" in p.errors[0])
    p = preflight(
        good + '\n[providers.local]\nkind = "local"\n[models.fallbacks]\njudge = ["local:qwen3"]\n', keys
    )
    check(
        "preflight: unusable fallback only warns",
        p.configured and any("local runtime" in w for w in p.warnings),
    )
    p = preflight(good.replace('preset = "zai"', 'preset = "zai"\nkey_ref = "zai.eval"'), keys)
    check(
        "preflight: key id the workflow does not pass fails",
        p.errors and "ORANGE_SECRET_ZAI_EVAL" in p.errors[0],
    )
    p = preflight(good.replace('direction_clarifier = "deepseek:deepseek-v4-flash"\n', ""), keys)
    check(
        "preflight: unrouted eval role warns",
        p.configured and any("direction_clarifier" in w for w in p.warnings),
    )
    check("env_name matches orange_core.secrets", env_name("openai.main") == "ORANGE_SECRET_OPENAI_MAIN")
    check(
        "passed_secrets reads booleans only",
        passed_secrets(
            {"HAS_ORANGE_SECRET_A": "true", "HAS_ORANGE_SECRET_B": "false", "ORANGE_SECRET_C": "x"}
        )
        == {"ORANGE_SECRET_A": True, "ORANGE_SECRET_B": False},
    )

    # --- budget guard
    now = datetime(2026, 12, 20, 3, 0, tzinfo=UTC)
    summary_main = {"runtime": "real", "limit": None, "started": "2026-12-13T02:17:00+00:00", "sets": []}
    runs = [
        {"id": 9, "created_at": "2026-12-20T02:17:00Z", "head_branch": "main"},  # this run
        {"id": 8, "created_at": "2026-12-18T10:00:00Z", "head_branch": "prompt-x"},  # branch dispatch
        {"id": 7, "created_at": "2026-12-13T02:17:00Z", "head_branch": "main"},
        {"id": 6, "created_at": "2026-12-06T02:17:00Z", "head_branch": "main"},  # timed out, no ledger
        {"id": 5, "created_at": "2026-12-02T09:00:00Z", "head_branch": "main"},  # skipped (no artifacts)
        {"id": 4, "created_at": "2026-11-29T02:17:00Z", "head_branch": "main"},  # last month
    ]
    arts: dict[int, dict[str, bytes | None]] = {
        8: {
            STARTED_ARTIFACT: _zip(started_json={}),
            ARCHIVE_ARTIFACT: _zip(
                ledger_json={"charge_usd": 1.0}, summary_json={**summary_main, "started": "branch"}
            ),
        },
        7: {
            STARTED_ARTIFACT: _zip(started_json={}),
            ARCHIVE_ARTIFACT: _zip(ledger_json={"charge_usd": 2.5}, summary_json=summary_main),
        },
        6: {STARTED_ARTIFACT: _zip(started_json={})},
        4: {ARCHIVE_ARTIFACT: _zip(ledger_json={"charge_usd": 50.0}, summary_json=summary_main)},
    }
    ledger = collect(_FakeApi(runs, arts), current_run_id=9, default_branch="main", now=now)
    check(
        "budget: month and charges",
        ledger.month == "2026-12" and [c.run_id for c in ledger.charges] == [8, 7, 6],
    )
    check("budget: run without a ledger is charged the estimate", ledger.charges[2].usd is None)
    check(
        "budget: baseline is the newest default-branch run, not a branch run",
        ledger.baseline_run is not None
        and ledger.baseline_run["id"] == 7
        and ledger.baseline == summary_main,
    )
    d = decide_budget(ledger, budget_usd=10.0, configured_estimate_usd=3.0)
    check("budget: estimate = max(configured, measured)", abs(d.estimate_usd - 3.0) < EPS)
    check("budget: spent = ledgers + estimate for the run without one", abs(d.spent_usd - 6.5) < EPS)
    check("budget: allowed when spent + estimate <= budget", d.allowed)
    check(
        "budget: refused above",
        not decide_budget(ledger, budget_usd=9.0, configured_estimate_usd=3.0).allowed,
    )
    check(
        "budget: zero budget never runs",
        not decide_budget(Ledger("x"), budget_usd=0.0, configured_estimate_usd=1.0).allowed,
    )
    measured = decide_budget(ledger, budget_usd=100.0, configured_estimate_usd=1.0)
    check("budget: a measured run raises the estimate", abs(measured.estimate_usd - 2.5) < EPS)
    early = collect(_FakeApi(runs[3:], arts), current_run_id=None, default_branch="main", now=now)
    check(
        "budget: last month's run is the baseline but not charged",
        early.baseline_run["id"] == 4 and len(early.charges) == 1,
    )
    check(
        "budget: the baseline's cost informs the estimate",
        decide_budget(early, budget_usd=1e9, configured_estimate_usd=1.0).estimate_usd == 50.0,
    )
    check("read_member ignores a broken zip", read_member(b"not a zip", "ledger.json") is None)
    render_budget(ledger, d, 7.2, dry_run=True)

    # --- report
    def sset(name: str, status: str = "ok", **kw: Any) -> dict[str, Any]:
        return {"set": name, "status": status, "gates": [], "llm_calls": 0, "llm_cost_usd": None, **kw}

    ok_summary = {
        "runtime": "real",
        "overall": "fail",
        "sets": [
            sset(
                "citation-fake",
                gates=[
                    {"metric": "detection_rate", "status": "pass", "value": 1.0, "op": ">=", "threshold": 1.0}
                ],
            ),
            sset(
                "novelty-prior",
                gates=[
                    {"metric": "recall_at_10", "status": "fail", "value": 0.2, "op": ">=", "threshold": 0.8}
                ],
                llm_calls=10,
                llm_cost_usd=0.1,
            ),
            sset("ask-or-not", llm_calls=40, llm_cost_usd=None),
            sset("provenance", "skipped", reason="placeholder"),
        ],
        "regressions": [],
        "baseline_not_compared": [
            {
                "set": "ask-or-not",
                "metric": "ask_recall",
                "reason": "LLM metric from different runtimes",
                "baseline": 1.0,
                "current": 0.9,
            }
        ],
    }
    check("verdict: a failing absolute gate alone is green", verdict(ok_summary) == [])
    check("verdict: no summary is red", len(verdict(None)) == 1)
    check(
        "verdict: an erroring set is red",
        verdict({**ok_summary, "sets": [sset("ask-or-not", "error", reason="x")]}) != [],
    )
    check(
        "verdict: a regression is red",
        verdict({**ok_summary, "regressions": [{"set": "a", "metric": "m", "baseline": 1.0, "current": 0.5}]})
        != [],
    )
    lg = make_ledger(ok_summary, None, estimate_usd=4.0, harness_exit=1, run_id="9", branch="main", now=now)
    check(
        "ledger: unpriced calls are charged at least the estimate",
        lg["unknown_cost_calls"] == 40 and lg["charge_usd"] == 4.0,
    )
    priced = {**ok_summary, "sets": ok_summary["sets"][:2]}
    lg2 = make_ledger(priced, None, estimate_usd=4.0, harness_exit=1, run_id="9", branch="main", now=now)
    check(
        "ledger: priced run is charged what it cost",
        lg2["charge_usd"] == 0.1 and lg2["charge_basis"] == "measured",
    )
    lg3 = make_ledger(None, None, estimate_usd=4.0, harness_exit=None, run_id="9", branch="main", now=now)
    check("ledger: no summary is charged the estimate", lg3["charge_usd"] == 4.0 and lg3["summary"] is False)
    text = render_report(
        ok_summary, lg, problems=[], rate=7.2, spent_before_usd=1.0, budget_usd=40.0, baseline=""
    )
    check(
        "report renders the gates and the not-compared warning",
        "recall_at_10" in text and "`ask_recall` 1.000 -> 0.900" in text,
    )

    # --- one budget over all paid workflows; per-workflow no-ledger estimates
    now2 = datetime(2026, 12, 20, 3, 0, tzinfo=UTC)
    multi = Ledger(month="2026-12")
    multi.charges = [
        Charge(101, now2, 2.0, "measured", "", "evals-weekly.yml"),
        Charge(102, now2, None, "started the evals but left no ledger: the estimate", "", "evals-weekly.yml"),
        Charge(201, now2, 0.5, "measured", "", "nightly.yml"),
        Charge(202, now2, None, "started the evals but left no ledger: the estimate", "", "nightly.yml"),
        Charge(301, now2, None, "started the evals but left no ledger: the estimate", "", "evals-pr.yml"),
    ]
    dm = decide_budget(
        multi, budget_usd=100.0, configured_estimate_usd=3.0, current_workflow="evals-weekly.yml", rate=7.2
    )
    # weekly estimate = max(3.0 configured, 2.0 measured) = 3.0; nightly = max(3/7.2, 0.5) = 0.5;
    # pr = max(15/7.2, no measured) = 2.0833
    check("budget: per-workflow estimates", abs(dm.estimates["evals-weekly.yml"] - 3.0) < EPS)
    check("budget: nightly estimate follows its measured run", abs(dm.estimates["nightly.yml"] - 0.5) < EPS)
    check(
        "budget: pr estimate is its registry default",
        abs(dm.estimates["evals-pr.yml"] - 15.0 / 7.2) < 1e-6,
    )
    # spent = 2.0 + 3.0 (weekly no-ledger) + 0.5 + 0.5 (nightly no-ledger) + 2.0833 (pr no-ledger)
    check(
        "budget: spend summed over three workflows",
        abs(dm.spent_usd - (2.0 + 3.0 + 0.5 + 0.5 + 15.0 / 7.2)) < 1e-5,
    )
    # a pr run with no measured charge uses the registry default, not the weekly configured estimate
    dpr = decide_budget(
        multi, budget_usd=100.0, configured_estimate_usd=2.0, current_workflow="evals-pr.yml", rate=7.2
    )
    check(
        "budget: current-workflow configured estimate replaces the registry default",
        abs(dpr.estimate_usd - 2.0) < EPS,
    )

    # --- collect over three workflows (fake APIs keyed by workflow) + fail closed
    def _fake_for(wf: str) -> _FakeApi:
        prefix = PAID_WORKFLOWS[wf][0]
        runs = [{"id": 900, "created_at": "2026-12-18T10:00:00Z", "head_branch": "main"}]
        arts = {
            900: {
                f"{prefix}-started": _zip(started_json={}),
                f"{prefix}-summary": _zip(ledger_json={"charge_usd": 1.25}),
            }
        }
        return _FakeApi(runs, arts)

    combined = Ledger(month="2026-12")
    for wf in PAID_WORKFLOWS:
        lg = collect(
            _fake_for(wf),
            current_run_id=None,
            default_branch="main",
            now=now2,
            workflow=wf,
            started_artifact=f"{PAID_WORKFLOWS[wf][0]}-started",
            archive_artifact=f"{PAID_WORKFLOWS[wf][0]}-summary",
            want_baseline=False,
        )
        combined.charges.extend(lg.charges)
    check(
        "budget: collect sums one charge per workflow",
        len(combined.charges) == 3 and all(abs(c.usd - 1.25) < EPS for c in combined.charges),
    )
    check(
        "budget: --no-baseline collects no baseline",
        collect(
            _fake_for("evals-weekly.yml"),
            current_run_id=None,
            default_branch="main",
            now=now2,
            want_baseline=False,
        ).baseline
        is None,
    )

    # fail closed: one workflow's run list cannot be read -> run=false, exit 1
    class _FailApi:
        def __init__(self, api_url: str, repo: str, token: str, workflow: str = WORKFLOW_FILE) -> None:
            self.workflow = workflow

        def default_branch(self) -> str:
            return "main"

        def runs(self, page: int) -> list:
            if self.workflow == "nightly.yml":
                raise urllib.error.URLError("cannot read nightly runs")
            return []

        def artifacts(self, run_id: int) -> list:
            return []

        def download(self, artifact: dict) -> bytes:
            return b""

    saved_api = globals()["GitHubApi"]
    saved_env = {
        k: os.environ.get(k) for k in ("GH_TOKEN", "GITHUB_REPOSITORY", "DEFAULT_BRANCH", "GITHUB_RUN_ID")
    }
    globals()["GitHubApi"] = _FailApi
    os.environ.update(GH_TOKEN="x", GITHUB_REPOSITORY="o/r", DEFAULT_BRANCH="main", GITHUB_RUN_ID="9")
    try:
        rc_fail = cmd_budget(
            argparse.Namespace(workflow="evals-weekly.yml", out_dir=None, no_baseline=False, dry_run=False)
        )
    finally:
        globals()["GitHubApi"] = saved_api
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    check("budget: fail closed when one workflow's runs cannot be read", rc_fail == 1)

    # A7: a 404 run list is accepted only if another registry workflow's run list was read successfully.
    def _budget_rc(fake_cls: type) -> int:
        saved_api = globals()["GitHubApi"]
        saved_env = {
            k: os.environ.get(k) for k in ("GH_TOKEN", "GITHUB_REPOSITORY", "DEFAULT_BRANCH", "GITHUB_RUN_ID")
        }
        globals()["GitHubApi"] = fake_cls
        os.environ.update(GH_TOKEN="x", GITHUB_REPOSITORY="o/r", DEFAULT_BRANCH="main", GITHUB_RUN_ID="9")
        try:
            return cmd_budget(
                argparse.Namespace(
                    workflow="evals-weekly.yml", out_dir=None, no_baseline=False, dry_run=False
                )
            )
        finally:
            globals()["GitHubApi"] = saved_api
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    class _NotFoundApi:
        not_found: ClassVar[set[str]] = set()

        def __init__(self, api_url: str, repo: str, token: str, workflow: str = WORKFLOW_FILE) -> None:
            self.workflow = workflow
            self.runs_not_found = workflow in self.not_found

        def default_branch(self) -> str:
            return "main"

        def runs(self, page: int) -> list:
            return []

        def artifacts(self, run_id: int) -> list:
            return []

        def download(self, artifact: dict) -> bytes:
            return b""

    class _OneNotFoundApi(_NotFoundApi):
        not_found: ClassVar[set[str]] = {"nightly.yml"}  # weekly + pr read OK -> the 404 is accepted

    class _AllNotFoundApi(_NotFoundApi):
        not_found: ClassVar[set[str]] = set(PAID_WORKFLOWS)  # every workflow 404 -> fail closed

    class _ForbiddenApi(_NotFoundApi):
        def runs(self, page: int) -> list:
            raise urllib.error.HTTPError("u", 403, "Forbidden", None, None)  # type: ignore[arg-type]

    check("budget: one workflow 404 but others read OK -> passes", _budget_rc(_OneNotFoundApi) == 0)
    check("budget: all workflows 404 -> fails closed", _budget_rc(_AllNotFoundApi) == 1)
    check("budget: a 403 still fails closed", _budget_rc(_ForbiddenApi) == 1)

    # --- preflight profiles name the right variable; a providers-only config skips (no built-in routing)
    providers_only = '[providers.deepseek]\nkind = "openai-compatible"\npreset = "deepseek"\n'
    p_smoke = preflight(None, keys, profile="smoke")
    check("preflight: smoke names ORANGE_SMOKE_CONFIG_TOML", "ORANGE_SMOKE_CONFIG_TOML" in p_smoke.skip[0])
    p_pr = preflight(None, keys, profile="pr")
    check("preflight: pr names ORANGE_EVALS_PR_CONFIG_TOML", "ORANGE_EVALS_PR_CONFIG_TOML" in p_pr.skip[0])
    p_pr_ok = preflight(providers_only, keys, profile="pr")
    check(
        "preflight: providers-only config skips for pr (no built-in routing)",
        not p_pr_ok.errors
        and not p_pr_ok.configured
        and any("no built-in role routing" in s for s in p_pr_ok.skip),
    )
    p_weekly_empty = preflight(providers_only, keys, profile="weekly")
    check(
        "preflight: providers-only config skips for weekly too (routes no model)",
        not p_weekly_empty.configured and not p_weekly_empty.errors,
    )
    p_smoke_roles = preflight(good, keys, profile="smoke")
    check(
        "preflight: smoke warns about the verification roles when unrouted",
        p_smoke_roles.configured,  # good routes them all
    )
    smoke_missing = preflight(
        good.replace('venue_assessor = "deepseek:deepseek-v4-pro"\n', ""), keys, profile="smoke"
    )
    check(
        "preflight: smoke warns when venue_assessor is unrouted",
        any("venue_assessor" in w for w in smoke_missing.warnings),
    )
    check(
        "preflight: pr does not warn about venue_assessor (not a PR-set role)",
        not any(
            "venue_assessor" in w
            for w in preflight(
                good.replace('venue_assessor = "deepseek:deepseek-v4-pro"\n', ""), keys, profile="pr"
            ).warnings
        ),
    )

    # --- ledger subcommand: summaries / cost / unknown
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        priced_summary = {
            "runtime": "real",
            "sets": [{"set": "ask-or-not", "llm_calls": 3, "llm_cost_usd": 0.4}],
        }
        sp = td_path / "summary.json"
        sp.write_text(json.dumps(priced_summary), encoding="utf-8")
        arch = td_path / "arch"
        rc = cmd_ledger(
            argparse.Namespace(
                archive=str(arch),
                workflow="evals-pr.yml",
                summary=[str(sp)],
                cost_usd="0.1",
                estimate_usd="5",
            )
        )
        lg = json.loads((arch / "ledger.json").read_text(encoding="utf-8"))
        check("ledger: sums summary cost + --cost-usd", rc == 0 and abs(lg["charge_usd"] - 0.5) < EPS)
        check("ledger: measured basis", lg["charge_basis"] == "measured")
        check("ledger: names the workflow", lg["workflow"] == "evals-pr.yml")
        arch2 = td_path / "arch2"
        cmd_ledger(
            argparse.Namespace(
                archive=str(arch2), workflow="nightly.yml", summary=[], cost_usd="", estimate_usd="0.4"
            )
        )
        lg2 = json.loads((arch2 / "ledger.json").read_text(encoding="utf-8"))
        check(
            "ledger: nothing known charges the estimate",
            abs(lg2["charge_usd"] - 0.4) < EPS and lg2["charge_basis"] == "estimate (cost unknown)",
        )
        unpriced = {"runtime": "real", "sets": [{"set": "ask-or-not", "llm_calls": 9, "llm_cost_usd": None}]}
        sp2 = td_path / "unpriced.json"
        sp2.write_text(json.dumps(unpriced), encoding="utf-8")
        arch3 = td_path / "arch3"
        cmd_ledger(
            argparse.Namespace(
                archive=str(arch3), workflow="evals-pr.yml", summary=[str(sp2)], cost_usd="", estimate_usd="2"
            )
        )
        lg3 = json.loads((arch3 / "ledger.json").read_text(encoding="utf-8"))
        check(
            "ledger: unpriced calls charged at least the estimate",
            lg3["unknown_cost_calls"] == 9 and abs(lg3["charge_usd"] - 2.0) < EPS,
        )

    # --- every paid workflow passes exactly the provider presets' secret names (booleans and values)
    expected = _provider_preset_secrets()
    check("provider presets yield the cloud secret names", len(expected) >= 13)
    for wf in PAID_WORKFLOWS:
        wf_path = Path(__file__).resolve().parents[1] / "workflows" / wf
        if wf_path.is_file():
            has, values = _workflow_secret_names(wf_path.read_text(encoding="utf-8"))
            check(f"{wf}: HAS_ booleans and secret values list the same names", has and has == values)
            check(f"{wf}: secret names match content/catalog/providers.yaml presets", has == expected)

    failed = [name for name, ok in checks if not ok]
    for name in failed:
        print(f"FAIL {name}")
    print(f"evals_weekly self-test: {len(checks) - len(failed)}/{len(checks)} passed")
    return 1 if failed else 0


# --------------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--self-test", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    pre = sub.add_parser("preflight", help="model configuration + which provider keys are set")
    pre.add_argument("--config", required=True, help="the config.toml the run will use")
    pre.add_argument("--profile", choices=sorted(PROFILES), default="weekly")
    bud = sub.add_parser("budget", help="monthly eval budget guard + baseline")
    bud.add_argument("--out-dir", default=None, help="where the baseline summary.json is written")
    bud.add_argument("--workflow", default=WORKFLOW_FILE, choices=sorted(PAID_WORKFLOWS))
    bud.add_argument("--no-baseline", action="store_true", help="do not look for a baseline (nightly, PR)")
    bud.add_argument("--dry-run", action="store_true", help="decide and report, never start the run")
    rep = sub.add_parser("report", help="job summary, ledger.json and the verdict")
    rep.add_argument("--results", required=True, help="the --out directory of evals/run.py")
    rep.add_argument("--archive", required=True, help="where summary.json + ledger.json are collected")
    rep.add_argument("--harness-exit", default="")
    rep.add_argument("--estimate-usd", default="")
    rep.add_argument("--spent-usd", default="")
    rep.add_argument("--budget-usd", default="")
    rep.add_argument("--usd-to-cny", default="")
    rep.add_argument("--baseline-run", default="")
    rep.add_argument("--baseline-url", default="")
    led = sub.add_parser("ledger", help="ledger.json of a paid run without an evals/run.py summary")
    led.add_argument("--archive", required=True, help="where ledger.json is written")
    led.add_argument("--workflow", required=True, choices=sorted(PAID_WORKFLOWS))
    led.add_argument("--summary", action="append", default=[], help="a summary.json to sum the cost of")
    led.add_argument("--cost-usd", default="", help="an additional measured cost (e.g. smoke.json cost_usd)")
    led.add_argument("--estimate-usd", default="")
    ns = ap.parse_args(argv)
    if ns.self_test:
        return self_test()
    commands: dict[str, Callable[[argparse.Namespace], int]] = {
        "preflight": cmd_preflight,
        "budget": cmd_budget,
        "report": cmd_report,
        "ledger": cmd_ledger,
    }
    if ns.cmd not in commands:
        ap.print_usage(sys.stderr)
        return 2
    return commands[ns.cmd](ns)


if __name__ == "__main__":
    sys.exit(main())
