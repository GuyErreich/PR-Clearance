# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Command-line interface for pr-clearance."""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .config import load_config
from .diff import collect_diff
from .errors import GitHubSyncError, PRClearanceError
from .github import run_ci
from .render import render_json, render_markdown
from .score import score_diff
from .split import plan_split

__all__ = ["build_parser", "main"]


def _parse_bool(value: str | None, *, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_float(value: str | None) -> float | None:
    if value is None or not value.strip():
        return None
    return float(value.strip())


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

    ci_cmd = subparsers.add_parser(
        "ci",
        help="Run PR Clearance inside GitHub Actions for the current pull_request event.",
    )
    ci_cmd.add_argument(
        "--event-path",
        type=Path,
        default=None,
        help="Path to GitHub event JSON (defaults to GITHUB_EVENT_PATH).",
    )
    ci_cmd.add_argument(
        "--token",
        default=None,
        help="GitHub token (defaults to INPUT_GITHUB_TOKEN or GITHUB_TOKEN).",
    )
    ci_cmd.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to YAML config (defaults to INPUT_CONFIG_PATH or .github/pr-clearance.yml).",
    )
    ci_cmd.add_argument(
        "--budget",
        type=float,
        default=None,
        help="Override review cost budget (defaults to INPUT_BUDGET).",
    )
    ci_cmd.add_argument(
        "--label-prefix",
        default=None,
        help="Override clearance label prefix (defaults to INPUT_LABEL_PREFIX).",
    )
    ci_cmd.add_argument(
        "--fail-on-split",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Exit with status 1 when score exceeds budget (defaults to INPUT_FAIL_ON_SPLIT).",
    )
    ci_cmd.add_argument(
        "--comment",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Create/update the PR summary comment (defaults to INPUT_COMMENT or true).",
    )
    ci_cmd.add_argument(
        "--repo-root",
        type=Path,
        default=Path(),
        help="Repository root directory (default: current directory).",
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


def _run_ci_command(args: argparse.Namespace) -> int:
    event_path = args.event_path
    if event_path is None:
        raw_event = os.environ.get("GITHUB_EVENT_PATH", "").strip()
        if not raw_event:
            raise GitHubSyncError("GITHUB_EVENT_PATH is not set")
        event_path = Path(raw_event)

    token = args.token or os.environ.get("INPUT_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")

    config_path = args.config
    if config_path is None:
        raw_cfg = os.environ.get("INPUT_CONFIG_PATH", "").strip()
        if raw_cfg:
            candidate = args.repo_root.resolve() / raw_cfg
            if candidate.exists() or raw_cfg != ".github/pr-clearance.yml":
                config_path = Path(raw_cfg)

    budget = (
        args.budget if args.budget is not None else _parse_float(os.environ.get("INPUT_BUDGET"))
    )
    label_prefix = args.label_prefix
    if label_prefix is None:
        raw_prefix = os.environ.get("INPUT_LABEL_PREFIX", "").strip()
        label_prefix = raw_prefix or None

    fail_on_split = (
        args.fail_on_split
        if args.fail_on_split is not None
        else _parse_bool(os.environ.get("INPUT_FAIL_ON_SPLIT"), default=False)
    )
    comment = (
        args.comment
        if args.comment is not None
        else _parse_bool(os.environ.get("INPUT_COMMENT"), default=True)
    )
    api_url = (
        os.environ.get("GITHUB_API_URL", "https://api.github.com").strip()
        or "https://api.github.com"
    )

    summary, split_plan = run_ci(
        event_path=event_path,
        token=token,
        repo_root=args.repo_root,
        config_path=config_path,
        budget_override=budget,
        label_prefix_override=label_prefix,
        fail_on_split=fail_on_split,
        comment=comment,
        api_url=api_url,
    )
    sys.stdout.write(render_markdown(summary=summary, split_plan=split_plan))
    if fail_on_split and not summary.within_budget:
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
        if args.command == "ci":
            return _run_ci_command(args)
    except PRClearanceError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
    return 1
