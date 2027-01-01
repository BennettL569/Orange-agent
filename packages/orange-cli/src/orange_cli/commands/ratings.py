"""``orange point rate``: the blind rating of the new research points, or one research point by its id.

Registered on ``orange point`` in :mod:`orange_cli.main`. What a blind card may show is decided by the server
(``orange_core.explore.judgement.BlindCard``); here nothing else is printed before the answer, the id included."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

import typer

from orange_cli import render
from orange_cli.commands.common import ask_yes_no, is_interactive, normalize_id
from orange_cli.sdk import OrangeApiError, OrangeClient
from orange_cli.state import AppState, CliError, cli_command, get_state, localized_error, msg

__all__ = ["point_rate", "show_held_back", "target_names"]


class Answer(StrEnum):
    worth = "worth"
    not_worth = "not-worth"
    unsure = "unsure"


_ANSWERS = {"1": "worth", "2": "not_worth", "3": "unsure"}


def target_names(state: AppState) -> dict[str, str]:
    """The names of the venues by their ids; empty when they cannot be had."""
    from orange_cli.commands.venues import _catalog, _profiles

    try:
        return {p["id"]: str(p["name"]) for p in _profiles(_catalog(state)) if p.get("name")}
    except (CliError, OrangeApiError):
        return {}


def show_held_back(state: AppState, client: OrangeClient, pid: str, *, before: bool, now: bool) -> None:
    """After the user wrote something about ``pid``: it is not passed on, or it is although they had held back what
    they wrote earlier (``note_withheld`` of the point before and now)."""
    if now:
        state.text(msg("cli.point.not_passed_on", id=pid), style="yellow")
    elif before and state.ws_call(client.judgement).get("enabled"):
        state.text(msg("cli.point.new_words_passed_on", id=pid), style="yellow")


def _one_line(text: str | None) -> str | None:
    return " ".join((text or "").split()) or None


def _limits() -> dict[str, int]:
    from orange_core.points.ratings import MAX_KNOWN_WORK_CHARS, MAX_REASON_CHARS  # slow to import

    return {"reason": MAX_REASON_CHARS, "known_work": MAX_KNOWN_WORK_CHARS}


_QUESTIONS = {"reason": "why", "known_work": "known_work"}


def _ask_answer(prompt_key: str, *more: str) -> str:
    while True:
        typed = typer.prompt(msg(prompt_key)).strip().lower()
        if typed in _ANSWERS or typed in more:
            return _ANSWERS.get(typed, typed)


def _ask_text(state: AppState, field: str, current: str | None = None) -> str | None:
    """One optional sentence; Enter keeps ``current``, and "-" is none."""
    key = f"cli.point.rate.{_QUESTIONS[field]}"
    question = msg(f"{key}_keep", text=render._printable(current)) if current else msg(key)
    limit = _limits()[field]
    while True:
        typed = _one_line(typer.prompt(question, default="", show_default=False))
        if typed is None or typed == "-":
            return None if typed else current
        if len(typed) <= limit:
            return typed
        state.text(msg("cli.point.rate.too_long", limit=limit, count=len(typed)), style="yellow")


def _show_result(state: AppState, client: OrangeClient, result: dict[str, Any], *, held: bool = False) -> None:
    """Orange's view, what follows from the answer, and the offer to archive a point that is not worth it. ``held``:
    the user's words about the point were held back before."""
    point, rating = result["point"], result["rating"]
    state.text(msg("cli.point.rate.saved"), style="green")
    state.print(render.rating_result(result, target_names(state)))
    if rating["reason"] or rating["known_work"]:
        show_held_back(state, client, point["id"], before=held, now=point["note_withheld"])
    if point["status"] == "candidate" and rating["answer"] == "worth":
        state.text(msg("points.rating.not_retired"), style="dim")
        state.text(msg("cli.point.rate.pin_hint", id=point["id"]), style="dim")
    if rating["answer"] != "not_worth":
        return
    if point["status"] == "candidate":
        state.text(msg("points.rating.not_verified_alone"), style="dim")
    if point["status"] == "archived" or not is_interactive():
        return
    question = "cli.point.rate.archive" if rating["reason"] else "cli.point.rate.archive_no_reason"
    if ask_yes_no(msg(question), default=False):
        state.ws_call(
            client.point_action, point["id"], "archive", int(point["revision"]), reason=rating["reason"],
            negative_memory=True,
        )
        state.text(msg("cli.point.archive_blocked_done", id=point["id"]), style="green")


def _rate_blind(state: AppState, client: OrangeClient) -> None:
    card = state.ws_call(client.next_rating)
    job = card["job_id"]
    if card["pid"] is None:
        state.text(msg("points.rating.nothing"))
        return
    seen = ask_yes_no(msg("cli.point.rate.seen_before", job=job))
    if seen:
        state.text(msg("cli.point.rate.seen_note"), style="dim")
    state.text(msg("cli.point.rate.skip_hint"), style="dim")
    typed: dict[str, str | None] = {}
    while card["pid"] is not None and card["job_id"] == job:
        pid = card["pid"]
        state.text("\n" + msg("cli.point.rate.progress", n=card["done"] + 1, size=card["size"]), style="dim")
        state.print(render.blind_card(card["card"]))
        state.text("")
        answer = _ask_answer("cli.point.rate.prompt", "s", "e", "q")
        if answer == "q":
            state.text(msg("cli.point.rate.stopped"), style="dim")
            return
        if answer == "s":
            card, typed = state.ws_call(client.skip_rating, pid), {}
            continue
        if answer == "e":
            card = state.ws_call(client.skip_rating, rest_of=job)
            break
        typed = {field: _ask_text(state, field, typed.get(field)) for field in _QUESTIONS}
        try:
            result = state.ws_call(
                client.rate_point, pid, answer, digest=card["digest"], ticket=card["ticket"], seen_before=seen, **typed
            )
        except OrangeApiError as exc:
            if exc.code not in ("point.rating_changed", "point.not_found"):
                raise
            changed = exc.code == "point.rating_changed"
            text = msg("cli.point.rate.changed") if changed else localized_error(exc.code, exc.message, exc.details)
            state.text(text, style="yellow")
        else:
            typed = {}
            _show_result(state, client, result)
        card = state.ws_call(client.next_rating)
        if card["pid"] != pid:
            typed = {}
    if card["job_id"] == job:
        state.text("\n" + msg("points.rating.set_done", job=job))


def _rate_one(
    state: AppState, client: OrangeClient, pid: str, answer: str | None, texts: dict[str, str | None]
) -> None:
    ask = is_interactive() and not state.json_output
    if answer is None and not ask:
        raise CliError("cli.point.rate_needs_answer", "the answer is missing", exit_code=2)
    texts = {field: None if text is None else _one_line(text) or "" for field, text in texts.items()}
    for field, limit in _limits().items():
        if len(texts[field] or "") > limit:
            details = {"count": len(texts[field] or ""), "limit": limit}
            raise CliError("cli.point.rate_too_long", f"{field} is too long", details=details, exit_code=2)
    point = state.ws_call(client.get_point, pid)
    pid = str(point.get("id") or pid)
    ratings = point.get("ratings") or []
    current = next(reversed(ratings), {})
    if ask:
        state.text(f"{pid}  {point.get('title') or ''}", style="bold")
        state.text(msg("cli.point.rate.not_blind"), style="dim")
        if any(rating.get("not_blind") is None for rating in ratings):
            state.text(msg("points.rating.first_blind_stays"), style="dim")
        answer = answer or _ask_answer("cli.point.rate.prompt_one")
    kept = current if current.get("answer") == answer else {}  # the words belong to their answer
    for field in [field for field, text in texts.items() if text is None]:
        texts[field] = _ask_text(state, field, kept.get(field)) if ask else kept.get(field)
    try:
        result = state.ws_call(
            client.rate_point, pid, answer, digest=str(point["card_digest"]), seen_before=True,
            **{field: text or None for field, text in texts.items()},
        )
    except OrangeApiError as exc:
        if exc.code != "point.rating_changed":
            raise
        raise CliError("cli.point.rate_changed", "the point was changed", details={"id": pid}) from exc
    held = bool(point.get("note_withheld"))
    state.result(result, lambda: _show_result(state, client, result, held=held))


@cli_command
def point_rate(
    ctx: typer.Context,
    pid: Annotated[str | None, typer.Argument()] = None,
    answer: Annotated[Answer | None, typer.Option("--answer")] = None,
    why: Annotated[str | None, typer.Option("--why")] = None,
    known_work: Annotated[str | None, typer.Option("--known-work")] = None,
) -> None:
    """Without ``pid``: the blind rating of the latest exploration's new points, in a terminal. With it: rate this
    point or change the answer (never blind); in a terminal the parts that are not given are asked for, elsewhere
    they stay as they are when the answer is the same (``""`` removes one)."""
    state = get_state(ctx)
    texts = {"reason": why, "known_work": known_work}
    if pid is not None:
        given = answer.value.replace("-", "_") if answer else None
        _rate_one(state, state.client(), normalize_id(pid, "P"), given, texts)
    elif answer or why is not None or known_work is not None or state.json_output or not is_interactive():
        raise CliError("cli.point.rate_needs_answer", "name a research point and the answer", exit_code=2)
    else:
        _rate_blind(state, state.client())
