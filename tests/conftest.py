# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Shared git-repository fixtures for pr-clearance tests."""

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest


class GitRepoBuilder:
    """Helper for constructing temporary git repositories and branches."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def run_git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(self.root), *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def write_file(self, rel_path: str, content: str) -> Path:
        target = self.root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def write_bytes(self, rel_path: str, data: bytes) -> Path:
        target = self.root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def commit_all(self, message: str) -> str:
        self.run_git("add", "-A")
        self.run_git("commit", "-m", message, "--allow-empty")
        return self.run_git("rev-parse", "HEAD")


@pytest.fixture
def make_git_repo(tmp_path: Path) -> Callable[[], GitRepoBuilder]:
    """Create an initialized git repository in `tmp_path` with a `dev` base branch."""

    def _create() -> GitRepoBuilder:
        repo_dir = tmp_path / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        builder = GitRepoBuilder(repo_dir)
        builder.run_git("init", "-b", "dev")
        builder.run_git("config", "user.name", "Test User")
        builder.run_git("config", "user.email", "test@example.com")
        builder.write_file("README.md", "# test repo\n")
        builder.commit_all("chore: initial commit")
        return builder

    return _create
