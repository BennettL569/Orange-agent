"""Which AgentRuntime an eval run uses, and the throw-away workspaces it runs in.

* ``demo`` — :mod:`orange_core.explore.demo`: the scripted, offline runtime and the demo routing
  (every role on a demo model, a valid 3-family judge panel). LLM-dependent metrics are then only a
  plumbing check and are reported as ``info``, never gated.
* ``real`` — :class:`orange_runtime.runtime.PydanticAIRuntime` over the providers and routing of
  ``~/.orange/config.toml`` (keys from the keyring / ``ORANGE_SECRET_<ID>``). When no provider or no
  route for a needed role is configured the LLM-dependent sets are skipped with a clear message.

Workspaces are created under the run's scratch directory, without git and without registering
them in ``~/.orange/workspaces.json``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from orange_core.config import AppConfig
from orange_core.runtime_api import AgentRuntime

if TYPE_CHECKING:
    from orange_core.explore.services import ExploreServices
    from orange_core.literature import LiteratureService
    from orange_core.secrets import SecretStore
    from orange_core.workspace import Workspace

__all__ = ["EvalEnv", "RuntimeKind", "RuntimeUnavailable", "make_env", "new_workspace", "services_for"]

RuntimeKind = Literal["demo", "real"]


class RuntimeUnavailable(RuntimeError):
    """The requested runtime cannot run this set (message says what to configure)."""


@dataclass
class EvalEnv:
    kind: RuntimeKind
    app_config: AppConfig
    runtime: AgentRuntime
    secrets: SecretStore | None = None

    def describe(self) -> dict[str, Any]:
        info: dict[str, Any] = {"kind": self.kind}
        try:
            info.update(self.runtime.describe())
        except Exception:  # describe() is informational
            pass
        if self.kind == "real":
            info["providers"] = sorted(self.app_config.providers)
            info["roles"] = dict(self.app_config.models.roles)
            info["panels"] = {k: list(v) for k, v in self.app_config.models.panels.items()}
        return info

    def require(self, roles: list[str], *, panel: bool = False) -> None:
        """Raise :class:`RuntimeUnavailable` unless every role (and the judge panel) is routed."""
        from orange_core.errors import OrangeError
        from orange_core.models.routing import plan_panel, resolve_role

        for role in roles:
            try:
                resolve_role(role, app=self.app_config).require_primary()
            except OrangeError as exc:
                raise RuntimeUnavailable(
                    f"role {role!r} has no model ({exc.code}): {exc}. Configure it in ~/.orange/config.toml "
                    "([models.roles]) or with 'orange models', or run with --runtime demo."
                ) from None
        if panel:
            try:
                plan_panel("judge", app=self.app_config)
            except OrangeError as exc:
                raise RuntimeUnavailable(
                    f"the judge panel is not usable ({exc.code}): {exc}. It needs >= 3 models from >= 2 "
                    "families ([models.panels] judge = [...]); or run with --runtime demo."
                ) from None


def make_env(kind: RuntimeKind) -> EvalEnv:
    if kind == "demo":
        from orange_core.explore.demo import build_demo_runtime, demo_app_config

        return EvalEnv(kind="demo", app_config=demo_app_config(), runtime=build_demo_runtime())
    from orange_core.config import load_app_config
    from orange_core.paths import home_paths

    app = load_app_config()
    if not (app.providers or app.models.roles or app.models.panels):
        raise RuntimeUnavailable(
            f"no model provider is configured ({home_paths(create=False).config_toml} has no [providers] and no model "
            "routing); add one with 'orange provider add <id>' and route the roles, or run with --runtime demo."
        )
    try:
        from orange_core.models import ProviderResolverImpl
        from orange_core.secrets import SecretStore
        from orange_runtime.runtime import PydanticAIRuntime
    except ImportError as exc:  # orange-runtime not installed in this environment
        raise RuntimeUnavailable(
            f"orange-runtime is not importable ({exc}); run 'uv sync --all-packages'"
        ) from None
    secrets = SecretStore()
    return EvalEnv(
        kind="real",
        app_config=app,
        runtime=PydanticAIRuntime(ProviderResolverImpl(app, secrets)),
        secrets=secrets,
    )


def new_workspace(root: Path, *, name: str = "orange-evals", locale: str = "en") -> Workspace:
    from orange_core.workspace import init_workspace

    return init_workspace(root, name=name, locale=locale, git=False, register=False)


def services_for(ws: Workspace, env: EvalEnv, literature: LiteratureService | None = None) -> ExploreServices:
    """Explore services over ``env``'s runtime. Without ``literature`` the offline demo corpus is
    wired in (the set does not search; nothing may reach the network by accident)."""
    from orange_core.explore.demo import demo_literature
    from orange_core.explore.services import build_services

    return build_services(
        ws,
        runtime=env.runtime,
        app_config=env.app_config,
        secrets=env.secrets,
        literature=literature if literature is not None else demo_literature(),
    )
