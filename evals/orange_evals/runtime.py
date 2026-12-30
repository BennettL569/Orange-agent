"""Which AgentRuntime an eval run uses, and the throw-away workspaces it runs in.

* ``demo`` — :mod:`orange_core.explore.demo`: the scripted, offline runtime and the demo routing
  (every role on a demo model, a valid 3-family judge panel). LLM-dependent metrics are then only a
  plumbing check and are reported as ``info``, never gated.
* ``real`` — :class:`orange_runtime.runtime.PydanticAIRuntime` over the providers and routing of
  ``~/.orange/config.toml`` (keys from the keyring / ``ORANGE_SECRET_<ID>``). When no provider or no
  route for a needed role is configured the LLM-dependent sets are skipped with a clear message.
  With ``--record-llm`` every answer is also recorded (:func:`recording_env`, the LLM request cache
  of :mod:`orange_core.llm_cache` in ``record`` mode) to ``evals/fixtures/llm/<set>/``, next to a
  ``routing.json`` with the model routing of the run (no keys, no provider URLs).
* ``replay`` — :func:`replay_env`: those recordings and their routing, no provider at all. A set
  without recordings is skipped; a request that was not recorded (prompt or routing changed since)
  fails that unit (``runtime.cache_miss``), which counts against the set like any failed call. LLM
  gates are enforced: the answers are a real model's, only frozen.

Workspaces are created under the run's scratch directory, without git and without registering
them in ``~/.orange/workspaces.json``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from orange_core.config import AppConfig, ModelsSection
from orange_core.runtime_api import AgentRuntime

if TYPE_CHECKING:
    from orange_core.explore.services import ExploreServices
    from orange_core.literature import LiteratureService
    from orange_core.secrets import SecretStore
    from orange_core.workspace import Workspace

__all__ = [
    "LLM_FIXTURES",
    "ROUTING_FILE",
    "EvalEnv",
    "RuntimeKind",
    "RuntimeUnavailable",
    "make_env",
    "new_workspace",
    "recording_env",
    "replay_env",
    "services_for",
]

RuntimeKind = Literal["demo", "real", "replay"]

#: Default root of the LLM recordings (one directory per set).
LLM_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "llm"
#: The routing a recording was made with (replay rebuilds the same model routes from it).
ROUTING_FILE = "routing.json"


class RuntimeUnavailable(RuntimeError):
    """The requested runtime cannot run this set (message says what to configure)."""


@dataclass
class EvalEnv:
    kind: RuntimeKind
    app_config: AppConfig
    runtime: AgentRuntime
    secrets: SecretStore | None = None
    llm_dir: Path | None = None
    """Where LLM answers are recorded to (real + ``--record-llm``) or replayed from (replay)."""
    recording: dict[str, Any] | None = None
    """The ``routing.json`` of a replayed recording."""

    def describe(self) -> dict[str, Any]:
        info: dict[str, Any] = {"kind": self.kind}
        try:
            info.update(self.runtime.describe())
        except Exception:  # describe() is informational
            pass
        if self.kind == "real":
            info["providers"] = sorted(self.app_config.providers)
        if self.kind in ("real", "replay"):
            info["roles"] = dict(self.app_config.models.roles)
            info["panels"] = {k: list(v) for k, v in self.app_config.models.panels.items()}
        if self.llm_dir is not None:
            info["llm_dir"] = str(self.llm_dir)
        if self.recording is not None:
            info["recorded_at"] = self.recording.get("recorded_at")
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


def make_env(
    kind: RuntimeKind,
    *,
    llm_dir: Path | None = None,
    sdk_retries: bool = True,
    max_feedback_bytes: int | None = None,
) -> EvalEnv:
    """The environment of ``kind``; ``llm_dir`` is the recording directory ``replay`` reads.
    ``sdk_retries=False`` (real): the providers' SDK clients never repeat a request on their own, so
    every HTTP request is one the runtime counts. ``max_feedback_bytes`` (real): see
    :class:`~orange_runtime.runtime.PydanticAIRuntime`."""
    if kind == "demo":
        from orange_core.explore.demo import build_demo_runtime, demo_app_config

        return EvalEnv(kind="demo", app_config=demo_app_config(), runtime=build_demo_runtime())
    if kind == "replay":
        return replay_env(llm_dir if llm_dir is not None else LLM_FIXTURES)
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
        from orange_runtime.models import build_model, build_probe_model
        from orange_runtime.runtime import PydanticAIRuntime
    except ImportError as exc:  # orange-runtime not installed in this environment
        raise RuntimeUnavailable(
            f"orange-runtime is not importable ({exc}); run 'uv sync --all-packages'"
        ) from None
    secrets = SecretStore()
    return EvalEnv(
        kind="real",
        app_config=app,
        runtime=PydanticAIRuntime(
            ProviderResolverImpl(app, secrets),
            model_factory=build_model if sdk_retries else build_probe_model,
            max_feedback_bytes=max_feedback_bytes,
        ),
        secrets=secrets,
    )


def recording_env(env: EvalEnv, llm_dir: Path, *, set_name: str | None = None) -> EvalEnv:
    """``env`` (a real one) with every answer recorded to ``llm_dir`` (replaces older answers to the
    same requests), and ``llm_dir/routing.json`` describing the routing (no keys, no URLs)."""
    from orange_core.llm_cache import CachingRuntime, LlmCacheStore

    llm_dir.mkdir(parents=True, exist_ok=True)
    routing = {
        "format": 1,
        "set": set_name,
        "recorded_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "models": env.app_config.models.model_dump(mode="json"),
        "providers": sorted(env.app_config.providers),
    }
    (llm_dir / ROUTING_FILE).write_text(json.dumps(routing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return EvalEnv(
        kind=env.kind,
        app_config=env.app_config,
        runtime=CachingRuntime(env.runtime, LlmCacheStore(llm_dir), "record"),
        secrets=env.secrets,
        llm_dir=llm_dir,
    )


def replay_env(llm_dir: Path) -> EvalEnv:
    """Recorded answers only (see the module docstring); :class:`RuntimeUnavailable` without any."""
    from orange_core.llm_cache import CachingRuntime, LlmCacheStore

    routing_file = llm_dir / ROUTING_FILE
    if not routing_file.is_file():
        raise RuntimeUnavailable(
            f"no LLM recordings in {llm_dir} (no {ROUTING_FILE}); record them with "
            "'--runtime real --record-llm', or run with --runtime demo / real."
        )
    try:
        routing = json.loads(routing_file.read_text(encoding="utf-8"))
        models = ModelsSection.model_validate(routing.get("models") or {})
    except (ValueError, TypeError) as exc:
        raise RuntimeUnavailable(f"{routing_file} is unreadable ({exc}); record the set again") from None
    return EvalEnv(
        kind="replay",
        app_config=AppConfig(models=models),
        runtime=CachingRuntime(None, LlmCacheStore(llm_dir), "replay"),
        llm_dir=llm_dir,
        recording=routing,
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
