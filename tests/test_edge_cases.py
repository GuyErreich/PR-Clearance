# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Unit-test fixtures for the four required scoring edge cases."""

import json
from collections.abc import Callable

from pr_clearance.cli import main
from pr_clearance.config import ClearanceConfig
from pr_clearance.diff import collect_diff
from pr_clearance.score import score_diff
from pr_clearance.split import plan_split
from tests.conftest import GitRepoBuilder


def _lines(count: int, *, prefix: str = "x") -> str:
    return "".join(f"{prefix}_{idx} = {idx}\n" for idx in range(count))


def test_edge_case_one_big_file_1400_lines_passes(
    make_git_repo: Callable[[], GitRepoBuilder],
) -> None:
    """One big file of ~1400 lines scores 1405 and passes under heavy tier."""
    repo = make_git_repo()
    repo.run_git("checkout", "-b", "feature/big-file")
    repo.write_file("src/big_module.py", _lines(1400))
    repo.commit_all("feat: add 1400-line module")

    diffs = collect_diff(base="dev", head="HEAD", repo_root=repo.root)
    summary = score_diff(diffs=diffs, config=ClearanceConfig(), base_ref="dev")

    assert summary.total_points == 1405.0
    assert summary.tier == "heavy"
    assert summary.label == "clearance/heavy"
    assert summary.within_budget is True


def test_edge_case_forty_oneliners_ten_deletes_and_1000_line_file_passes(
    make_git_repo: Callable[[], GitRepoBuilder],
) -> None:
    """40 one-liners (280) + 10 deletions (50) + 1000-line file (1005) = 1335 passes."""
    repo = make_git_repo()
    for idx in range(40):
        repo.write_file(f"src/mod_{idx:02d}.py", "value = 1\n")
    for idx in range(10):
        repo.write_file(f"src/old_{idx:02d}.py", _lines(80, prefix="old"))
    repo.commit_all("chore: seed baseline files")

    repo.run_git("checkout", "-b", "feature/mixed-change")
    for idx in range(40):
        repo.write_file(f"src/mod_{idx:02d}.py", "value = 2\n")
    for idx in range(10):
        (repo.root / f"src/old_{idx:02d}.py").unlink()
    repo.write_file("src/new_1000.py", _lines(1000))
    repo.commit_all("feat: mixed refactor and new module")

    diffs = collect_diff(base="dev", head="HEAD", repo_root=repo.root)
    summary = score_diff(diffs=diffs, config=ClearanceConfig(), base_ref="dev")

    assert summary.total_points == 1335.0
    assert summary.tier == "heavy"
    assert summary.label == "clearance/heavy"
    assert summary.within_budget is True


def test_edge_case_four_medium_files_300_lines_passes(
    make_git_repo: Callable[[], GitRepoBuilder],
) -> None:
    """4 medium files of ~300 lines each score 1220 and pass under heavy tier."""
    repo = make_git_repo()
    repo.run_git("checkout", "-b", "feature/four-medium")
    for idx in range(4):
        repo.write_file(f"src/part_{idx}.py", _lines(300))
    repo.commit_all("feat: add four medium modules")

    diffs = collect_diff(base="dev", head="HEAD", repo_root=repo.root)
    summary = score_diff(diffs=diffs, config=ClearanceConfig(), base_ref="dev")

    assert summary.total_points == 1220.0
    assert summary.tier == "heavy"
    assert summary.label == "clearance/heavy"
    assert summary.within_budget is True


def test_edge_case_raw_2000_line_change_fails_and_proposes_split(
    make_git_repo: Callable[[], GitRepoBuilder],
    capsys,
    monkeypatch,
) -> None:
    """A raw 2000-line change in one area exceeds 1500, fails, and proposes a split."""
    repo = make_git_repo()
    repo.run_git("checkout", "-b", "feature/oversized")
    repo.write_file("src/area/monolith.py", _lines(2000))
    repo.commit_all("feat: add 2000-line change")

    diffs = collect_diff(base="dev", head="HEAD", repo_root=repo.root)
    summary = score_diff(diffs=diffs, config=ClearanceConfig(), base_ref="dev")
    plan = plan_split(summary=summary, repo_root=repo.root)

    assert summary.total_points == 2005.0
    assert summary.tier == "split"
    assert summary.label == "clearance/split"
    assert summary.within_budget is False
    assert plan.needs_logic_split is True
    assert plan.over_budget_units == ("src/area/monolith.py",)
    assert plan.stack_command.startswith("gh stack init --base dev ")

    monkeypatch.chdir(repo.root)
    exit_code = main(["score", "--base", "dev", "--format", "json", "--fail-on-split"])
    assert exit_code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["tier"] == "split"
    assert payload["split_plan"]["needs_logic_split"] is True
    assert payload["split_plan"]["stack_command"].startswith("gh stack init --base dev ")
