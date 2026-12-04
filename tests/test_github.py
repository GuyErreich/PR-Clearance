# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Tests for GitHub REST client, comment upsert, label sync, fork PRs, and `ci` command."""

import io
import json
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError

import pytest
from pytest_mock import MockerFixture

from pr_clearance.cli import main
from pr_clearance.github import run_ci
from pr_clearance.render import COMMENT_MARKER
from tests.conftest import GitRepoBuilder


class _FakeHttpResponse:
    def __init__(self, status: int, body: object, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self._body = (
            json.dumps(body).encode("utf-8") if not isinstance(body, str) else body.encode("utf-8")
        )
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _write_pr_event(
    *,
    path: Path,
    repo_full_name: str,
    head_repo_full_name: str,
    base_sha: str,
    head_sha: str,
    pr_number: int = 7,
) -> Path:
    payload = {
        "pull_request": {
            "number": pr_number,
            "base": {"sha": base_sha, "ref": "dev", "repo": {"full_name": repo_full_name}},
            "head": {
                "sha": head_sha,
                "ref": "feature/test",
                "repo": {"full_name": head_repo_full_name},
            },
        },
        "repository": {"full_name": repo_full_name},
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_run_ci_creates_comment_and_syncs_labels(
    make_git_repo: Callable[[], GitRepoBuilder],
    tmp_path: Path,
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """First CI run creates the marked comment, creates the label, and removes stale labels."""
    repo = make_git_repo()
    base_sha = repo.run_git("rev-parse", "HEAD")
    repo.run_git("checkout", "-b", "feature/new-mod")
    repo.write_file("src/mod.py", "x = 1\n")
    head_sha = repo.commit_all("feat: add mod")

    event_file = _write_pr_event(
        path=tmp_path / "event.json",
        repo_full_name="GuyErreich/PR-Clearance",
        head_repo_full_name="GuyErreich/PR-Clearance",
        base_sha=base_sha,
        head_sha=head_sha,
    )
    summary_file = tmp_path / "summary.md"
    output_file = tmp_path / "output.txt"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))

    calls: list[tuple[str, str, dict[str, object] | None]] = []

    def fake_urlopen(req, timeout=15.0):  # type: ignore[no-untyped-def]
        _ = timeout
        body = json.loads(req.data.decode("utf-8")) if req.data else None
        calls.append((req.method, req.full_url, body))

        if req.method == "GET" and "/issues/7/comments" in req.full_url:
            return _FakeHttpResponse(200, [])
        if req.method == "POST" and req.full_url.endswith("/issues/7/comments"):
            return _FakeHttpResponse(201, {"id": 99})
        if (
            req.method == "GET"
            and "/repos/GuyErreich/PR-Clearance/labels/clearance%2Feasy" in req.full_url
        ):
            raise HTTPError(req.full_url, 404, "Not Found", Message(), io.BytesIO(b"{}"))
        if (
            req.method == "POST"
            and req.full_url.endswith("/labels")
            and "/issues/" not in req.full_url
        ):
            return _FakeHttpResponse(201, {"name": "clearance/easy"})
        if req.method == "GET" and req.full_url.endswith("/issues/7/labels"):
            return _FakeHttpResponse(200, [{"name": "clearance/heavy"}, {"name": "enhancement"}])
        if req.method == "DELETE" and "/issues/7/labels/clearance%2Fheavy" in req.full_url:
            return _FakeHttpResponse(200, [])
        if req.method == "POST" and req.full_url.endswith("/issues/7/labels"):
            return _FakeHttpResponse(200, [{"name": "clearance/easy"}])
        raise AssertionError(f"Unexpected request: {req.method} {req.full_url}")

    mocker.patch("pr_clearance.github.urlopen", side_effect=fake_urlopen)

    summary, plan = run_ci(event_path=event_file, token="tok-123", repo_root=repo.root)
    assert summary.label == "clearance/easy"
    assert plan is None

    assert any(m == "POST" and u.endswith("/issues/7/comments") for m, u, _ in calls)
    assert any(m == "DELETE" and "clearance%2Fheavy" in u for m, u, _ in calls)
    assert any(
        m == "POST" and u.endswith("/issues/7/labels") and b == {"labels": ["clearance/easy"]}
        for m, u, b in calls
    )
    assert COMMENT_MARKER in summary_file.read_text(encoding="utf-8")
    assert "label=clearance/easy" in output_file.read_text(encoding="utf-8")


def test_run_ci_updates_existing_comment_across_pagination(
    make_git_repo: Callable[[], GitRepoBuilder],
    tmp_path: Path,
    mocker: MockerFixture,
) -> None:
    """Subsequent CI runs PATCH the existing marked comment even if it appears on page 2."""
    repo = make_git_repo()
    base_sha = repo.run_git("rev-parse", "HEAD")
    repo.run_git("checkout", "-b", "feature/update")
    repo.write_file("src/mod.py", "x = 1\n")
    head_sha = repo.commit_all("feat: update")

    event_file = _write_pr_event(
        path=tmp_path / "event.json",
        repo_full_name="GuyErreich/PR-Clearance",
        head_repo_full_name="GuyErreich/PR-Clearance",
        base_sha=base_sha,
        head_sha=head_sha,
    )
    patched: list[tuple[str, str]] = []

    def fake_urlopen(req, timeout=15.0):  # type: ignore[no-untyped-def]
        _ = timeout
        if req.method == "GET" and "page=2" in req.full_url:
            return _FakeHttpResponse(200, [{"id": 555, "body": f"{COMMENT_MARKER}\nold"}])
        if req.method == "GET" and "/issues/7/comments" in req.full_url:
            return _FakeHttpResponse(
                200,
                [{"id": 100, "body": "unrelated comment"}],
                headers={
                    "Link": '<https://api.github.com/repos/GuyErreich/PR-Clearance/issues/7/comments?page=2>; rel="next"'
                },
            )
        if req.method == "PATCH" and req.full_url.endswith("/issues/comments/555"):
            patched.append((req.method, req.full_url))
            return _FakeHttpResponse(200, {"id": 555})
        if req.method == "GET" and "/labels/clearance%2Feasy" in req.full_url:
            return _FakeHttpResponse(200, {"name": "clearance/easy"})
        if req.method == "GET" and req.full_url.endswith("/issues/7/labels"):
            return _FakeHttpResponse(200, [{"name": "clearance/easy"}])
        raise AssertionError(f"Unexpected request: {req.method} {req.full_url}")

    mocker.patch("pr_clearance.github.urlopen", side_effect=fake_urlopen)

    run_ci(event_path=event_file, token="tok-123", repo_root=repo.root)
    assert len(patched) == 1


def test_run_ci_skips_writes_on_fork_and_readonly_403(
    make_git_repo: Callable[[], GitRepoBuilder],
    tmp_path: Path,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Fork PRs and 403 read-only tokens emit warnings and skip mutating PRs without crashing."""
    repo = make_git_repo()
    base_sha = repo.run_git("rev-parse", "HEAD")
    repo.run_git("checkout", "-b", "feature/fork")
    repo.write_file("src/mod.py", "x = 1\n")
    head_sha = repo.commit_all("feat: fork change")

    fork_event = _write_pr_event(
        path=tmp_path / "fork.json",
        repo_full_name="GuyErreich/PR-Clearance",
        head_repo_full_name="someone/PR-Clearance",
        base_sha=base_sha,
        head_sha=head_sha,
    )
    spy = mocker.patch("pr_clearance.github.urlopen")
    run_ci(event_path=fork_event, token="tok-fork", repo_root=repo.root)
    spy.assert_not_called()
    assert "::warning::Fork PR detected" in capsys.readouterr().out

    same_repo_event = _write_pr_event(
        path=tmp_path / "readonly.json",
        repo_full_name="GuyErreich/PR-Clearance",
        head_repo_full_name="GuyErreich/PR-Clearance",
        base_sha=base_sha,
        head_sha=head_sha,
    )

    def raise_403(req, timeout=15.0):  # type: ignore[no-untyped-def]
        _ = timeout
        raise HTTPError(
            req.full_url, 403, "Forbidden", Message(), io.BytesIO(b"Resource not accessible")
        )

    mocker.patch("pr_clearance.github.urlopen", side_effect=raise_403)
    run_ci(event_path=same_repo_event, token="tok-ro", repo_root=repo.root, comment=False)
    assert "::warning::GitHub token lacks write permission" in capsys.readouterr().out


def test_cli_ci_reads_action_env_and_respects_fail_on_split(
    make_git_repo: Callable[[], GitRepoBuilder],
    tmp_path: Path,
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`pr-clearance ci` reads `INPUT_*` env vars and honors `fail-on-split`."""
    repo = make_git_repo()
    base_sha = repo.run_git("rev-parse", "HEAD")
    repo.run_git("checkout", "-b", "feature/oversize-ci")
    repo.write_file("src/huge.py", "".join(f"x_{i} = {i}\n" for i in range(1600)))
    head_sha = repo.commit_all("feat: huge change")

    event_file = _write_pr_event(
        path=tmp_path / "event.json",
        repo_full_name="GuyErreich/PR-Clearance",
        head_repo_full_name="someone/PR-Clearance",
        base_sha=base_sha,
        head_sha=head_sha,
    )
    monkeypatch.chdir(repo.root)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    monkeypatch.setenv("INPUT_GITHUB_TOKEN", "")
    monkeypatch.setenv("INPUT_FAIL_ON_SPLIT", "true")
    monkeypatch.setenv("INPUT_COMMENT", "false")
    mocker.patch("pr_clearance.github.urlopen")

    rc = main(["ci"])
    assert rc == 1
