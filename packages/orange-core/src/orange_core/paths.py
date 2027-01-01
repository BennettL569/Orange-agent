"""Well-known filesystem locations: Orange home (``~/.orange``) and the workspace layout (plan §5.1).

Orange home
-----------
``ORANGE_HOME`` (default ``~/.orange``) holds machine-level state. It is created lazily with mode
0700 the first time :func:`orange_home` is called. See :class:`HomePaths` for its contents.

Workspace layout
----------------
::

    my-project/
    ├─ orange.toml  ORANGE.md  AGENTS.md  .gitignore
    ├─ .orange/            events/ (authoritative log), skills/, prompts/, kb.lock.json   (in git)
    ├─ .orange-cache/      state.db, sessions/, traces/, index/, llm/, http/, downloads/, backups/,
    │                      budget-inflight/ (markers of metered calls in flight); may be relocated to
    │                      ``~/.orange/workspaces/<workspace_id>/`` (``orange_core.cache_location``)
    ├─ direction/          direction.md, clarifications.md, scan.md, reports/ (explore reports)
    ├─ points/  experiments/  papers/  knowledge/
    ├─ data/               raw/ (read-only inputs), processed/
    ├─ results/            figures/, tables/
    └─ references/         pdf/, parsed/, notes/
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from orange_core.errors import PermissionDenied

__all__ = [
    "CACHE_DIR_NAME",
    "HomePaths",
    "WorkspacePaths",
    "ensure_private_dir",
    "home_paths",
    "orange_home",
]

ENV_ORANGE_HOME = "ORANGE_HOME"
PRIVATE_DIR_MODE = 0o700
#: Name of the cache folder inside a workspace (git-ignored, left out of exports).
CACHE_DIR_NAME = ".orange-cache"


def ensure_private_dir(path: Path) -> Path:
    """Create ``path`` (and parents) if missing; directories created here get mode 0700."""
    if not path.is_dir():
        path.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIR_MODE)
        os.chmod(path, PRIVATE_DIR_MODE)  # mkdir's mode is filtered through the umask
    return path


def orange_home(*, create: bool = True) -> Path:
    """Orange home directory: ``$ORANGE_HOME`` if set, else ``~/.orange`` (created 0700 on first use)."""
    raw = os.environ.get(ENV_ORANGE_HOME)
    home = Path(raw).expanduser() if raw else Path.home() / ".orange"
    home = home.absolute()
    if create:
        ensure_private_dir(home)
    return home


@dataclass(frozen=True)
class HomePaths:
    """Files and directories under Orange home (ARCHITECTURE.md §3). Nothing is created eagerly."""

    root: Path

    @property
    def config_toml(self) -> Path:
        """App defaults: providers, API credentials refs, model routing, locale (``AppConfig``)."""
        return self.root / "config.toml"

    @property
    def durable_sqlite(self) -> Path:
        """DBOS system database for durable jobs."""
        return self.root / "durable.sqlite"

    @property
    def server_json(self) -> Path:
        """Running server descriptor (0600): pid, port, token, version."""
        return self.root / "server.json"

    @property
    def server_sock(self) -> Path:
        return self.root / "server.sock"

    @property
    def workspaces_json(self) -> Path:
        """Registry ``{workspace_id: {path, name, last_opened}}``."""
        return self.root / "workspaces.json"

    @property
    def skills(self) -> Path:
        """L2 user-global skills."""
        return self.root / "skills"

    @property
    def knowledge(self) -> Path:
        return self.root / "knowledge"

    @property
    def memory(self) -> Path:
        return self.root / "memory"

    @property
    def prompts(self) -> Path:
        """User-level prompt overrides (layer between workspace and built-in prompts)."""
        return self.root / "prompts"

    @property
    def venues_imports(self) -> Path:
        return self.root / "venues" / "imports"

    @property
    def cache(self) -> Path:
        return self.root / "cache"

    @property
    def update_check(self) -> Path:
        """Result of the last update check and the reminder bookkeeping (``orange_core.updates``)."""
        return self.cache / "update-check.json"

    @property
    def backups(self) -> Path:
        """Backups made before an update or by ``orange self backup`` (one folder each)."""
        return self.root / "backups"

    @property
    def runtime(self) -> Path:
        """Installer-managed runtime (``packaging/install.sh``): ``env/`` (Orange's environment),
        ``python/`` (the uv-managed interpreter), ``bin/uv``, ``wheels/<version>/``, ``install.toml``
        (the installer's record), ``components/``."""
        return self.root / "runtime"

    @property
    def runtime_env(self) -> Path:
        """Orange's own environment, made by ``packaging/install.sh`` (``bin/orange`` is the command)."""
        return self.runtime / "env"

    @property
    def components(self) -> Path:
        """Optional components, one folder each (``orange_core.components``; plan §5.16)."""
        return self.runtime / "components"

    @property
    def crash_reports(self) -> Path:
        """Scrubbed local crash reports (``[telemetry] crash_reports``; :mod:`orange_core.privacy.crash`)."""
        return self.root / "crash-reports"

    @property
    def scores_seen(self) -> Path:
        """Per project, the research points shown with their score (:mod:`orange_core.explore.scores_seen`)."""
        return self.root / "scores-seen"

    @property
    def secrets_file(self) -> Path:
        """Passphrase-encrypted secrets (headless Linux fallback only)."""
        return self.root / "secrets.enc"

    @property
    def workspace_caches(self) -> Path:
        """Parent folder of the relocated workspace caches (:meth:`workspace_cache`)."""
        return self.root / "workspaces"

    def workspace_cache(self, workspace_id: str) -> Path:
        """Relocated ``.orange-cache`` of a workspace that lives on a sync, network or external drive
        (plan §5.1, ``orange cache move``; see :mod:`orange_core.cache_location`)."""
        return self.workspace_caches / workspace_id

    def ensure(self, path: Path) -> Path:
        """Create a directory under home with private permissions and return it."""
        ensure_private_dir(self.root)
        return ensure_private_dir(path)


def home_paths(*, create: bool = True) -> HomePaths:
    return HomePaths(orange_home(create=create))


@dataclass(frozen=True)
class WorkspacePaths:
    """Every well-known path of a workspace rooted at ``root`` (plan §5.1). Pure: creates nothing.

    ``cache_root`` is the folder that holds the rebuildable cache when it was moved off the workspace
    (``~/.orange/workspaces/<id>/``, :func:`orange_core.cache_location.resolve_cache_dir`); ``None`` means
    the default ``<root>/.orange-cache``. Every cache path derives from :attr:`cache_dir`.
    """

    root: Path
    cache_root: Path | None = None

    # --- top-level files ---------------------------------------------------------------------
    @property
    def orange_toml(self) -> Path:
        return self.root / "orange.toml"

    @property
    def orange_md(self) -> Path:
        return self.root / "ORANGE.md"

    @property
    def agents_md(self) -> Path:
        return self.root / "AGENTS.md"

    @property
    def gitignore(self) -> Path:
        return self.root / ".gitignore"

    # --- .orange (project state, in git) ------------------------------------------------------
    @property
    def dot_orange(self) -> Path:
        return self.root / ".orange"

    @property
    def events_dir(self) -> Path:
        """Authoritative event log: monthly ``YYYY-MM.jsonl`` files."""
        return self.dot_orange / "events"

    @property
    def skills_dir(self) -> Path:
        """L3 project skills (shared with the project)."""
        return self.dot_orange / "skills"

    @property
    def prompts_dir(self) -> Path:
        """Project-level prompt overrides (highest prompt layer)."""
        return self.dot_orange / "prompts"

    @property
    def kb_lock(self) -> Path:
        """Pins skill / knowledge-pack versions and the embedding model."""
        return self.dot_orange / "kb.lock.json"

    # --- .orange-cache (git-ignored, rebuildable) ---------------------------------------------
    @property
    def default_cache_dir(self) -> Path:
        """``<root>/.orange-cache``: where the cache lives unless it was moved (:attr:`cache_root`)."""
        return self.root / CACHE_DIR_NAME

    @property
    def cache_dir(self) -> Path:
        return self.cache_root if self.cache_root is not None else self.default_cache_dir

    @property
    def cache_relocated(self) -> bool:
        """True when the cache lives outside the workspace (``~/.orange/workspaces/<id>/``)."""
        return self.cache_root is not None

    @property
    def state_db(self) -> Path:
        return self.cache_dir / "state.db"

    @property
    def sessions(self) -> Path:
        return self.cache_dir / "sessions"

    @property
    def traces(self) -> Path:
        return self.cache_dir / "traces"

    @property
    def index(self) -> Path:
        return self.cache_dir / "index"

    @property
    def llm_cache(self) -> Path:
        return self.cache_dir / "llm"

    @property
    def http_cache(self) -> Path:
        return self.cache_dir / "http"

    @property
    def downloads(self) -> Path:
        return self.cache_dir / "downloads"

    @property
    def backups(self) -> Path:
        return self.cache_dir / "backups"

    @property
    def budget_inflight(self) -> Path:
        """Markers of metered model calls in flight (``orange_core.budget.metered``, "Executions");
        created on first use, not part of :meth:`layout_dirs`."""
        return self.cache_dir / "budget-inflight"

    # --- user-visible tree --------------------------------------------------------------------
    @property
    def direction(self) -> Path:
        return self.root / "direction"

    @property
    def direction_md(self) -> Path:
        return self.direction / "direction.md"

    @property
    def direction_reports(self) -> Path:
        """Explore reports (one markdown file per autonomous window)."""
        return self.direction / "reports"

    @property
    def points(self) -> Path:
        return self.root / "points"

    @property
    def experiments(self) -> Path:
        return self.root / "experiments"

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def data_raw(self) -> Path:
        return self.data / "raw"

    @property
    def data_processed(self) -> Path:
        return self.data / "processed"

    @property
    def results(self) -> Path:
        return self.root / "results"

    @property
    def results_figures(self) -> Path:
        return self.results / "figures"

    @property
    def results_tables(self) -> Path:
        return self.results / "tables"

    @property
    def papers(self) -> Path:
        return self.root / "papers"

    @property
    def references(self) -> Path:
        return self.root / "references"

    @property
    def references_pdf(self) -> Path:
        return self.references / "pdf"

    @property
    def references_parsed(self) -> Path:
        return self.references / "parsed"

    @property
    def references_notes(self) -> Path:
        return self.references / "notes"

    @property
    def knowledge(self) -> Path:
        return self.root / "knowledge"

    # --- helpers ------------------------------------------------------------------------------
    def layout_dirs(self) -> list[Path]:
        """All directories that make up the §5.1 layout, parents before children."""
        return [
            self.dot_orange,
            self.events_dir,
            self.skills_dir,
            self.cache_dir,
            self.sessions,
            self.traces,
            self.index,
            self.llm_cache,
            self.http_cache,
            self.downloads,
            self.backups,
            self.direction,
            self.direction_reports,
            self.points,
            self.experiments,
            self.data,
            self.data_raw,
            self.data_processed,
            self.results,
            self.results_figures,
            self.results_tables,
            self.papers,
            self.references,
            self.references_pdf,
            self.references_parsed,
            self.references_notes,
            self.knowledge,
        ]

    def ensure_layout(self) -> list[Path]:
        """Create missing layout directories; returns the ones that were created."""
        created = []
        for d in self.layout_dirs():
            if not d.is_dir():
                d.mkdir(parents=True, exist_ok=True)
                created.append(d)
        return created

    def resolve_inside(self, relative: str | os.PathLike[str]) -> Path:
        """Resolve a user-supplied path against the workspace and refuse anything outside it.

        Real-path containment (plan §5.17 item 6): symlinks and ``..`` are resolved first, so a link
        pointing outside the workspace is rejected too.
        """
        root = self.root.resolve()
        candidate = (root / relative).resolve()
        if candidate != root and root not in candidate.parents:
            raise PermissionDenied(
                "path escapes the workspace", details={"path": str(relative), "workspace": str(root)}
            )
        return candidate
