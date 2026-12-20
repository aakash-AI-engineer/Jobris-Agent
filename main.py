"""CLI entry point for the Wellfound (Agent Ambo-style) auto-apply agent."""

from __future__ import annotations

import argparse
import logging
import os
import sys

from adapters.linkedin import LinkedInAdapter
from config import BASE_DIR, DAILY_APPLICATION_CAP, LLMConfig
from dashboard import run_dashboard
from db import DatabaseManager
from pitch_generator import PitchGenerator
from wellfound_agent import DryRunDraft, WellfoundAgent


def _ensure_stdio() -> None:
    """Redirect None stdio streams when launched silently via pythonw.exe on Windows."""
    if sys.stdout is None or sys.stderr is None:
        log_file = BASE_DIR / "jobris_service.log"
        handle = open(log_file, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = handle
        if sys.stderr is None:
            sys.stderr = handle


def configure_logging(verbose: bool = False) -> None:
    _ensure_stdio()
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%H:%M:%S",
    )


def print_dry_run_report(draft: DryRunDraft) -> None:
    """Print full scraped modal metadata, detected textareas, and drafted messages."""
    ctx = draft.role_context
    sep = "=" * 78
    print(f"\n{sep}")
    print(f"ROLE           : {ctx.role_title}")
    print(f"COMPANY        : {ctx.company_name}")
    print(f"URL            : {ctx.job_url}")
    print(f"SKILLS         : {', '.join(ctx.skills) if ctx.skills else 'None listed'}")
    print(f"HIRING CONTACT : {ctx.hiring_contact_name or 'None detected'}")
    print(f"LLM MODEL      : {draft.model_used}")
    print(f"SUBMIT READY   : {'YES' if draft.submit_ready else f'NO ({draft.blocking_reason})'}")
    print("-" * 78)
    print(f"DETECTED TEXTAREAS ({len(ctx.textareas)}):")
    if not ctx.textareas:
        print("  (none)")
    else:
        for field in ctx.textareas:
            req_tag = "required" if field.required else "optional"
            max_tag = f"maxlength={field.maxlength}" if field.maxlength else "maxlength=none"
            print(
                f"  [{field.index}] kind={field.field_kind} | {req_tag} | {max_tag} | "
                f"prompt={field.prompt_summary()!r}"
            )

    print("-" * 78)
    print("FULL DRAFTED COVER NOTE:")
    if draft.cover_note:
        print(f"  ({len(draft.cover_note)} chars)\n{draft.cover_note}")
    else:
        print("  (no cover note textarea detected)")

    if draft.screening_answers:
        print("-" * 78)
        print("SCREENING ANSWERS:")
        for question, answer in draft.screening_answers.items():
            print(f"  Q: {question}")
            print(f"  A ({len(answer)} chars): {answer}\n")
    print(f"{sep}\n", flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wellfound-agent",
        description="Local CPU-friendly Wellfound auto-apply agent (Playwright + SQLite + Web UI).",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--ui",
        action="store_true",
        help="Launch the local Agent Ambo web dashboard (http://127.0.0.1:8765).",
    )
    mode.add_argument(
        "--login",
        action="store_true",
        help="Open persistent Chromium browser for manual Wellfound login / CAPTCHA.",
    )
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Scrape roles, print full drafted cover notes + screening answers, and save without submitting.",
    )
    mode.add_argument(
        "--run",
        action="store_true",
        help="Execute live Easy Apply submissions up to the daily cap.",
    )
    mode.add_argument(
        "--stats",
        action="store_true",
        help="Print SQLite application statistics and exit.",
    )
    mode.add_argument(
        "--test-llm",
        action="store_true",
        help="Test LLM provider connectivity and latency, then exit.",
    )

    parser.add_argument(
        "--portal",
        choices=["wellfound", "linkedin"],
        default="wellfound",
        help="Target job portal (default: wellfound; linkedin runs in Assist / Prefill mode).",
    )
    parser.add_argument(
        "--query",
        type=str,
        default="",
        help="Optional search query override (used by --portal linkedin).",
    )
    parser.add_argument(
        "--location",
        type=str,
        default="",
        help="Optional search location override (used by --portal linkedin).",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=os.getenv("HOST", "127.0.0.1"),
        help="Bind host for --ui dashboard server (default: 127.0.0.1, or 0.0.0.0 in cloud).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("PORT", "8765")),
        help="Port for --ui dashboard server (default: 8765 or $PORT).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="When using --ui, start server without auto-opening a system browser.",
    )
    parser.add_argument(
        "--cap",
        type=int,
        default=DAILY_APPLICATION_CAP,
        help=f"Daily application cap (default: {DAILY_APPLICATION_CAP}).",
    )
    parser.add_argument(
        "--provider",
        choices=["gemini", "openrouter", "ollama"],
        default=None,
        help="Override LLM provider (default: auto-detect from .env/env).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Override LLM model name (e.g. gemini-3.5-flash-lite, gemini-3.8-flash, gemini-4-hydrogen, anthropic/claude-3.5-haiku).",
    )
    parser.add_argument(
        "--url",
        action="append",
        dest="urls",
        default=None,
        help="Optional custom Wellfound search URL (can be passed multiple times).",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=3,
        help="Maximum search result pages to paginate per URL (default: 3).",
    )
    parser.add_argument(
        "--all-roles",
        action="store_true",
        help="Disable AI/ML keyword filtering and process every role on the search page.",
    )
    parser.add_argument(
        "--allow-fallback",
        action="store_true",
        help="Allow static grounded fallback template if the LLM endpoint is unavailable (disabled by default).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging(verbose=args.verbose)

    if args.ui:
        run_dashboard(host=args.host, port=args.port, open_browser=not args.no_browser)
        return 0

    db = DatabaseManager()

    if args.stats:
        stats = db.get_stats()
        print(
            "\nWellfound Agent Stats:\n"
            f"  Applied (total)   : {stats['applied_total']}\n"
            f"  Applied (today)   : {stats['applied_today']}\n"
            f"  Companies applied : {stats['companies_applied']}\n"
            f"  Dry-run drafts    : {stats['dry_run_total']}\n"
            f"  Manual review     : {stats['manual_review_total']}\n"
        )
        return 0

    llm_kwargs: dict[str, str] = {}
    if args.provider:
        llm_kwargs["provider"] = args.provider
    if args.model:
        llm_kwargs["model"] = args.model

    llm_config = LLMConfig(**llm_kwargs)
    pitch_generator = PitchGenerator(
        llm_config=llm_config,
        allow_fallback=args.allow_fallback,
    )

    if args.test_llm:
        ok, msg, _ = pitch_generator.health_check()
        print(msg)
        return 0 if ok else 1

    if args.portal == "linkedin":
        linkedin = LinkedInAdapter(
            db=db,
            pitch_generator=pitch_generator,
            assist_mode=True,
            session_cap=args.cap,
        )
        if args.login:
            linkedin.login_mode(interactive_stdin=True)
        elif args.dry_run:
            linkedin.run(dry_run=True, query=args.query, location=args.location)
        elif args.run:
            linkedin.run(dry_run=False, query=args.query, location=args.location)
        return 0

    agent = WellfoundAgent(
        db=db,
        pitch_generator=pitch_generator,
        daily_cap=args.cap,
        search_urls=args.urls,
        max_pages_per_url=args.pages,
        filter_relevant_only=not args.all_roles,
        on_dry_run_draft=print_dry_run_report if args.dry_run else None,
    )

    if args.login:
        agent.login_mode(interactive_stdin=True)
    elif args.dry_run:
        agent.run(dry_run=True)
    elif args.run:
        agent.run(dry_run=False)

    return 0


if __name__ == "__main__":
    sys.exit(main())
