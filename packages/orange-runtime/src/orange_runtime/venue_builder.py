"""``orange-venue-builder`` — the authoring tool for specific venue profiles (plan §5.21).

    orange-venue-builder draft --id venue/jcp --issn 0021-9991 --type journal --discipline science \\
        --guide https://example.org/guide-for-authors --ai-policy https://example.org/ai-policy --like tier/sci-q1-comp-physics-chem
    orange-venue-builder refresh content/kb-venues/venues/jcp.yaml --auto-only --out venue-drafts
    orange-venue-builder refresh --all --auto-only --out venue-drafts      # the scheduled workflow

The logic lives in :mod:`orange_core.venues.builder` (framework-free); this module adds the command line, the
real LLM runtime (the ``venue_assessor`` routing of ``~/.orange/config.toml``, or ``--model``) and a literature
service without a workspace (OpenAlex through the shared HTTP cache, rate limits and ``mailto``). ``--no-llm``
uses OpenAlex only. Drafts go to ``--out`` (default ``./venue-drafts``) as ``<slug>.yaml`` plus
``<slug>.review.md``; the built-in profile folder is refused, git is never run.

Exit codes: 0 done, 1 a profile could not be built (e.g. OpenAlex unreachable, invalid input file), 2 usage
error, refused output folder or an ambiguous venue name (the candidates are printed).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import httpx
from orange_core.errors import OrangeError
from orange_core.i18n import normalize_locale, t
from orange_core.runtime_api import AgentRuntime, ModelRef, Usage
from orange_core.venues.builder import (
    AmbiguousVenue,
    BuildResult,
    DraftRequest,
    OutputRefused,
    draft_profile,
    load_profile_file,
    refresh_profile,
    write_draft,
)
from orange_core.venues.schema import VenueProfile, VenueType

__all__ = ["build_parser", "main", "run"]

Printer = Callable[[str], None]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="orange-venue-builder",
        description="Draft or refresh venue profiles for human review (plan 5.21).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--out", default="venue-drafts", help="output folder (default: ./venue-drafts)")
        p.add_argument(
            "--model", help="PROVIDER:MODEL for the extraction (default: the venue_assessor routing)"
        )
        p.add_argument("--no-llm", action="store_true", help="OpenAlex data only, no page extraction")
        p.add_argument("--locale", help="language of the messages and the review checklist (en, zh-CN)")
        p.add_argument("--date", help="retrieval date YYYY-MM-DD (default: today)")
        p.add_argument("--allow-host", action="append", default=[], help="extra host a page may redirect to")

    draft = sub.add_parser("draft", help="draft a new venue profile")
    draft.add_argument("--id", required=True, help="profile id, venue/<slug>")
    draft.add_argument("--name", help="venue name (searched on OpenAlex when no --issn / --openalex-id)")
    draft.add_argument("--issn", help="ISSN or e-ISSN")
    draft.add_argument("--openalex-id", help="OpenAlex source id (S…)")
    draft.add_argument("--type", choices=[v.value for v in VenueType], default="journal", help="venue type")
    draft.add_argument(
        "--discipline",
        choices=["cs", "engineering", "science", "general"],
        default="general",
        help="broad field",
    )
    draft.add_argument("--guide", help="URL of the author guide / call for papers")
    draft.add_argument("--ai-policy", help="URL of the generative-AI policy")
    draft.add_argument("--scope", help="URL of the aims & scope page (default: the guide)")
    draft.add_argument("--like", help="tier profile whose Orange-authored estimates are copied (tier/…)")
    common(draft)

    refresh = sub.add_parser("refresh", help="refresh existing profiles (diff + version bump)")
    refresh.add_argument("paths", nargs="*", help="profile YAML files")
    refresh.add_argument("--all", action="store_true", help="every specific venue profile of --root")
    refresh.add_argument("--root", help="profile folder for --all (default: the built-in venue profiles)")
    refresh.add_argument(
        "--auto-only", action="store_true", help="only the auto-generated fields (topics, exemplars)"
    )
    refresh.add_argument(
        "--pages", action="store_true", help="also read the profile's pages again (LLM extraction)"
    )
    common(refresh)
    return parser


def _today(args: argparse.Namespace, today: date | None) -> date:
    if today is not None:
        return today
    if getattr(args, "date", None):
        return date.fromisoformat(args.date)
    return date.today()


def _real_runtime(app: Any, secrets: Any) -> AgentRuntime:
    from orange_core.models import ProviderResolverImpl

    from orange_runtime.runtime import PydanticAIRuntime

    return PydanticAIRuntime(ProviderResolverImpl(app, secrets))


def _model(args: argparse.Namespace, app: Any) -> ModelRef:
    if args.model:
        return ModelRef.parse(args.model)
    from orange_core.models.routing import resolve_role

    return resolve_role("venue_assessor", app=app).require_primary()


def _usage_line(usage: Usage, locale: str) -> str:
    cost = getattr(usage, "cost_usd", None)
    tokens = int(getattr(usage, "input_tokens", 0) or 0) + int(getattr(usage, "output_tokens", 0) or 0)
    return t("venues.builder.usage", locale, tokens=tokens, cost=f"{cost:.4f}" if cost is not None else "?")


def _print_result(result: BuildResult, paths: tuple[Path, Path], locale: str, out: Printer) -> None:
    p = result.profile
    if result.diff is not None and not result.diff:
        out(t("venues.builder.unchanged", locale, id=p.id))
    elif result.diff is not None:
        out(
            t(
                "venues.builder.refreshed",
                locale,
                id=p.id,
                fields=", ".join(result.diff),
                version=p.profile_version,
            )
        )
    else:
        out(t("venues.builder.drafted", locale, id=p.id, fields=len(result.notes)))
    failed = [pg for pg in result.pages if not pg.ok]
    if failed:
        out(t("venues.builder.pages_failed", locale, count=len(failed)))
    out(t("venues.builder.written", locale, yaml=str(paths[0]), review=str(paths[1])))


def _profiles_for_all(root: Path | None) -> list[Path]:
    from orange_core.resources import content_root

    folder = root if root is not None else content_root() / "kb-venues" / "venues"
    return sorted(folder.glob("*.yaml"))


async def run(
    args: argparse.Namespace,
    *,
    runtime: AgentRuntime | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    today: date | None = None,
    app_config: Any = None,
    out: Printer = print,
    err: Printer | None = None,
) -> int:
    """Run one parsed command. Tests inject ``runtime``, an HTTP ``transport`` (OpenAlex and pages) and
    ``today``; without them the real runtime and network are used."""
    from orange_core.config import load_app_config
    from orange_core.literature.service import LiteratureService
    from orange_core.secrets import SecretStore

    eprint = err or (lambda s: print(s, file=sys.stderr))
    app = app_config if app_config is not None else load_app_config()
    locale = normalize_locale(args.locale or app.locale.ui_locale)
    day = _today(args, today)
    secrets = SecretStore()
    model: ModelRef | None = None
    if not args.no_llm:
        try:
            model = _model(args, app)
        except (OrangeError, ValueError) as exc:
            eprint(t("venues.builder.no_model", locale, error=str(exc)))
            return 2
        if runtime is None:
            runtime = _real_runtime(app, secrets)
    else:
        runtime = None
    lit_client = httpx.AsyncClient(transport=transport, timeout=30.0) if transport is not None else None
    page_client = httpx.AsyncClient(transport=transport, timeout=30.0, follow_redirects=False)
    literature = LiteratureService.create(app_config=app, secrets=secrets, client=lit_client)
    out_dir = Path(args.out)
    total = Usage()
    status = 0
    try:
        if args.command == "draft":
            like = None
            if args.like:
                from orange_core.venues.loader import VenueRegistry

                try:
                    like = VenueRegistry().get(args.like)
                except OrangeError as exc:
                    eprint(t("venues.builder.like_not_found", locale, id=args.like, error=str(exc)))
                    return 2
            request = DraftRequest(
                profile_id=args.id,
                name=args.name,
                venue_type=VenueType(args.type),
                discipline=args.discipline,
                issn=args.issn,
                openalex_id=args.openalex_id,
                guide=args.guide,
                ai_policy=args.ai_policy,
                scope=args.scope,
                like=like.id if like is not None else None,
                allow_hosts=tuple(args.allow_host or ()),
            )
            try:
                result = await draft_profile(
                    request,
                    literature=literature,
                    client=page_client,
                    today=day,
                    runtime=runtime,
                    model=model,
                    like_profile=like,
                )
            except AmbiguousVenue as exc:
                eprint(t("venues.builder.ambiguous", locale, name=exc.name, count=len(exc.candidates)))
                for c in exc.candidates[:10]:
                    eprint(
                        f"  {str(c.get('id', '')).rsplit('/', 1)[-1]}  {c.get('display_name')}  {c.get('issn_l') or ''}"
                    )
                return 2
            except ValueError as exc:
                eprint(str(exc))
                return 2
            total = total + result.usage
            paths = write_draft(result, out_dir, locale, day)
            _print_result(result, paths, locale, out)
        else:
            files = [Path(p) for p in args.paths]
            if args.all:
                files += _profiles_for_all(Path(args.root) if args.root else None)
            if not files:
                eprint(t("venues.builder.no_files", locale))
                return 2
            for path in dict.fromkeys(files):
                try:
                    profile: VenueProfile = load_profile_file(path)
                except (OSError, ValueError) as exc:
                    eprint(t("venues.builder.invalid_file", locale, path=str(path), error=str(exc)[:500]))
                    status = 1
                    continue
                if profile.kind.value != "venue":
                    continue
                try:
                    result = await refresh_profile(
                        profile,
                        literature=literature,
                        today=day,
                        auto_only=args.auto_only,
                        pages=args.pages,
                        client=page_client,
                        runtime=runtime,
                        model=model,
                        allow_hosts=args.allow_host or (),
                    )
                except OrangeError as exc:
                    eprint(
                        t("venues.builder.failed", locale, id=profile.id, error=f"{exc.code}: {exc.message}")
                    )
                    status = 1
                    continue
                total = total + result.usage
                paths = write_draft(result, out_dir, locale, day)
                _print_result(result, paths, locale, out)
    except OutputRefused as exc:
        eprint(t("venues.builder.out_refused", locale, path=str(exc.path)))
        return 2
    except OrangeError as exc:
        eprint(
            t(
                "venues.builder.failed",
                locale,
                id=getattr(args, "id", "-"),
                error=f"{exc.code}: {exc.message}",
            )
        )
        return 1
    finally:
        await page_client.aclose()
        await literature.aclose()
        if lit_client is not None:
            await lit_client.aclose()
    if runtime is not None:
        out(_usage_line(total, locale))
    return status


def main(argv: Sequence[str] | None = None) -> int:
    """Console entry point ``orange-venue-builder``."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return asyncio.run(run(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
