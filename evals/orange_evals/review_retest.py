"""Maintainer retest of the reasoning-defect prompts, with read-only project inputs and a hard cap.

The real runtime is used only after ``--yes``. ``--demo`` uses Orange's scripted runtime, an isolated
home and memory secrets. Project copies and model answers live under the chosen private output folder;
answer files contain the models' text unchanged and must be kept private.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import logging
import math
import os
import re
import shutil
import signal
import sys
import tempfile
import threading
import uuid
import weakref
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import filelock
from orange_core.errors import BudgetExceeded, OrangeError, PriceUnknown
from orange_core.runtime_api import AgentCall, AgentResult, AgentRuntime, ModelRef, Usage
from pydantic import ValidationError

from orange_evals.datasets import DatasetError, ReviewRuleItem, load_set

RULE = "defects-1"
REVIEWER_OUTPUT_GUESS = 2500
CHECK_OUTPUT_GUESS = 900
#: What the correction of an invalid answer may add to the second request of a call; the runtime does not
#: send a larger one.
FEEDBACK_BYTES = 32_000

_LEDGER_LOCK_GUARD = threading.Lock()
_LEDGER_THREAD_LOCKS: dict[Path, threading.Lock] = {}
_LEDGER_ASYNC_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[Path, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


def _resolved_path(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def _inside(path: Path, folder: Path) -> bool:
    """Whether ``path`` is ``folder`` or lies in it, by file identity: a volume may ignore upper and
    lower case. The part of ``path`` that does not exist yet cannot be the folder."""
    if path == folder or folder in path.parents:
        return True
    return folder.exists() and any(p.exists() and p.samefile(folder) for p in (path, *path.parents))


def _is_real_ledger(path: Path) -> bool:
    return str(path) != os.devnull


def _ledger_key(path: Path) -> Path:
    return _resolved_path(path) if _is_real_ledger(path) else path


def _ledger_thread_lock(path: Path) -> threading.Lock:
    key = _ledger_key(path)
    with _LEDGER_LOCK_GUARD:
        lock = _LEDGER_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LEDGER_THREAD_LOCKS[key] = lock
        return lock


def _ledger_async_lock(path: Path) -> asyncio.Lock:
    key = _ledger_key(path)
    loop = asyncio.get_running_loop()
    with _LEDGER_LOCK_GUARD:
        per_loop = _LEDGER_ASYNC_LOCKS.get(loop)
        if per_loop is None:
            per_loop = {}
            _LEDGER_ASYNC_LOCKS[loop] = per_loop
        lock = per_loop.get(key)
        if lock is None:
            lock = asyncio.Lock()
            per_loop[key] = lock
        return lock


def _pending_path(ledger: Path) -> Path:
    return ledger.with_name(f".{ledger.name}.pending.json")


def _ledger_lock_path(ledger: Path) -> Path:
    return ledger.with_name(f".{ledger.name}.lock")


class RetestUsage(ValueError):
    """Invalid arguments, routing, prices, or an incompatible resume folder."""


class CapReached(BudgetExceeded):
    """The next call's worst case would exceed the cap; no request was sent."""

    code = "budget.retest_cap"


#: Fields that name a model, a family or an item: a resume and the report read them back.
_VERBATIM_KEYS = frozenset(
    {"item", "group", "outcome", "verdict", "model", "family", "raised_by", "missing", "digest", "works_source"}
)


class Redactor:
    """Replaces absolute paths and provider URLs in texts for people. Files that are read back
    (answers, run.json, the ledger) are never passed through it."""

    def __init__(self) -> None:
        self._replacements: list[tuple[str, re.Pattern[str], str]] = []

    def add_path(self, value: str | Path, replacement: str) -> None:
        path = Path(value).expanduser()
        for form in dict.fromkeys((str(path.absolute()), str(path.resolve()))):
            if form != "/":
                self._add(form, rf"(?<![\w.\-]){re.escape(form)}(?![\w\-])", replacement)

    def add_url(self, value: str | None, replacement: str) -> None:
        if value and "://" in value:
            self._add(value, re.escape(value), replacement)

    def _add(self, text: str, pattern: str, replacement: str) -> None:
        self._replacements.append((text, re.compile(pattern), replacement))
        self._replacements.sort(key=lambda entry: len(entry[0]), reverse=True)

    def text(self, value: str) -> str:
        for _text, pattern, new in self._replacements:
            value = pattern.sub(lambda _m, new=new: new, value)
        return value

    def error_text(self, value: str) -> str:
        from orange_core.secrets import redact

        return redact(self.text(value))

    def data(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, (list, tuple)):
            return [self.data(item) for item in value]
        if isinstance(value, dict):
            return {str(k): item if k in _VERBATIM_KEYS else self.data(item) for k, item in value.items()}
        return value


def _json_digest(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _write_json(path: Path, value: Any, redactor: Redactor | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = redactor.data(value) if redactor is not None else value
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _copy_file(source: Path, target: Path) -> None:
    if source.is_symlink() or not source.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target, follow_symlinks=False)


def _copy_tree(source: Path, target: Path) -> None:
    if source.is_symlink() or not source.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = [name for name in dirnames if not (here / name).is_symlink()]
        for name in filenames:
            _copy_file(here / name, target / here.relative_to(source) / name)


def copy_project(src: Path, dst: Path, *, label: str = "project") -> None:
    """Copy only project configuration, event state, local overrides and the offline HTTP cache."""
    src = src.expanduser().resolve()
    dst = dst.expanduser().resolve()
    orange_toml = src / "orange.toml"
    if orange_toml.is_symlink() or not orange_toml.is_file():
        raise RetestUsage(f"{label} is not an Orange project (orange.toml is missing)")
    if _inside(dst, src):
        raise RetestUsage("the scratch copy must be outside the source project")
    try:
        dst.mkdir(parents=True, exist_ok=True)
        _copy_file(orange_toml, dst / "orange.toml")
        _copy_file(src / "ORANGE.md", dst / "ORANGE.md")
        _copy_file(src / "AGENTS.md", dst / "AGENTS.md")
        _copy_tree(src / ".orange", dst / ".orange")
        # This includes literature.sqlite-wal / -shm when SQLite has them. No link is followed.
        cache_dir = src / ".orange-cache"
        if not cache_dir.is_symlink():
            _copy_tree(cache_dir / "http", dst / ".orange-cache" / "http")
    except OSError as exc:
        raise RetestUsage(f"project {label} cannot be read") from exc


def input_bound(call: AgentCall[Any]) -> int:
    schema = json.dumps(call.output_type.model_json_schema(), ensure_ascii=False, sort_keys=True)
    size = sum(len(text.encode("utf-8")) for text in (call.instructions, call.user_prompt, schema))
    return size // 2 + 1000


def _worst_usage(call: AgentCall[Any], max_output_tokens: int) -> Usage:
    bound = input_bound(call)
    # Request 1: bound input + full output. Request 2 adds to its input request 1's output and the
    # correction of it, which the runtime limits. No call has tools, so nothing else can be added.
    return Usage(
        requests=2,
        input_tokens=2 * bound + max_output_tokens + FEEDBACK_BYTES // 2,
        output_tokens=2 * max_output_tokens,
    )


def _demo_price(usage: Usage) -> float:
    return (usage.input_tokens + usage.output_tokens) / 1000 * 0.002


def _worst_case_usd(call: AgentCall[Any], catalog: Any, max_output_tokens: int) -> float:
    usage = _worst_usage(call, max_output_tokens)
    if call.model.provider == "demo":
        return _demo_price(usage)
    if catalog is None:
        raise RetestUsage(f"no price is available for {call.model.ref}")
    from orange_core.budget.metered import price_usage

    estimate = catalog.estimate_usd(
        call.model, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens
    )
    if estimate is None or not math.isfinite(estimate) or estimate < 0:
        raise RetestUsage(f"no price is available for {call.model.ref}")
    # Some providers charge more for input they write to their cache than for plain input.
    written = usage.model_copy(update={"cache_write_tokens": usage.input_tokens})
    return max(float(estimate), price_usage(call.model, written, catalog)[0] or 0.0)


def _validate_cost(value: Any, source: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RetestUsage(f"{source} is unreadable; use a new output directory")
    amount = float(value)
    if not math.isfinite(amount) or amount < 0:
        raise RetestUsage(f"{source} is unreadable; use a new output directory")
    return amount


def _read_ledger_rows(path: Path) -> list[dict[str, Any]]:
    if not _is_real_ledger(path) or not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or "cost_cny" not in row:
                raise RetestUsage("ledger.jsonl is unreadable; use a new output directory")
            _validate_cost(row["cost_cny"], "ledger.jsonl")
            rows.append(row)
    except RetestUsage:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RetestUsage("ledger.jsonl is unreadable; use a new output directory") from exc
    return rows


def _read_pending(ledger: Path) -> dict[str, Any] | None:
    if not _is_real_ledger(ledger):
        return None
    pending = _pending_path(ledger)
    if not pending.exists():
        return None
    try:
        data = json.loads(pending.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RetestUsage("ledger pending state is unreadable; use a new output directory") from exc
    if not isinstance(data, dict) or not isinstance(data.get("call_id"), str) or "worst_case_cny" not in data:
        raise RetestUsage("ledger pending state is unreadable; use a new output directory")
    _validate_cost(data["worst_case_cny"], "ledger pending state")
    return data


def _ledger_spent(path: Path) -> float:
    rows = _read_ledger_rows(path)
    total = sum(float(row["cost_cny"]) for row in rows)
    seen_ids = {row["call_id"] for row in rows if isinstance(row.get("call_id"), str)}
    pending = _read_pending(path)
    if pending is not None and pending["call_id"] not in seen_ids:
        total += float(pending["worst_case_cny"])
    return total


def _item_ledger_spent(path: Path, item_key: str) -> float:
    rows = _read_ledger_rows(path)
    prefix = f"review-retest:{item_key}:"
    total = 0.0
    seen_ids: set[str] = set()
    for row in rows:
        if isinstance(row.get("call_id"), str):
            seen_ids.add(row["call_id"])
        row_item = row.get("item")
        if row_item == item_key or (row_item is None and str(row.get("idem", "")).startswith(prefix)):
            total += float(row["cost_cny"])
    pending = _read_pending(path)
    if pending is not None and pending["call_id"] not in seen_ids:
        pending_item = pending.get("item")
        if pending_item == item_key or (pending_item is None and str(pending.get("idem", "")).startswith(prefix)):
            total += float(pending["worst_case_cny"])
    return total


def _append_ledger_row(ledger: Path, row: dict[str, Any]) -> None:
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(ledger, 0o600)


def _reconcile_ledger_pending(ledger: Path) -> None:
    pending = _read_pending(ledger)
    if pending is None:
        return
    rows = _read_ledger_rows(ledger)
    seen_ids = {row["call_id"] for row in rows if isinstance(row.get("call_id"), str)}
    if pending["call_id"] not in seen_ids:
        worst_cny = float(pending["worst_case_cny"])
        spent = sum(float(row["cost_cny"]) for row in rows) + worst_cny
        entry: dict[str, Any] = {
            "call_id": pending["call_id"],
            "idem": pending.get("idem", ""),
            "model": pending.get("model", ""),
            "prompt_ref": pending.get("prompt_ref", ""),
            "status": "interrupted",
            "cost_cny": worst_cny,
            "worst_case_cny": worst_cny,
            "spent_cny": spent,
        }
        if pending.get("item"):
            entry["item"] = pending["item"]
        _append_ledger_row(ledger, entry)
    _pending_path(ledger).unlink(missing_ok=True)


def _is_local_model(catalog: Any, provider: str) -> bool:
    return bool(catalog is not None and hasattr(catalog, "is_local") and catalog.is_local(provider))


class CappedRuntime:
    """Serialize calls across all instances on one ledger and admit each only within the cap."""

    def __init__(
        self,
        inner: AgentRuntime,
        catalog: Any,
        cap_cny: float,
        usd_to_cny: float,
        ledger: Path,
        max_output_tokens: int,
        *,
        on_result: Callable[[AgentCall[Any], AgentResult[Any]], None] | None = None,
    ) -> None:
        if not math.isfinite(usd_to_cny) or usd_to_cny <= 0:
            raise RetestUsage("usd_to_cny must be a positive finite number")
        self.inner = inner
        self.catalog = catalog
        self.cap_cny = cap_cny
        self.usd_to_cny = usd_to_cny
        self.ledger = ledger
        self.max_output_tokens = max_output_tokens
        self.on_result = on_result
        # Fail fast if an existing ledger or pending state in this folder is unreadable.
        _ledger_spent(ledger)

    @property
    def spent_cny(self) -> float:
        return _ledger_spent(self.ledger)

    def describe(self) -> dict[str, Any]:
        return self.inner.describe()

    def worst_case_usd(self, call: AgentCall[Any]) -> float:
        return _worst_case_usd(call, self.catalog, self.max_output_tokens)

    def _write_pending(self, call: AgentCall[Any], *, call_id: str, worst_cny: float) -> None:
        if not _is_real_ledger(self.ledger):
            return
        row: dict[str, Any] = {
            "call_id": call_id,
            "idem": call.metadata.get("idem", ""),
            "model": call.model.ref,
            "prompt_ref": call.prompt_ref,
            "worst_case_cny": worst_cny,
        }
        if call.attribution.point_id:
            row["item"] = call.attribution.point_id
        _write_json(_pending_path(self.ledger), row)

    def _clear_pending(self) -> None:
        if _is_real_ledger(self.ledger):
            _pending_path(self.ledger).unlink(missing_ok=True)

    def _append_ledger_row(self, row: dict[str, Any]) -> None:
        _append_ledger_row(self.ledger, row)

    def _reconcile_pending(self) -> None:
        _reconcile_ledger_pending(self.ledger)

    def _book(
        self,
        call: AgentCall[Any],
        *,
        call_id: str,
        worst_cny: float,
        cost_cny: float,
        status: str,
        error: str | None = None,
    ) -> None:
        prior = sum(float(row["cost_cny"]) for row in _read_ledger_rows(self.ledger))
        row: dict[str, Any] = {
            "call_id": call_id,
            "idem": call.metadata.get("idem", ""),
            "model": call.model.ref,
            "prompt_ref": call.prompt_ref,
            "status": status,
            "cost_cny": float(cost_cny),
            "worst_case_cny": float(worst_cny),
            "spent_cny": float(prior + cost_cny),
        }
        if call.attribution.point_id:
            row["item"] = call.attribution.point_id
        if error:
            row["error"] = error
        self._append_ledger_row(row)

    def _priced_result(
        self, bounded: AgentCall[Any], result: AgentResult[Any], worst_cny: float
    ) -> tuple[float, str, str | None]:
        usage = result.usage
        cost_usd: float | None = None
        local = _is_local_model(self.catalog, result.model.provider)
        if result.model.provider == "demo":
            if usage.cost_usd is not None and math.isfinite(usage.cost_usd) and usage.cost_usd >= 0:
                cost_usd = float(usage.cost_usd)
            elif usage.input_tokens > 0 or usage.output_tokens > 0:
                cost_usd = _demo_price(usage)
        elif local:
            cost_usd = 0.0
        elif self.catalog is not None:
            from orange_core.budget.metered import price_result, price_usage

            cost_usd = price_result(result, self.catalog)[0]
            if cost_usd is None and result.model != bounded.model:
                cost_usd = price_usage(bounded.model, usage, self.catalog)[0]
            if cost_usd is None:
                cost_usd = usage.cost_usd
        else:
            cost_usd = usage.cost_usd

        actual_cny = (
            float(cost_usd) * self.usd_to_cny
            if cost_usd is not None and math.isfinite(cost_usd) and cost_usd >= 0
            else None
        )
        if result.output is None:
            booked = max(actual_cny, worst_cny) if actual_cny is not None else worst_cny
            return booked, "error", "EmptyResult"
        if local:
            return 0.0, "ok", None

        has_reported_cost = usage.cost_usd is not None and math.isfinite(usage.cost_usd) and usage.cost_usd > 0
        if result.model.provider == "demo":
            complete = (
                actual_cny is not None
                and not usage.estimated
                and (usage.input_tokens > 0 or usage.output_tokens > 0 or has_reported_cost)
            )
        else:
            complete = (
                actual_cny is not None
                and not usage.estimated
                and ((usage.input_tokens > 0 and usage.output_tokens > 0) or has_reported_cost)
            )
        if complete:
            assert actual_cny is not None
            return actual_cny, "ok", None
        booked = max(actual_cny, worst_cny) if actual_cny is not None else worst_cny
        return booked, "ok", None

    def _priced_failure_cny(self, bounded: AgentCall[Any], exc: BaseException, worst_cny: float) -> float:
        if not isinstance(exc, OrangeError) or self.catalog is None:
            return worst_cny
        details = exc.details or {}
        try:
            parts = {
                str(ref): Usage.model_validate(part)
                for ref, part in (details.get("usage_by_model") or {}).items()
            }
            usage = Usage.model_validate(details.get("usage") or {})
            served = ModelRef.parse(list(parts)[-1]) if parts else bounded.model
        except (AttributeError, TypeError, ValueError):
            return worst_cny
        if not (usage.input_tokens or usage.output_tokens or usage.cost_usd or parts):
            return worst_cny
        from orange_core.budget.metered import price_parts

        cost_usd = price_parts(served, usage, parts, self.catalog)[0]
        if cost_usd is None:
            cost_usd = usage.cost_usd
        if cost_usd is None or not math.isfinite(cost_usd) or cost_usd < 0:
            return worst_cny
        cost_cny = float(cost_usd) * self.usd_to_cny
        # The runtime itself refused to send a further request: every request before it was answered, and
        # its usage is as complete as that of a finished call.
        refused = exc.code == "runtime.usage_limit" or details.get("reason") == "feedback_limit"
        if refused and not usage.estimated and usage.input_tokens > 0 and usage.output_tokens > 0:
            return cost_cny
        return max(cost_cny, worst_cny)

    async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
        async_lock = _ledger_async_lock(self.ledger)
        thread_lock = _ledger_thread_lock(self.ledger)
        async with async_lock:
            await asyncio.to_thread(thread_lock.acquire)
            flock: filelock.FileLock | None = None
            try:
                if _is_real_ledger(self.ledger):
                    self.ledger.parent.mkdir(parents=True, exist_ok=True)
                    flock = filelock.FileLock(str(_ledger_lock_path(self.ledger)), thread_local=False)
                    await asyncio.to_thread(flock.acquire)
                    os.chmod(_ledger_lock_path(self.ledger), 0o600)
                self._reconcile_pending()
                spent = _ledger_spent(self.ledger)
                bounded = call.model_copy(
                    update={
                        "fallback_models": [],
                        "tools": [],
                        "max_requests": 2,  # an answer and, if it is invalid, its correction
                        "max_output_tokens": self.max_output_tokens,
                    }
                )
                worst_usd = self.worst_case_usd(bounded)
                worst_cny = worst_usd * self.usd_to_cny
                if not math.isfinite(worst_cny) or worst_cny < 0:
                    raise RetestUsage(f"no price is available for {bounded.model.ref}")
                tol = 1e-12 * max(1.0, self.cap_cny) if math.isfinite(self.cap_cny) else 0.0
                if spent + worst_cny > self.cap_cny + tol:
                    raise CapReached(
                        "the next call could exceed the cap; resume the same output directory with a higher --max-cost"
                    )
                call_id = uuid.uuid4().hex
                self._write_pending(bounded, call_id=call_id, worst_cny=worst_cny)
                try:
                    result = await self.inner.run(bounded)
                except BaseException as exc:
                    cost_cny = self._priced_failure_cny(bounded, exc, worst_cny)
                    self._book(
                        bounded,
                        call_id=call_id,
                        worst_cny=worst_cny,
                        cost_cny=cost_cny,
                        status="error",
                        error=type(exc).__name__,
                    )
                    self._clear_pending()
                    raise
                cost_cny, status, error = self._priced_result(bounded, result, worst_cny)
                save_exc: BaseException | None = None
                if self.on_result is not None and result.output is not None:
                    try:
                        self.on_result(bounded, result)
                    except BaseException as exc:
                        save_exc = exc
                self._book(
                    bounded,
                    call_id=call_id,
                    worst_cny=worst_cny,
                    cost_cny=cost_cny,
                    status=status,
                    error=error,
                )
                self._clear_pending()
                if save_exc is not None:
                    raise save_exc
                return result
            finally:
                if flock is not None:
                    flock.release()
                thread_lock.release()


def _context_digest(services: Any, lang: str) -> dict[str, Any]:
    from orange_core.briefing import project_briefing
    from orange_core.skills.stages import select_skills

    brief = project_briefing(services.workspace)
    skills = select_skills(services.workspace, "verify", lang)
    return {
        "briefing_sha256": brief.sha256,
        "skills": [use for use in skills.provenance() if use["mode"] == "inline"],
    }


@dataclass
class PreparedItem:
    key: str
    slug: str
    lang: str
    old_verdict: str
    group: str | None
    expected: str | None
    expected_kind: str | None
    inputs: Any
    works_source: str
    author_families: set[str]
    services: Any
    context_digest: dict[str, Any]
    answer_savers: dict[str, Callable[[AgentResult[Any]], None]]
    cache_misses: int = 0

    @property
    def skills_left_out(self) -> list[str]:
        from orange_core.skills.stages import select_skills

        return [use.name for use in select_skills(self.services.workspace, "verify", self.lang).offered]

    @property
    def input_digest(self) -> str:
        return _json_digest(
            {
                "card": self.inputs.card,
                "works": list(self.inputs.works),
                "scores": self.inputs.scores,
                "novelty": self.inputs.novelty,
                "limits": self.inputs.limits,
                "lang": self.lang,
                "author_families": sorted(self.author_families),
                "context": self.context_digest,
                "rule": RULE,
            }
        )


def _verifiers(panel: Sequence[Mapping[str, Any]], depth: str) -> list[dict[str, Any]]:
    unique: list[dict[str, Any]] = []
    for member in panel:
        if member["family"] and member["family"] not in {item["family"] for item in unique}:
            unique.append(dict(member))
    needed = 3 if depth == "deep" else 2
    if len(unique) < needed:
        raise RetestUsage(f"{depth} review needs {needed} different judge families")
    return unique[:needed]


@contextlib.contextmanager
def _offline_misses() -> Iterator[list[int]]:
    """Count the searches that are not in the recorded cache instead of logging one line for each."""
    misses = [0]

    def keep(record: logging.LogRecord) -> bool:
        missed = isinstance(record.args, tuple) and "literature.offline_miss" in record.args
        misses[0] += missed
        return not missed

    logger = logging.getLogger("orange_core.literature.service")
    logger.addFilter(keep)
    try:
        yield misses
    finally:
        logger.removeFilter(keep)


async def point_inputs(services: Any, pid: str, depth: str, *, label: str = "this project") -> dict[str, Any]:
    from orange_core.explore.pipelines import (
        VERIFY_WORKS,
        _card_literature,
        _families,
        _kept_work_summary,
        _load_point,
        _lookup_card,
        _reference_works,
        card_text,
        common_settings,
        verify_queries,
    )

    snapshot = _load_point(services, pid)
    if snapshot is None:
        raise RetestUsage(f"point {pid} does not exist in {label}")
    queries = verify_queries(snapshot, language=services.retrieval_language)
    with _offline_misses() as misses:
        literature = await _card_literature(
            services,
            queries,
            VERIFY_WORKS,
            _lookup_card(snapshot),
            references=snapshot.get("references", ()),
            reference_works=_reference_works(snapshot),
            cited=snapshot.get("cited", ()),
        )
    cache_usable = bool(literature.get("works"))
    works = list(literature.get("works") or []) if cache_usable else []
    by_key = {work["key"]: work for work in works}
    for ref in snapshot.get("closest") or []:
        summary = _kept_work_summary(ref)
        if summary["key"] not in by_key:
            works.append(summary)
            by_key[summary["key"]] = summary
    scores = {name: float(data["value"]) for name, data in snapshot.get("scores", {}).items()}
    point = services.points.get(pid)
    n_score: float | str = scores.get("N", "none")
    novelty = f"n_score={n_score}; refuted_by={point.refuted_by.key if point.refuted_by else 'none'}; (from the card)"
    score_text = ", ".join(f"{name}={scores[name]:.1f}" for name in ("N", "S", "F", "V", "C") if name in scores)
    inputs = _review_inputs(
        card=card_text(snapshot),
        works=works,
        scores=score_text or "none",
        novelty=novelty,
        limits=common_settings(services, depth)["constraints"],
    )
    return {
        "inputs": inputs,
        "works_source": "cache" if cache_usable else "card",
        "cache_misses": misses[0],
        "author_families": _families(services, snapshot.get("models", [])),
        "old_verdict": snapshot["status"],
        "lang": services.agent_language,
        "snapshot": snapshot,
    }


def _review_inputs(*, card: str, works: Sequence[dict], scores: str, novelty: str, limits: str) -> Any:
    from orange_core.explore.pipelines import works_text
    from orange_core.explore.reasoning_review import ReviewInputs

    return ReviewInputs(
        card=card, works=works, works_text=works_text(works), scores=scores, novelty=novelty, limits=limits
    )


def item_inputs(item: ReviewRuleItem, services: Any | None = None) -> dict[str, Any]:
    from orange_core.explore.pipelines import card_text, common_settings

    works = [work.model_dump(mode="json") for work in item.works]
    if services is not None:
        limits = common_settings(services, "standard")["constraints"]
    else:
        limits = (
            "Minimal verification experiment limits: at most 2 h wall-clock, 1 GPU-hours "
            "(CPU only if no GPU), 10 CNY of LLM cost per point; constructed data only."
        )
    inputs = _review_inputs(
        card=card_text(item.card.model_dump(mode="json")),
        works=works,
        scores="N=3.0, S=3.0, F=3.0, V=3.0, C=3.0",
        novelty="n_score=3; refuted_by=none; (from the card)",
        limits=limits,
    )
    return {
        "inputs": inputs,
        "works_source": "card",
        "author_families": set(),
        "old_verdict": item.expected,
        "lang": item.lang,
    }


def _answer_path(out: Path, item: PreparedItem, step: str) -> Path:
    return out / "answers" / item.slug / f"{step.replace(':', '-')}.json"


def _call_digest(services: Any, call: Any, agent_call: AgentCall[Any], item: PreparedItem) -> str:
    return _json_digest(
        {
            "prompt_ref": agent_call.prompt_ref,
            "variables": call.vars,
            "model": call.model,
            "output_type": call.output_type.__name__,
            "lang": item.lang,
            "context": item.context_digest,
            "rule": RULE,
            "avoid_families": call.avoid_families,
        }
    )


def _make_agent_call(services: Any, call: Any, item: PreparedItem, idem: str) -> AgentCall[Any]:
    attribution = services.attribution("judge", stage="verify", point_id=item.key)
    return services.make_call(
        "judge",
        call.prompt_id,
        call.vars,
        call.output_type,
        attribution=attribution,
        model_override=call.model,
        metadata={"idem": idem},
        language=item.lang,
    )


def _load_saved_answer(path: Path, digest: str, item_key: str) -> dict[str, Any]:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RetestUsage(f"a saved answer for {item_key} is unreadable") from exc
    if (
        not isinstance(saved, dict)
        or not isinstance(saved.get("result"), dict)
        or not isinstance(saved["result"].get("output"), dict)
    ):
        raise RetestUsage(f"a saved answer for {item_key} is unreadable")
    if saved.get("digest") != digest:
        raise RetestUsage(f"saved inputs for {item_key} differ; use a new output directory")
    return saved["result"]


async def _verify_saved_answers(item: PreparedItem, out: Path, depth: str) -> None:
    """Validate every existing saved answer for an item without making any model call."""
    from orange_core.explore.pipelines import _gather, scrub_keys
    from orange_core.explore.reasoning_review import ReviewCall, review_by_reasoning
    from orange_core.i18n import t

    answer_dir = out / "answers" / item.slug
    if not answer_dir.is_dir():
        return
    for file in sorted(answer_dir.glob("*.json")):
        try:
            saved = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RetestUsage(f"a saved answer for {item.key} is unreadable") from exc
        if (
            not isinstance(saved, dict)
            or not isinstance(saved.get("result"), dict)
            or not isinstance(saved["result"].get("output"), dict)
            or not isinstance(saved.get("digest"), str)
        ):
            raise RetestUsage(f"a saved answer for {item.key} is unreadable")

    services = item.services
    panel = [{"model": model.ref, "family": services.family_of(model) or ""} for model in services.judge_panel()]
    verifiers = _verifiers(panel, depth)
    allowed = {work["key"] for work in item.inputs.works}
    marker = t("explore.scrubbed_reference", item.lang)

    async def readonly_ask(call: ReviewCall) -> dict[str, Any]:
        idem = f"review-retest:{item.key}:{call.step}"
        agent_call = _make_agent_call(services, call, item, idem)
        digest = _call_digest(services, call, agent_call, item)
        path = _answer_path(out, item, call.step)
        if not path.exists():
            return {"error": {"code": "retest.not_saved"}}
        return _load_saved_answer(path, digest, item.key)

    await review_by_reasoning(
        readonly_ask,
        item.inputs,
        verifiers=verifiers,
        panel=panel,
        author_families=item.author_families,
        scrub=lambda text: scrub_keys(text, allowed, marker),
        gather=_gather,
    )


def _row_complete(row: Mapping[str, Any] | None) -> bool:
    """Whether every call the item needed was answered. A failed second opinion leaves a claim
    undecided, which is a fault of the run and not a result of the rule."""
    if not row or not row.get("outcome") or row.get("missing"):
        return False
    defects = (row.get("check") or {}).get("defects") or []
    return not any((defect.get("check") or {}).get("verdict") == "failed" for defect in defects)


async def _run_item(item: PreparedItem, out: Path, depth: str) -> dict[str, Any]:
    from orange_core.explore.pipelines import LlmSpec, _gather, _llm_step, _result_payload, scrub_keys
    from orange_core.explore.reasoning_review import ReviewCall, review_by_reasoning
    from orange_core.i18n import t

    services = item.services
    panel = [{"model": model.ref, "family": services.family_of(model) or ""} for model in services.judge_panel()]
    verifiers = _verifiers(panel, depth)
    allowed = {work["key"] for work in item.inputs.works}
    marker = t("explore.scrubbed_reference", item.lang)
    missing: list[str] = []

    async def ask(call: ReviewCall) -> dict[str, Any]:
        if call.step.startswith("check:") and any(step.startswith("reason:") for step in missing):
            # The missing list can change the claims, and the check would be paid twice.
            missing.append(call.step)
            return {"error": {"code": "retest.reviewer_missing"}}
        idem = f"review-retest:{item.key}:{call.step}"
        agent_call = _make_agent_call(services, call, item, idem)
        digest = _call_digest(services, call, agent_call, item)
        path = _answer_path(out, item, call.step)
        if path.exists():
            return _load_saved_answer(path, digest, item.key)

        def save_immediately(result: AgentResult[Any]) -> None:
            if result.output is None:
                return
            if call.avoid_families is not None:
                served = services.family_of(result.model)
                if served is None or served in call.avoid_families:
                    return
            payload = _result_payload(services, result)
            _write_json(path, {"digest": digest, "result": payload})

        spec = LlmSpec(
            role="judge",
            prompt_id=call.prompt_id,
            vars=call.vars,
            output_type=call.output_type,
            stage="verify",
            idem=idem,
            point_id=item.key,
            model_override=call.model,
            language=item.lang,
            avoid_families=call.avoid_families,
        )
        item.answer_savers[idem] = save_immediately
        try:
            result = await _llm_step(services, spec)
        finally:
            item.answer_savers.pop(idem, None)
        # An answer of a family that must not answer is as good as none: do not keep it.
        if (
            result.get("error")
            or not result.get("output")
            or result.get("family") in (call.avoid_families or ())
        ):
            missing.append(call.step)
            return result
        if not path.exists():
            _write_json(path, {"digest": digest, "result": result})
        return result

    reviewed = await review_by_reasoning(
        ask,
        item.inputs,
        verifiers=verifiers,
        panel=panel,
        author_families=item.author_families,
        scrub=lambda text: scrub_keys(text, allowed, marker),
        gather=_gather,
    )
    missing.sort()
    if reviewed is None:
        return _failed_row(item, "too_few_reviews") | {"missing": missing}
    defects = reviewed.check["defects"]
    outcome = reviewed.check["outcome"]
    return {
        "item": item.key,
        "old_verdict": item.old_verdict,
        "group": item.group,
        "expected": item.expected,
        "expected_kind": item.expected_kind,
        "outcome": outcome,
        "right": outcome == item.expected if item.expected is not None and not missing else None,
        "missing": missing,
        "fatal_raised": sum(defect["severity"] == "fatal" for defect in defects),
        "standing": sum(defect["state"] == "fatal" for defect in defects),
        "unsettled": sum(defect["state"] == "undecided" for defect in defects),
        "to_fix": sum(defect["state"] == "todo" and not defect["done"] for defect in defects),
        "works_source": item.works_source,
        "reviews": reviewed.reviews,
        "check": reviewed.check,
        "upgrade_experiment": reviewed.upgrade,
    }


def _failed_row(item: PreparedItem, error: str) -> dict[str, Any]:
    return {
        "item": item.key,
        "old_verdict": item.old_verdict,
        "group": item.group,
        "expected": item.expected,
        "outcome": None,
        "right": None,
        "error": error,
    }


def _estimate_call(item: PreparedItem, prompt_id: str, output_type: Any, claims: str | None = None) -> AgentCall[Any]:
    from orange_core.explore.reasoning_review import ReviewCall
    from orange_core.prompts import fence

    variables = {
        "card": fence(item.inputs.card),
        "works": fence(item.inputs.works_text),
    }
    if claims is None:
        from orange_core.explore.schemas import ReasoningDefects

        variables |= {
            "scores": item.inputs.scores,
            "novelty": fence(item.inputs.novelty),
            "mve_limits": fence(item.inputs.limits),
        }
        output_type = ReasoningDefects
    else:
        from orange_core.explore.schemas import DefectChecks

        variables["claims"] = claims
        output_type = DefectChecks
    call = ReviewCall("estimate", prompt_id, variables, output_type, item.services.judge_panel()[0].ref)
    agent_call = _make_agent_call(item.services, call, item, "review-retest:estimate")
    return item.services.inner_runtime.prepare(agent_call)[0]  # with the project briefing and the skills


def _price_guess(item: PreparedItem, call: AgentCall[Any], output_tokens: int) -> float:
    tokens = input_bound(call)
    rate = item.services.workspace.config.budget.usd_to_cny
    if call.model.provider == "demo":
        return _demo_price(Usage(input_tokens=tokens, output_tokens=output_tokens)) * rate
    if item.services.catalog is None:
        raise RetestUsage(f"no price is available for {call.model.ref}")
    estimate = item.services.catalog.estimate_usd(call.model, input_tokens=tokens, output_tokens=output_tokens)
    if estimate is None or not math.isfinite(estimate) or estimate < 0:
        raise RetestUsage(f"no price is available for {call.model.ref}")
    return float(estimate) * rate


def estimate_items(items: Sequence[PreparedItem], depth: str, max_output_tokens: int) -> dict[str, float]:
    from orange_core.explore.schemas import _REVIEW_LIMITS
    from orange_core.points.model import ReviewDefect
    from orange_core.points.review_rule import MAX_CLAIMS_PER_CHECK, claims_text, pick_checker

    def claim(statement: str, proof: str, quote: str = "") -> ReviewDefect:
        return ReviewDefect(
            id="", severity="fatal", kind="premise_contradicted", statement=statement, proof=proof, quote=quote,
            raised_by=[""], state="undecided",
        )

    low = checks = worst = 0.0
    claim_guess = claims_text(
        [
            claim(
                "A representative fatal claim whose length is a guess",
                "A representative derivation used only for the estimate. " * 12,
            )
        ]
    )
    for item in items:
        rate = item.services.workspace.config.budget.usd_to_cny
        panel_refs = item.services.judge_panel()
        panel = [{"model": ref.ref, "family": item.services.family_of(ref) or ""} for ref in panel_refs]
        for member in _verifiers(panel, depth):
            review = _estimate_call(item, "judge.reasoning_review", None)
            review = review.model_copy(update={"model": ModelRef.parse(member["model"])})
            low += _price_guess(item, review, REVIEWER_OUTPUT_GUESS)
            worst = max(worst, _worst_case_usd(review, item.services.catalog, max_output_tokens) * rate)
            checker = pick_checker(panel, member["family"], item.author_families)
            if checker is None:
                continue
            check = _estimate_call(item, "judge.defect_check", None, claim_guess)
            check = check.model_copy(update={"model": ModelRef.parse(checker["model"])})
            checks += _price_guess(item, check, CHECK_OUTPUT_GUESS)
            # The largest batch: as many claims as one call takes, each as long as a reviewer can write it.
            sign = "字" if item.lang.startswith("zh") else "x"
            longest = claim(*(sign * _REVIEW_LIMITS[f] for f in ("statement", "proof", "quote")))
            check = _estimate_call(
                item, "judge.defect_check", None, claims_text([longest] * MAX_CLAIMS_PER_CHECK)
            ).model_copy(update={"model": check.model})
            worst = max(worst, _worst_case_usd(check, item.services.catalog, max_output_tokens) * rate)
    return {"low_cny": low, "high_cny": low + checks, "worst_call_cny": worst}


def _run_manifest(
    items: Sequence[PreparedItem], *, depth: str, max_output_tokens: int, max_cost: float | None, demo: bool
) -> dict[str, Any]:
    first = items[0].services
    prompt_refs = {name: first.prompts.get(name).ref for name in ("judge.reasoning_review", "judge.defect_check")}
    models_by_item = {item.key: [ref.ref for ref in item.services.judge_panel()] for item in items}
    all_models = list(dict.fromkeys(ref for refs in models_by_item.values() for ref in refs))
    return {
        "format": 1,
        "created_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "rule": RULE,
        "demo": demo,
        "depth": depth,
        "max_output_tokens": max_output_tokens,
        "max_cost_cny": max_cost,
        "points": [item.key for item in items],
        "models": all_models,
        "prompt_refs": prompt_refs,
        "models_by_item": models_by_item,
        "prompt_refs_by_item": {
            item.key: {
                name: item.services.prompts.get(name).ref
                for name in ("judge.reasoning_review", "judge.defect_check")
            }
            for item in items
        },
        "input_digests": {item.key: item.input_digest for item in items},
    }


def _resume_manifest(out: Path, current: dict[str, Any], *, write: bool = True) -> dict[str, Any]:
    """Refuse what differs from the run in this folder. A plan alone (``write=False``) records nothing, so
    that it never binds a later run to its points or its cap."""
    path = out / "run.json"
    if not path.exists():
        if write:
            _write_json(path, current)
        return current
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RetestUsage("run.json is unreadable; use a new output directory") from exc
    if not isinstance(previous, dict):
        raise RetestUsage("run.json is unreadable; use a new output directory")
    old_points = previous.get("points")
    new_points = current["points"]
    if not isinstance(old_points, list) or new_points[: len(old_points)] != old_points:
        raise RetestUsage("the point list differs; only appending points is allowed")
    ignored = {
        "created_at",
        "max_cost_cny",
        "points",
        "models",
        "prompt_refs",
        "input_digests",
        "models_by_item",
        "prompt_refs_by_item",
    }
    for key in set(previous) | set(current):
        if key not in ignored and previous.get(key) != current.get(key):
            raise RetestUsage(f"run configuration differs in {key}; use a new output directory")
    for field in ("input_digests", "models_by_item", "prompt_refs_by_item"):
        prev_map = previous.get(field)
        if not isinstance(prev_map, dict):
            raise RetestUsage(f"run.json is missing {field}; use a new output directory")
        for item_key in old_points:
            if item_key not in prev_map or prev_map[item_key] != current[field][item_key]:
                raise RetestUsage(f"inputs for {item_key} differ; use a new output directory")
    old_cap = previous.get("max_cost_cny")
    new_cap = current["max_cost_cny"]
    if old_cap is not None and (new_cap is None or new_cap < old_cap):
        raise RetestUsage("a resume may only raise --max-cost")
    merged = {
        **current,
        "created_at": previous.get("created_at", current["created_at"]),
        "input_digests": {**previous.get("input_digests", {}), **current["input_digests"]},
        "models_by_item": {**previous.get("models_by_item", {}), **current["models_by_item"]},
        "prompt_refs_by_item": {**previous.get("prompt_refs_by_item", {}), **current["prompt_refs_by_item"]},
    }
    if write:
        _write_json(path, merged)
    return merged


def _load_results(out: Path) -> list[dict[str, Any]]:
    path = out / "results.json"
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RetestUsage("results.json is unreadable; use a new output directory") from exc
    if not isinstance(rows, list):
        raise RetestUsage("results.json is invalid; use a new output directory")
    return rows


def _print_table(rows: Sequence[Mapping[str, Any]]) -> None:
    print("item | old | new | fatal raised/standing/unsettled | to fix | cost CNY")
    for row in rows:
        complete = _row_complete(row)
        outcome = row["outcome"] if complete else "incomplete" if row.get("outcome") else "error"
        print(
            f"{row['item']} | {row.get('old_verdict') or '-'} | {outcome} | "
            f"{row.get('fatal_raised', '-')}/{row.get('standing', '-')}/{row.get('unsettled', '-')} | "
            f"{row.get('to_fix', '-')} | {row.get('cost_cny', 0.0):.6f}"
        )
        if not complete:
            print(f"  no usable answer: {', '.join(row.get('missing') or ['a call failed'])}; resume to ask again")
        elif row.get("group"):
            verdict = "right" if row.get("right") else "wrong"
            print(f"  group={row['group']}: {verdict}")


def _preflight_services(services: Any, *, depth: str, demo: bool) -> None:
    try:
        panel_refs = services.judge_panel()
    except PriceUnknown as exc:
        model = exc.details.get("model") or "a configured model"
        raise RetestUsage(f"no price is available for {model}") from None
    except OrangeError as exc:
        raise RetestUsage(f"invalid judge routing ({exc.code})") from None
    panel = [{"model": ref.ref, "family": services.family_of(ref) or ""} for ref in panel_refs]
    _verifiers(panel, depth)
    if demo:
        return
    if services.catalog is None:
        raise RetestUsage("no model catalog is available for pricing")
    try:
        services.catalog.require_prices(panel_refs, strict=True)
    except PriceUnknown as exc:
        model = exc.details.get("model") or "a configured model"
        raise RetestUsage(f"no price is available for {model}") from None


def _clear_scratch(root: Path) -> None:
    """Remove copies that a killed run left behind. A link is removed, never followed."""
    if root.is_symlink():
        root.unlink()
    elif root.exists():
        shutil.rmtree(root)


async def _prepare(
    args: argparse.Namespace, out: Path, scratch_root: Path, redactor: Redactor, cleanups: list[Any]
) -> tuple[list[PreparedItem], list[Any], Any]:
    from orange_core.agent_context import AgentContextRuntime
    from orange_core.explore.demo import build_demo_runtime, demo_app_config
    from orange_core.explore.services import build_services
    from orange_core.models import ModelCatalog
    from orange_core.workspace import open_workspace

    from orange_evals.runtime import RuntimeUnavailable, make_env, new_workspace

    if args.demo:
        env = type("DemoEnv", (), {})()
        env.app_config = demo_app_config()
        env.runtime = build_demo_runtime()
        env.secrets = None
    else:
        try:
            env = make_env("real", sdk_retries=False, max_feedback_bytes=FEEDBACK_BYTES)
        except RuntimeUnavailable:
            raise RetestUsage("no model runtime is configured; configure providers and routing or use --demo") from None
        except (OrangeError, OSError, ValidationError, ValueError) as exc:
            code = getattr(exc, "code", "config_error")
            raise RetestUsage(f"Orange app configuration cannot be read ({code})") from None
    for _provider, provider_cfg in env.app_config.providers.items():
        redactor.add_url(provider_cfg.base_url, "<provider-url>")
    if args.routing:
        from orange_core.config import ModelsSection, read_toml

        try:
            routing = read_toml(args.routing)
            if not isinstance(routing.get("models"), dict):
                raise RetestUsage("--routing must contain a [models] table")
            env.app_config.models = ModelsSection.model_validate(routing["models"])
        except RetestUsage:
            raise
        except (OrangeError, OSError, ValidationError, ValueError):
            raise RetestUsage("routing file cannot be read or is invalid") from None
    env.app_config.models.fallbacks = {}
    prepared: list[PreparedItem] = []

    def configure(ws: Any) -> tuple[Any, dict[str, Callable[[AgentResult[Any]], None]]]:
        from orange_core.config import ModelsSection

        config = ws.config.model_copy(deep=True)
        config.literature.external_search = "off"
        config.budget.project_limit = None
        if args.demo or args.routing:
            config.models = ModelsSection()
        else:
            config.models.fallbacks = {}
        ws.save_config(config)
        try:
            catalog = ModelCatalog.load(app_config=env.app_config).with_budget(config.budget)
        except (OrangeError, OSError, ValueError) as exc:
            code = getattr(exc, "code", "catalog_error")
            raise RetestUsage(f"model catalog cannot be read ({code})") from None
        cap = args.max_cost if args.max_cost is not None else math.inf
        answer_savers: dict[str, Callable[[AgentResult[Any]], None]] = {}

        def on_result(bounded: AgentCall[Any], result: AgentResult[Any]) -> None:
            raw_idem = str(bounded.metadata.get("idem", ""))
            base_idem = raw_idem.rsplit("#retry", 1)[0]
            saver = answer_savers.get(base_idem)
            if saver is not None:
                saver(result)

        runtime = CappedRuntime(
            env.runtime,
            catalog,
            cap,
            config.budget.usd_to_cny,
            out / "ledger.jsonl",
            args.max_output_tokens,
            on_result=on_result,
        )
        # Reading an offered skill takes requests of its own; each more would raise the worst case of every
        # call, and the cap would stop the run that much earlier.
        with_context = AgentContextRuntime(runtime, ws, offer_skills=False)
        services = build_services(ws, runtime=with_context, app_config=env.app_config, secrets=env.secrets, catalog=catalog)
        services.budget.set_limit("project", None, None, idem=f"review-retest:{ws.id}:project")
        cleanups.append(services)
        return services, answer_savers

    for project_index, group in enumerate(args.project or [], start=1):
        alias = f"p{project_index}"
        source = _resolved_path(group[0])
        if len(group) < 2:
            raise RetestUsage(f"--project {alias} needs at least one point id")
        seen_pids: set[str] = set()
        for pid in group[1:]:
            if pid in seen_pids:
                raise RetestUsage(f"duplicate point {pid} in {alias}")
            seen_pids.add(pid)
        scratch = scratch_root / alias
        copy_project(source, scratch, label=alias)
        try:
            ws = open_workspace(scratch, register=False)
            services, answer_savers = configure(ws)
        except RetestUsage:
            raise
        except OrangeError as exc:
            raise RetestUsage(f"project {alias} cannot be opened ({exc.code})") from None
        except (OSError, ValidationError, ValueError):
            raise RetestUsage(f"project {alias} cannot be opened") from None
        for pid in group[1:]:
            data = await point_inputs(services, pid, args.depth, label=alias)
            item_key = f"{alias}:{pid}"
            services.budget.set_limit("point", item_key, None, idem=f"review-retest:{ws.id}:point:{item_key}")
            prepared.append(
                PreparedItem(
                    key=item_key,
                    slug=f"{alias}-{pid}",
                    lang=data["lang"],
                    old_verdict=data["old_verdict"],
                    group=None,
                    expected=None,
                    expected_kind=None,
                    inputs=data["inputs"],
                    works_source=data["works_source"],
                    cache_misses=data["cache_misses"],
                    author_families=set(data["author_families"]),
                    services=services,
                    context_digest=_context_digest(services, data["lang"]),
                    answer_savers=answer_savers,
                )
            )
    if args.set:
        try:
            dataset = load_set(args.set)
        except (DatasetError, OSError, ValueError):
            raise RetestUsage("evaluation dataset cannot be read") from None
        selected = set(args.items or [])
        unknown = selected - {item.id for item in dataset}
        if unknown:
            raise RetestUsage(f"unknown set item(s): {', '.join(sorted(unknown))}")
        scratch = scratch_root / "set"
        ws = new_workspace(scratch, name="review-rule-retest")
        services, answer_savers = configure(ws)
        for item in dataset:
            if selected and item.id not in selected:
                continue
            data = item_inputs(item, services)
            services.budget.set_limit("point", item.id, None, idem=f"review-retest:{ws.id}:point:{item.id}")
            prepared.append(
                PreparedItem(
                    key=item.id,
                    slug=item.id,
                    lang=item.lang,
                    old_verdict=item.expected,
                    group=item.group,
                    expected=item.expected,
                    expected_kind=item.expected_kind,
                    inputs=data["inputs"],
                    works_source="card",
                    author_families=set(),
                    services=services,
                    context_digest=_context_digest(services, item.lang),
                    answer_savers=answer_savers,
                )
            )
    if not prepared:
        raise RetestUsage("no points selected")
    seen_keys: set[str] = set()
    seen_slugs: set[str] = set()
    for item in prepared:
        if item.key in seen_keys or item.slug in seen_slugs:
            raise RetestUsage(f"duplicate item {item.key}")
        seen_keys.add(item.key)
        seen_slugs.add(item.slug)
    seen_services: set[int] = set()
    for item in prepared:
        if id(item.services) in seen_services:
            continue
        seen_services.add(id(item.services))
        _preflight_services(item.services, depth=args.depth, demo=args.demo)
    return prepared, cleanups, env


async def _close(cleanups: Sequence[Any]) -> None:
    for entry in reversed(cleanups):
        try:
            await entry.literature.aclose()
        finally:
            entry.workspace.close()


async def _amain(args: argparse.Namespace, redactor: Redactor) -> int:
    out = _resolved_path(args.out)
    for project_index, group in enumerate(args.project or [], start=1):
        source = _resolved_path(group[0])
        if _inside(out, source) or _inside(source, out):
            raise RetestUsage(f"--out must be neither inside nor around project p{project_index}")
    try:
        out.mkdir(parents=True, exist_ok=True)
        os.chmod(out, 0o700)
    except OSError:
        raise RetestUsage("output directory cannot be created or accessed") from None
    run_lock_path = out / ".retest.lock"
    run_lock = filelock.FileLock(str(run_lock_path), timeout=0, thread_local=False)
    try:
        run_lock.acquire()
        os.chmod(run_lock_path, 0o600)
    except filelock.Timeout:
        raise RetestUsage("output directory is already in use by another retest process") from None
    except OSError:
        raise RetestUsage("output directory cannot be locked") from None

    cleanups: list[Any] = []
    scratch_root = out / ".scratch"
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    try:
        # Like Ctrl-C: the open call is booked and the copies are removed on the way out.
        if task is not None:
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.add_signal_handler(signal.SIGTERM, task.cancel)
        try:
            _clear_scratch(scratch_root)
            scratch_root.mkdir(mode=0o700)
        except OSError:
            raise RetestUsage("the scratch folder in the output directory cannot be prepared") from None
        if args.demo:
            demo_home = scratch_root / "home"
            demo_home.mkdir()
            os.environ["ORANGE_HOME"] = str(demo_home)
            os.environ["ORANGE_SECRETS_BACKEND"] = "memory"
        ledger_path = out / "ledger.jsonl"
        if _pending_path(ledger_path).exists():
            with filelock.FileLock(str(_ledger_lock_path(ledger_path)), thread_local=False):
                _reconcile_ledger_pending(ledger_path)
        prepared, cleanups, _env = await _prepare(args, out, scratch_root, redactor, cleanups)
        estimate = estimate_items(prepared, args.depth, args.max_output_tokens)
        manifest = _run_manifest(
            prepared,
            depth=args.depth,
            max_output_tokens=args.max_output_tokens,
            max_cost=args.max_cost,
            demo=args.demo,
        )
        plan_only = not args.yes and not args.demo
        _resume_manifest(out, manifest, write=not plan_only)
        for item in prepared:
            await _verify_saved_answers(item, out, args.depth)
        for item in prepared if not plan_only else ():
            payload = {
                "item": item.key,
                "lang": item.lang,
                "works_source": item.works_source,
                "card": item.inputs.card,
                "works": list(item.inputs.works),
                "scores": item.inputs.scores,
                "novelty": item.inputs.novelty,
                "limits": item.inputs.limits,
            }
            _write_json(out / "inputs" / f"{item.slug}.json", payload, redactor)
        spent = _ledger_spent(out / "ledger.jsonl")
        print(f"points: {len(prepared)}")
        print("models: " + ", ".join(manifest["models"]))
        print(
            f"estimate (output lengths are guesses: reviewer {REVIEWER_OUTPUT_GUESS}, check {CHECK_OUTPUT_GUESS} tokens): "
            f"{estimate['low_cny']:.4f} to {estimate['high_cny']:.4f} CNY; "
            f"worst case of one call: {estimate['worst_call_cny']:.4f} CNY"
        )
        print(
            f"cap: {args.max_cost if args.max_cost is not None else 'none (demo)'}; "
            f"already spent in this folder: {spent:.4f} CNY"
        )
        print("The cap is the only guarantee.")
        if skipped := sorted({name for item in prepared for name in item.skills_left_out}):
            print(f"skills Orange offers to reviewers, left out here: {', '.join(skipped)}")
        for item in prepared:
            if item.cache_misses:
                print(
                    f"{item.key}: {item.cache_misses} searches are not in the recorded search cache; "
                    f"works taken from: {item.works_source}",
                    file=sys.stderr,
                )
        if plan_only:
            return 0
        rows = _load_results(out)
        by_key = {row.get("item"): row for row in rows}
        try:
            for item in prepared:
                if _row_complete(by_key.get(item.key)):
                    await _verify_saved_answers(item, out, args.depth)
                    continue
                try:
                    row = await _run_item(item, out, args.depth)
                except (CapReached, RetestUsage):
                    raise
                except Exception as exc:
                    row = _failed_row(item, getattr(exc, "code", type(exc).__name__))
                row["cost_cny"] = round(_item_ledger_spent(out / "ledger.jsonl", item.key), 8)
                by_key[item.key] = row
                rows = [by_key[key] for key in manifest["points"] if key in by_key]
                _write_json(out / "results.json", rows, redactor)
        except CapReached:
            _print_table(rows)
            print("cap reached before a call; resume this directory with a higher --max-cost", file=sys.stderr)
            return 3
        _print_table(rows)
        return 4 if any(not _row_complete(row) for row in rows) else 0
    finally:
        try:
            await _close(cleanups)
        finally:
            shutil.rmtree(scratch_root, ignore_errors=True)
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.remove_signal_handler(signal.SIGTERM)
            # The lock file stays: without it two later runs could lock two different files.
            run_lock.release()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="private output and resume directory")
    parser.add_argument("--max-cost", type=float, default=None, metavar="CNY")
    parser.add_argument("--project", action="append", nargs="+", default=[], metavar=("DIR", "POINT"))
    parser.add_argument("--set", choices=["review-rule"], default=None)
    parser.add_argument("--items", nargs="+", default=None, help="selected ids of --set")
    parser.add_argument("--depth", choices=["standard", "deep"], default="standard")
    parser.add_argument("--routing", type=Path, default=None, help="TOML file with a [models] table")
    parser.add_argument("--max-output-tokens", type=int, default=8000)
    parser.add_argument("--yes", action="store_true", help="make the metered calls after printing the plan")
    parser.add_argument("--demo", action="store_true", help="scripted offline runtime; no configuration or --yes needed")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    from orange_core.paths import orange_home

    args = _parser().parse_args(argv)
    redactor = Redactor()
    redactor.add_path(Path.home(), "~")
    redactor.add_path(orange_home(create=False), "<orange-home>")
    redactor.add_path(args.out, "<out>")
    if args.routing:
        redactor.add_path(args.routing, "<routing>")
    for project_index, group in enumerate(args.project or [], start=1):
        redactor.add_path(group[0], f"p{project_index}")

    prev_orange_home = os.environ.get("ORANGE_HOME")
    prev_secrets_backend = os.environ.get("ORANGE_SECRETS_BACKEND")
    try:
        if not args.project and not args.set:
            print("choose --project DIR POINT... or --set review-rule", file=sys.stderr)
            return 2
        if args.items and not args.set:
            print("--items requires --set", file=sys.stderr)
            return 2
        if not args.demo and args.max_cost is None:
            print("--max-cost is required without --demo", file=sys.stderr)
            return 2
        if args.max_cost is not None and (not math.isfinite(args.max_cost) or args.max_cost <= 0):
            print("--max-cost must be a positive finite amount", file=sys.stderr)
            return 2
        if args.max_output_tokens < 1:
            print("--max-output-tokens must be positive", file=sys.stderr)
            return 2
        if args.demo and args.routing:
            print("--demo uses its own routing; drop --routing", file=sys.stderr)
            return 2
        return asyncio.run(_amain(args, redactor))
    except RetestUsage as exc:
        print(f"configuration error: {redactor.error_text(str(exc))}", file=sys.stderr)
        return 2
    except asyncio.CancelledError:
        print("terminated; resume the same output directory", file=sys.stderr)
        return 143
    except Exception as exc:
        print(f"retest failed: {getattr(exc, 'code', type(exc).__name__)}", file=sys.stderr)
        return 4
    finally:
        if args.demo:
            if prev_orange_home is None:
                os.environ.pop("ORANGE_HOME", None)
            else:
                os.environ["ORANGE_HOME"] = prev_orange_home
            if prev_secrets_backend is None:
                os.environ.pop("ORANGE_SECRETS_BACKEND", None)
            else:
                os.environ["ORANGE_SECRETS_BACKEND"] = prev_secrets_backend


if __name__ == "__main__":
    raise SystemExit(main())
