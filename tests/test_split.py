# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Tests for unit grouping, import graph ordering, peeling, bin-packing, and cycles."""

from collections.abc import Callable

from pr_clearance.config import ClearanceConfig
from pr_clearance.diff import collect_diff
from pr_clearance.score import score_diff
from pr_clearance.split import plan_split
from tests.conftest import GitRepoBuilder


def _filler(lines: int, prefix: str = "x") -> str:
    return "".join(f"{prefix}_{idx} = {idx}\n" for idx in range(lines))


def test_split_peels_deletions_renames_and_orders_python_foundations(
    make_git_repo: Callable[[], GitRepoBuilder],
) -> None:
    """Deletions and renames peel first; Python foundations precede consumers; units stay intact."""
    repo = make_git_repo()
    repo.write_file("src/pkg/__init__.py", "")
    repo.write_file("src/legacy.py", "x = 1\n")
    repo.write_file("src/old_name.py", "y = 2\n")
    repo.commit_all("chore: seed baseline")

    repo.run_git("checkout", "-b", "feature/layered-python")
    (repo.root / "src/legacy.py").unlink()
    repo.run_git("mv", "src/old_name.py", "src/new_name.py")

    # Consumer depends on foundation via relative import; each unit fits under 1500.
    repo.write_file("src/pkg/core.py", _filler(900, prefix="core"))
    repo.write_file("tests/pkg/test_core.py", _filler(200, prefix="tcore"))
    repo.write_file(
        "src/pkg/service.py",
        "from .core import core_0\n" + _filler(900, prefix="svc"),
    )
    repo.write_file("tests/pkg/test_service.py", _filler(200, prefix="tsvc"))
    repo.write_file("uv.lock", "lock content\n" * 50)
    repo.commit_all("feat: refactor and split-worthy feature")

    diffs = collect_diff(base="dev", head="HEAD", repo_root=repo.root)
    summary = score_diff(diffs=diffs, config=ClearanceConfig(), base_ref="dev")
    plan = plan_split(summary=summary, repo_root=repo.root)

    assert summary.within_budget is False
    assert plan.needs_logic_split is False
    assert [layer.kind for layer in plan.layers] == ["deletions", "renames", "units", "units"]
    assert plan.layers[0].files[0].path == "src/legacy.py"
    assert plan.layers[1].files[0].path == "src/new_name.py"

    layer_2_paths = {item.path for item in plan.layers[2].files}
    layer_3_paths = {item.path for item in plan.layers[3].files}
    assert {"src/pkg/core.py", "tests/pkg/test_core.py", "uv.lock"} <= layer_2_paths
    assert {"src/pkg/service.py", "tests/pkg/test_service.py"} == layer_3_paths
    assert all(layer.points <= 1500.0 for layer in plan.layers)
    assert plan.stack_command.startswith("gh stack init --base dev ")
    for layer in plan.layers:
        assert layer.branch in plan.stack_command


def test_split_orders_typescript_relative_imports_and_keeps_tests_with_source(
    make_git_repo: Callable[[], GitRepoBuilder],
) -> None:
    """TS/JS relative imports order foundations before consumers and keep tests paired."""
    repo = make_git_repo()
    repo.run_git("checkout", "-b", "feature/ts-stack")

    repo.write_file("web/base.ts", _filler(800, prefix="export const b"))
    repo.write_file("web/base.test.ts", _filler(100, prefix="const tb"))
    repo.write_file(
        "web/widget.ts",
        "import { b_0 } from './base';\n" + _filler(800, prefix="export const w"),
    )
    repo.write_file("web/widget.test.ts", _filler(100, prefix="const tw"))
    repo.commit_all("feat: add ts modules")

    diffs = collect_diff(base="dev", head="HEAD", repo_root=repo.root)
    summary = score_diff(diffs=diffs, config=ClearanceConfig(), base_ref="dev")
    plan = plan_split(summary=summary, repo_root=repo.root)

    assert plan.needs_logic_split is False
    assert len(plan.layers) == 2
    assert {f.path for f in plan.layers[0].files} == {"web/base.ts", "web/base.test.ts"}
    assert {f.path for f in plan.layers[1].files} == {"web/widget.ts", "web/widget.test.ts"}


def test_split_pairs_go_tests_and_disambiguates_same_stem_by_directory(
    make_git_repo: Callable[[], GitRepoBuilder],
) -> None:
    """Go `_test.go` pairs with same-dir source file even when another dir shares the stem."""
    repo = make_git_repo()
    repo.run_git("checkout", "-b", "feature/go-units")

    repo.write_file("pkg/alpha/handler.go", _filler(850, prefix="// a"))
    repo.write_file("pkg/alpha/handler_test.go", _filler(120, prefix="// ta"))
    repo.write_file("pkg/beta/handler.go", _filler(850, prefix="// b"))
    repo.write_file("pkg/beta/handler_test.go", _filler(120, prefix="// tb"))
    repo.commit_all("feat: add go handlers")

    diffs = collect_diff(base="dev", head="HEAD", repo_root=repo.root)
    summary = score_diff(diffs=diffs, config=ClearanceConfig(), base_ref="dev")
    plan = plan_split(summary=summary, repo_root=repo.root)

    assert plan.needs_logic_split is False
    assert len(plan.layers) == 2
    assert {f.path for f in plan.layers[0].files} == {
        "pkg/alpha/handler.go",
        "pkg/alpha/handler_test.go",
    }
    assert {f.path for f in plan.layers[1].files} == {
        "pkg/beta/handler.go",
        "pkg/beta/handler_test.go",
    }


def test_split_detects_import_cycle_and_flags_logic_split(
    make_git_repo: Callable[[], GitRepoBuilder],
) -> None:
    """A cycle in relative imports triggers `needs_logic_split` and records cycle units."""
    repo = make_git_repo()
    repo.write_file("pkg/__init__.py", "")
    repo.commit_all("chore: seed pkg")

    repo.run_git("checkout", "-b", "feature/cycle")
    repo.write_file("pkg/alpha.py", "from .beta import b_0\n" + _filler(800, prefix="a"))
    repo.write_file("pkg/beta.py", "from .alpha import a_0\n" + _filler(800, prefix="b"))
    repo.commit_all("feat: cyclic modules")

    diffs = collect_diff(base="dev", head="HEAD", repo_root=repo.root)
    summary = score_diff(diffs=diffs, config=ClearanceConfig(), base_ref="dev")
    plan = plan_split(summary=summary, repo_root=repo.root)

    assert plan.needs_logic_split is True
    assert set(plan.cycle_units) == {"pkg/alpha.py", "pkg/beta.py"}
    assert len(plan.layers) == 2
