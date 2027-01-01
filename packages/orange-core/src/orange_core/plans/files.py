"""``contract.yaml``: the locked plan as a file in the folder of its experiment.

Every version is ``contract-v<n>.yaml``; ``contract.yaml`` is the one in force. Run records
(``contract_sha256``) and reproduction packages name this file. The event log is the truth and the files are
copies: :func:`write_plan_files` renders them from the state, so it can run at any time. A file is replaced only
when it holds the text of some version of this very plan, be it with the line ends of Windows (git can convert
them); anything else (edited by hand, a link) is left alone.
"""

from __future__ import annotations

import logging
import stat
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from orange_core.kb.files import atomic_write_text
from orange_core.plans.events import PlanVersion, PointPlan
from orange_core.plans.model import PlanClaim, PlanContent, PlannedItem, PlannedMetric, card_hypothesis

if TYPE_CHECKING:  # pragma: no cover
    from orange_core.events import Event
    from orange_core.workspace import Workspace

__all__ = [
    "CONTRACT_FILE",
    "CONTRACT_VERSION",
    "Contract",
    "contract_path",
    "contract_text",
    "file_state",
    "holds_contract",
    "remove_plan_files",
    "subscribe_plan_files",
    "write_plan_files",
]

log = logging.getLogger(__name__)

CONTRACT_VERSION = 1
CONTRACT_FILE = "contract.yaml"
_HEAD = (
    "# Experiment plan written by Orange. Orange does not read changes made here: change the plan in Orange.\n"
)


class Contract(BaseModel):
    """``experiments/<E>/contract.yaml``. Fields without content are left out of the file."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    schema_version: int = CONTRACT_VERSION
    point: str
    """Research point (``P0007``)."""
    title: str
    version: int = Field(ge=1)
    locked_at: str
    """UTC."""
    reason: str = ""
    """Why the plan changed (from version 2)."""
    hypothesis: str
    card_hypothesis: str = ""
    """The card's hypothesis at the lock, when the plan words it differently."""
    method: str = ""
    """The card's method at the lock."""
    steps: str = ""
    """What to do."""
    metrics: list[PlannedMetric]
    baselines: list[PlannedItem]
    datasets: list[PlannedItem]
    """Datasets or test cases."""
    seeds: int | Literal["none"]
    """Per method and dataset; ``none``: the computation has no randomness."""
    ablations: list[PlannedItem] = Field(default_factory=list)
    success: str
    stop: str
    budget: str = ""
    limits: str = ""
    """What the result will not show."""


def _filled(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _filled(v) for k, v in value.items() if v not in ("", [], None)}
    return [_filled(v) for v in value] if isinstance(value, list) else value


def contract_text(
    plan: PlanContent, claim: PlanClaim, *, point: str, title: str, version: int, locked_at: str, reason: str
) -> str:
    """The text of ``contract.yaml`` for a plan that is complete."""
    contract = Contract(
        point=point,
        title=title,
        version=version,
        locked_at=locked_at,
        reason=reason,
        card_hypothesis=card_hypothesis(plan, claim),
        method=claim.method,
        **{name: getattr(plan, name) for name in PlanContent.model_fields},
    )
    doc = _filled(contract.model_dump(mode="json"))
    return _HEAD + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120)


# --------------------------------------------------------------------------------------------
# the files
# --------------------------------------------------------------------------------------------


def _files(plan: PointPlan) -> dict[str, str]:
    """Path in the project → the text Orange writes there."""
    files = {f"{v.dir}/contract-v{v.version}.yaml": v.contract for v in plan.versions}
    if plan.locked is not None:
        files[contract_path(plan, plan.locked)] = plan.locked.contract
    return files


def contract_path(plan: PointPlan, version: PlanVersion) -> str:
    in_force = version.version == len(plan.versions)
    return f"{version.dir}/" + (CONTRACT_FILE if in_force else f"contract-v{version.version}.yaml")


def _found(root: Path, rel: str) -> bytes | None:
    """What lies at ``rel`` (``None``: nothing). A link or a folder in its place reads as empty, which no version
    of a plan is. Raises ``OSError`` where Orange cannot look or does not write: no permission, a linked folder."""
    path = root / rel
    try:
        if path.parent.resolve() != root.resolve() / Path(rel).parent:
            raise OSError("its folder is a link")
        return path.read_bytes() if stat.S_ISREG(path.lstat().st_mode) else b""
    except FileNotFoundError:
        return None


def _is_own(plan: PointPlan, found: bytes) -> bool:
    """Whether it is the text of a version of ``plan``."""
    return _lf(found) in {v.contract.encode("utf-8") for v in plan.versions}


def _lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def holds_contract(ws: Workspace, folder: str) -> bool:
    """Whether an experiment folder already holds such a file (or is a link)."""
    try:
        found = _found(ws.root, f"{folder}/{CONTRACT_FILE}")
    except OSError:
        return True
    return found is not None or any((ws.root / folder).glob("contract-v*.yaml"))


def file_state(ws: Workspace, plan: PointPlan, version: PlanVersion) -> Literal["ok", "missing", "changed"]:
    """Of the file of ``version``. ``missing``: it could not be written, or not be read (an earlier version may
    still lie there); ``changed``: somebody put something else there."""
    try:
        found = _found(ws.root, contract_path(plan, version))
    except OSError:
        return "missing"
    if found is not None and _lf(found) == version.contract.encode("utf-8"):
        return "ok"
    return "missing" if found is None or _is_own(plan, found) else "changed"


def write_plan_files(ws: Workspace, pid: str | None = None) -> None:
    """Write the files of the plan of ``pid`` (of every plan without one) that are not as they should be.
    A file that cannot be written is logged; the next call tries again."""
    plans = list(ws.state.plans.plans.values()) if pid is None else [ws.state.plans.of(pid)]
    for plan in plans:
        for rel, text in _files(plan).items():
            try:
                found = _found(ws.root, rel)
                if found == text.encode("utf-8") or (found is not None and not _is_own(plan, found)):
                    continue
                atomic_write_text(ws.root / rel, text)
                (ws.root / rel).chmod(0o644)
            except OSError as exc:
                log.warning("cannot write %s: %s", rel, exc)


def remove_plan_files(ws: Workspace, plan: PointPlan) -> None:
    """Delete the files that still hold a version of ``plan`` (the research point was deleted for good)."""
    for rel in _files(plan):
        try:
            found = _found(ws.root, rel)
            if found is not None and _is_own(plan, found):
                (ws.root / rel).unlink()
        except OSError as exc:
            log.warning("cannot remove %s: %s", rel, exc)


def subscribe_plan_files(ws: Workspace) -> Callable[[], None]:
    """Keep the files current: after each commit, write those of the plans the new events touched. Subscribe
    before :func:`orange_core.snapshots.subscribe_snapshots`, so that they are part of the version. Returns the
    unsubscribe function."""

    def on_events(events: Iterable[Event]) -> None:
        for pid in dict.fromkeys(e.subject for e in events if e.type.startswith("plan.") and e.subject):
            write_plan_files(ws, pid)

    return ws.subscribe(on_events)
