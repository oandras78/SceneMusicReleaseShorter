"""Command line interface. Without --apply nothing is changed (preview only)."""
from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path
from typing import List, Optional

from . import __version__
from .core import MODES, Config, Plan, Result, run


def _years(text: str):
    parts = [p for p in text.replace("..", "-").replace(":", "-").split("-") if p]
    try:
        years = [int(p) for p in parts]
    except ValueError:
        raise argparse.ArgumentTypeError("use YEAR or START-STOP, for example 2012-2000")
    if not 1 <= len(years) <= 2 or any(not 1900 <= y <= 2100 for y in years):
        raise argparse.ArgumentTypeError("years must be between 1900 and 2100, for example 2012-2000")
    return max(years), min(years)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scenesorter",
        description="Sort scene music releases. Preview by default; add --apply to really do it.",
    )
    parser.add_argument("source", type=Path, help="folder that contains the releases (searched recursively)")
    parser.add_argument("-m", "--mode", action="append", choices=sorted(MODES), required=True,
                        help="sort mode, repeat it to combine modes (only with --symlink)")
    parser.add_argument("-s", "--symlink", action="store_true",
                        help="create symbolic links instead of moving the releases")
    parser.add_argument("-d", "--dest", type=Path,
                        help="where the MP3-* folders are created (default: inside SOURCE)")
    parser.add_argument("-y", "--years", type=_years, metavar="START-STOP",
                        help="year mode: only these years, both included (default: all)")
    parser.add_argument("--genre-fallback", metavar="NAME",
                        help="genre mode: folder for releases without genre in tag and nfo (default: skip them)")
    parser.add_argument("--apply", action="store_true", help="really move / link (default is a preview)")
    parser.add_argument("-v", "--verbose", action="store_true", help="show every release in the preview")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _print_plan(plan: Plan, verbose: bool) -> None:
    print(f"[{plan.mode}] {len(plan.items)} release(s) to sort, {plan.unmatched} without matching info")
    shown = plan.items if verbose else plan.items[:10]
    for item in shown:
        print(f"  {item.release}\n    -> {item.target.parent}")
    if not verbose and len(plan.items) > 10:
        print(f"  ... and {len(plan.items) - 10} more (use -v to list all)")
    for warning in plan.warnings[: (None if verbose else 10)]:
        print(f"  ! {warning}")


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    config = Config(source=args.source, modes=args.mode, symlink=args.symlink, dest=args.dest,
                    genre_fallback=args.genre_fallback)
    if args.years:
        config.year_start, config.year_stop = args.years
    cancel = threading.Event()

    def progress(done: int, total: int, message: str) -> None:
        if total and sys.stderr.isatty():
            print(f"\r{done}/{total} {message[:60]:<60}", end="", file=sys.stderr, flush=True)

    try:
        plans, result = run(config, cancel, progress, dry_run=not args.apply)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
    if sys.stderr.isatty():
        print(file=sys.stderr)
    if not args.apply and result.stopped:
        for error in result.errors:
            print(f"! {error}", file=sys.stderr)
        print("The preview is incomplete.", file=sys.stderr)
        return 130 if any("Ctrl+C" in e for e in result.errors) else 1
    if not args.apply:
        for plan in plans:
            _print_plan(plan, args.verbose)
        print("\nPreview only. Run again with --apply to " + ("create the links." if args.symlink else "move the releases."))
        return 0
    for plan in plans:
        for warning in plan.warnings:
            print(f"! {warning}")
    for error in result.errors:
        print(f"! {error}")
    print(f"Done: {result.done}, skipped (target exists): {result.skipped_exists}, failed: {result.failed}")
    return 1 if (result.failed or result.stopped) else 0


if __name__ == "__main__":
    raise SystemExit(main())
