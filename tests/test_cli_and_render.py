# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Tests for Markdown/JSON rendering and CLI invocation."""

import json
from collections.abc import Callable

from pr_clearance.cli import main
from pr_clearance.render import COMMENT_MARKER
from tests.conftest import GitRepoBuilder


def test_cli_score_markdown_and_json(
    make_git_repo: Callable[[], GitRepoBuilder],
    capsys,
    monkeypatch,
) -> None:
    """CLI outputs valid Markdown with marker and JSON schema."""
    repo = make_git_repo()
    repo.run_git("checkout", "-b", "feature/small")
    repo.write_file("src/hello.py", "def greet() -> str:\n    return 'hi'\n")
    repo.write_file("uv.lock", "lock\n")
    repo.commit_all("feat: add greet")

    monkeypatch.chdir(repo.root)
    rc_md = main(["score", "--base", "dev", "--format", "markdown"])
    md_out = capsys.readouterr().out
    assert rc_md == 0
    assert md_out.startswith(COMMENT_MARKER)
    assert "`clearance/easy`" in md_out
    assert "`src/hello.py`" in md_out
    assert "### Generated / Lock / Vendored Files (0 pts)" in md_out
    assert "`uv.lock`" in md_out

    rc_json = main(["score", "--base", "dev", "--format", "json"])
    json_out = capsys.readouterr().out
    assert rc_json == 0
    data = json.loads(json_out)
    assert data["tier"] == "easy"
    assert data["label"] == "clearance/easy"
    assert data["within_budget"] is True
    assert data["total_points"] == 7.0
    assert data["split_plan"] is None
    assert len(data["generated_files"]) == 1


def test_cli_score_markdown_split_plan_rendered(
    make_git_repo: Callable[[], GitRepoBuilder],
    capsys,
    monkeypatch,
) -> None:
    """Over-budget markdown output includes split table, escalation banner, and gh stack command."""
    repo = make_git_repo()
    repo.run_git("checkout", "-b", "feature/big-md")
    repo.write_file("src/giant.py", "".join(f"v_{i} = {i}\n" for i in range(1600)))
    repo.commit_all("feat: add giant module")

    monkeypatch.chdir(repo.root)
    rc = main(["score", "--base", "dev", "--format", "markdown"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Split recommended" in out
    assert "### Proposed Stack Split" in out
    assert "Escalation (`needs_logic_split`)" in out
    assert "gh stack init --base dev " in out


def test_cli_score_error_returns_one(
    make_git_repo: Callable[[], GitRepoBuilder],
    capsys,
    monkeypatch,
) -> None:
    """CLI exits 1 with an error message on stderr when base ref is invalid."""
    repo = make_git_repo()
    monkeypatch.chdir(repo.root)

    rc = main(["score", "--base", "nonexistent-branch"])
    captured = capsys.readouterr()
    assert rc == 1
    assert "error:" in captured.err
