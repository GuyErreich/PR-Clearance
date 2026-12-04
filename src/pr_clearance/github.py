# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""GitHub REST integration for PR comments, clearance labels, and CI outputs."""

import contextlib
import json
import logging
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from pydantic import BaseModel, ConfigDict, ValidationError

from .config import load_config
from .diff import collect_diff
from .errors import GitHubSyncError
from .render import COMMENT_MARKER, render_markdown
from .score import ScoreSummary, score_diff
from .split import SplitPlan, plan_split

__all__ = [
    "GitHubClient",
    "GitHubEventPayload",
    "load_event_payload",
    "run_ci",
]

logger = logging.getLogger(__name__)

_LINK_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')

_TIER_LABEL_META: Final[dict[str, tuple[str, str]]] = {
    "easy": ("0e8a16", "PR review cost is easy (<= 400 pts)"),
    "moderate": ("fbca04", "PR review cost is moderate (<= 1000 pts)"),
    "heavy": ("d93f0b", "PR review cost is heavy (<= 1500 pts)"),
    "split": ("b60205", "PR review cost exceeds budget; split recommended"),
}


class PullRequestRepo(BaseModel):
    """Repository descriptor inside a GitHub pull_request payload."""

    model_config = ConfigDict(extra="ignore")

    full_name: str


class PullRequestRef(BaseModel):
    """Git ref descriptor inside a GitHub pull_request payload."""

    model_config = ConfigDict(extra="ignore")

    sha: str
    ref: str
    repo: PullRequestRepo | None = None


class PullRequestPayload(BaseModel):
    """Pull request object in a GitHub webhook event."""

    model_config = ConfigDict(extra="ignore")

    number: int
    base: PullRequestRef
    head: PullRequestRef


class RepositoryPayload(BaseModel):
    """Repository object in a GitHub webhook event."""

    model_config = ConfigDict(extra="ignore")

    full_name: str


class GitHubEventPayload(BaseModel):
    """Parsed subset of `GITHUB_EVENT_PATH` required for PR Clearance CI."""

    model_config = ConfigDict(extra="ignore")

    pull_request: PullRequestPayload
    repository: RepositoryPayload

    @property
    def is_fork(self) -> bool:
        """Return True when the PR head comes from a different repository."""
        head_repo = self.pull_request.head.repo
        if head_repo is None:
            return False
        return head_repo.full_name.lower() != self.repository.full_name.lower()


@dataclass(frozen=True, slots=True)
class _HttpResponse:
    status: int
    body: str
    headers: dict[str, str]


class GitHubClient:
    """Minimal stdlib REST client for GitHub PR comments and labels."""

    def __init__(
        self,
        *,
        token: str,
        repo_full_name: str,
        api_url: str = "https://api.github.com",
        timeout_seconds: float = 15.0,
    ) -> None:
        """Initialize the REST client for a single GitHub repository."""
        parsed = urlparse(api_url)
        if parsed.scheme not in ("https", "http") or not parsed.netloc:
            raise GitHubSyncError(f"Invalid GitHub API URL: {api_url!r}")
        self._token = token
        self._repo = repo_full_name
        self._api_url = api_url.rstrip("/")
        self._timeout = timeout_seconds

    def _request(
        self,
        *,
        method: str,
        url: str,
        payload: dict[str, object] | None = None,
    ) -> _HttpResponse:
        parsed = urlparse(url)
        if parsed.scheme not in ("https", "http"):
            raise GitHubSyncError(f"Unsupported URL scheme in {url!r}")

        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._token}",
            "User-Agent": "pr-clearance",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"

        req = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=self._timeout) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return _HttpResponse(status=resp.status, body=raw_body, headers=resp_headers)
        except HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            if exc.code in (401, 403):
                raise PermissionError(
                    f"GitHub API {method} {url} denied ({exc.code}): {err_body}"
                ) from exc
            if exc.code == 404:
                raise FileNotFoundError(f"GitHub API {method} {url} not found (404)") from exc
            raise GitHubSyncError(
                f"GitHub API {method} {url} failed ({exc.code}): {err_body}"
            ) from exc
        except URLError as exc:
            raise GitHubSyncError(f"GitHub API {method} {url} network error: {exc.reason}") from exc

    def find_clearance_comment_id(self, *, pr_number: int) -> int | None:
        """Find an existing PR comment containing the PR Clearance marker."""
        next_url: str | None = (
            f"{self._api_url}/repos/{self._repo}/issues/{pr_number}/comments?per_page=100"
        )
        while next_url is not None:
            resp = self._request(method="GET", url=next_url)
            comments = json.loads(resp.body)
            if not isinstance(comments, list):
                raise GitHubSyncError("Unexpected comments list payload from GitHub API")
            for item in comments:
                if not isinstance(item, dict):
                    continue
                body = item.get("body")
                comment_id = item.get("id")
                if isinstance(body, str) and COMMENT_MARKER in body and isinstance(comment_id, int):
                    return comment_id
            link_header = resp.headers.get("link", "")
            match = _LINK_NEXT_RE.search(link_header)
            next_url = match.group(1) if match is not None else None
        return None

    def upsert_comment(self, *, pr_number: int, body: str) -> None:
        """Update the marked PR Clearance comment in place, or create it if absent."""
        existing_id = self.find_clearance_comment_id(pr_number=pr_number)
        if existing_id is not None:
            url = f"{self._api_url}/repos/{self._repo}/issues/comments/{existing_id}"
            self._request(method="PATCH", url=url, payload={"body": body})
            return
        url = f"{self._api_url}/repos/{self._repo}/issues/{pr_number}/comments"
        self._request(method="POST", url=url, payload={"body": body})

    def ensure_label(self, *, name: str, tier: str) -> None:
        """Create the repository label if it does not already exist."""
        encoded = quote(name, safe="")
        get_url = f"{self._api_url}/repos/{self._repo}/labels/{encoded}"
        try:
            self._request(method="GET", url=get_url)
            return
        except FileNotFoundError:
            pass

        color, description = _TIER_LABEL_META.get(
            tier,
            ("ededed", "PR Clearance tier label"),
        )
        create_url = f"{self._api_url}/repos/{self._repo}/labels"
        try:
            self._request(
                method="POST",
                url=create_url,
                payload={"name": name, "color": color, "description": description},
            )
        except GitHubSyncError as exc:
            if "422" not in str(exc):
                raise

    def sync_clearance_label(
        self,
        *,
        pr_number: int,
        target_label: str,
        label_prefix: str,
        tier: str,
    ) -> None:
        """Remove stale prefix labels and ensure `target_label` is applied to the PR."""
        self.ensure_label(name=target_label, tier=tier)
        labels_url = f"{self._api_url}/repos/{self._repo}/issues/{pr_number}/labels"
        resp = self._request(method="GET", url=labels_url)
        raw_labels = json.loads(resp.body)
        if not isinstance(raw_labels, list):
            raise GitHubSyncError("Unexpected labels payload from GitHub API")

        prefix_slash = f"{label_prefix}/"
        existing_names: set[str] = set()
        for item in raw_labels:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                existing_names.add(item["name"])

        for existing in sorted(existing_names):
            if existing.startswith(prefix_slash) and existing != target_label:
                encoded = quote(existing, safe="")
                del_url = f"{labels_url}/{encoded}"
                with contextlib.suppress(FileNotFoundError):
                    self._request(method="DELETE", url=del_url)

        if target_label not in existing_names:
            self._request(method="POST", url=labels_url, payload={"labels": [target_label]})


def load_event_payload(event_path: Path) -> GitHubEventPayload:
    """Read and validate a GitHub `pull_request` event payload JSON file.

    Args:
        event_path: Path to the JSON file referenced by `GITHUB_EVENT_PATH`.

    Returns:
        Validated `GitHubEventPayload`.

    Raises:
        GitHubSyncError: If the file cannot be read or lacks required PR fields.
    """
    if not event_path.is_file():
        raise GitHubSyncError(f"GitHub event file not found: {event_path}")
    try:
        raw = event_path.read_text(encoding="utf-8")
        return GitHubEventPayload.model_validate_json(raw)
    except (OSError, ValidationError) as exc:
        raise GitHubSyncError(
            f"Invalid GitHub pull_request event payload in {event_path}: {exc}"
        ) from exc


def _write_step_summary(markdown: str) -> None:
    summary_env = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_env:
        return
    with Path(summary_env).open("a", encoding="utf-8") as handle:
        handle.write(markdown)
        if not markdown.endswith("\n"):
            handle.write("\n")


def _write_github_outputs(summary: ScoreSummary) -> None:
    output_env = os.environ.get("GITHUB_OUTPUT", "").strip()
    if not output_env:
        return
    lines = [
        f"score={summary.total_points}",
        f"tier={summary.tier}",
        f"label={summary.label}",
        f"within-budget={'true' if summary.within_budget else 'false'}",
    ]
    with Path(output_env).open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _emit_warning(message: str) -> None:
    logger.warning(message)
    sys.stdout.write(f"::warning::{message}\n")


def run_ci(
    *,
    event_path: Path,
    token: str | None,
    repo_root: Path | None = None,
    config_path: Path | None = None,
    budget_override: float | None = None,
    label_prefix_override: str | None = None,
    fail_on_split: bool = False,
    comment: bool = True,
    api_url: str = "https://api.github.com",
) -> tuple[ScoreSummary, SplitPlan | None]:
    """Execute PR Clearance in GitHub Actions CI for a `pull_request` event.

    Args:
        event_path: Path to the GitHub event payload JSON.
        token: GitHub token with PR comment and label write permissions.
        repo_root: Repository checkout root.
        config_path: Optional YAML config path override.
        budget_override: Optional review budget override.
        label_prefix_override: Optional label prefix override.
        fail_on_split: Whether callers expect non-zero exit when over budget.
        comment: Whether to create/update the sticky PR comment.
        api_url: GitHub REST API base URL.

    Returns:
        Tuple of `(ScoreSummary, SplitPlan | None)`.
    """
    _ = fail_on_split
    root = (repo_root if repo_root is not None else Path.cwd()).resolve()
    payload = load_event_payload(event_path)
    config = load_config(
        config_path=config_path,
        repo_root=root,
        budget_override=budget_override,
        label_prefix_override=label_prefix_override,
    )

    base_sha = payload.pull_request.base.sha
    head_sha = payload.pull_request.head.sha
    diffs = collect_diff(base=base_sha, head=head_sha, repo_root=root)
    summary = score_diff(
        diffs=diffs,
        config=config,
        base_ref=payload.pull_request.base.ref,
        head_ref=head_sha,
    )
    split_plan = None if summary.within_budget else plan_split(summary=summary, repo_root=root)
    markdown = render_markdown(summary=summary, split_plan=split_plan)

    _write_step_summary(markdown)
    _write_github_outputs(summary)

    if payload.is_fork:
        _emit_warning(
            "Fork PR detected (read-only GITHUB_TOKEN); skipping PR comment and label updates."
        )
        return (summary, split_plan)

    if not token:
        _emit_warning("No GitHub token provided; skipping PR comment and label updates.")
        return (summary, split_plan)

    client = GitHubClient(
        token=token,
        repo_full_name=payload.repository.full_name,
        api_url=api_url,
    )
    pr_number = payload.pull_request.number
    try:
        if comment:
            client.upsert_comment(pr_number=pr_number, body=markdown)
        client.sync_clearance_label(
            pr_number=pr_number,
            target_label=summary.label,
            label_prefix=config.label_prefix,
            tier=summary.tier,
        )
    except PermissionError:
        _emit_warning(
            "GitHub token lacks write permission (likely a read-only PR token); "
            "skipping comment/label updates."
        )

    return (summary, split_plan)
