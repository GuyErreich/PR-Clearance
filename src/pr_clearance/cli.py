# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Command-line interface for pr-clearance."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from .config import load_config
from .diff import collect_diff
from .errors import PRClearanceError
from .render import render_json, render_markdown
from .score import score_diff
from .split import plan_split

__all__ = ["build_parser", "main"]


def build_parser() -> argparse.ArgumentParser:
    """Construct the top-level argument parser for `pr-clearance`."""
    parser = argparse.ArgumentParser(
        prog="pr-clearance",
        description="Measure PR review cost and propose deterministic stack splits.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    score_cmd = subparsers.add_parser(
        "score",
        help="Score a git diff against a base ref.",
    )
    score_cmd.add_argument(
        "--base",
        required=True,
        help="Base git ref or commit SHA to diff against.",
    )
    score_cmd.add_argument(
        "--head",
        default="HEAD",
        help="Head git ref or commit SHA (default: HEAD).",
    )
    score_cmd.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    score_cmd.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to YAML configuration (default: .github/pr-clearance.yml).",
    )
    score_cmd.add_argument(
        "--budget",
        type=float,
        default=None,
        help="Override review cost budget.",
    )
    score_cmd.add_argument(
        "--label-prefix",
        default=None,
        help="Override clearance label prefix.",
    )
    score_cmd.add_argument(
        "--repo-root",
        type=Path,
        default=Path(),
        help="Repository root directory (default: current directory).",
    )
    score_cmd.add_argument(
        "--fail-on-split",
        action="store_true",
        help="Exit with status 1 when score exceeds budget.",
    )

    return parser


def _run_score(args: argparse.Namespace) -> int:
    repo_root: Path = args.repo_root.resolve()
    config = load_config(
        config_path=args.config,
        repo_root=repo_root,
        budget_override=args.budget,
        label_prefix_override=args.label_prefix,
    )
    diffs = collect_diff(base=args.base, head=args.head, repo_root=repo_root)
    summary = score_diff(
        diffs=diffs,
        config=config,
        base_ref=args.base,
        head_ref=args.head,
    )
    split_plan = None if summary.within_budget else plan_split(summary=summary, repo_root=repo_root)

    if args.format == "json":
        sys.stdout.write(render_json(summary=summary, split_plan=split_plan) + "\n")
    else:
        sys.stdout.write(render_markdown(summary=summary, split_plan=split_plan))

    if args.fail_on_split and not summary.within_budget:
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for `pr-clearance`.

    Args:
        argv: Optional argument sequence; defaults to `sys.argv[1:]`.

    Returns:
        Process exit code (`0` on success, `1` on failure or `--fail-on-split`).
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "score":
            return _run_score(args)
    except PRClearanceError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
    return 1
