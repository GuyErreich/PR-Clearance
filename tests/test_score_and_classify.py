# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Tests for configuration loading, file classification, and scoring rules."""

from collections.abc import Callable
from pathlib import Path

import pytest

from pr_clearance.config import ClearanceConfig, load_config
from pr_clearance.diff import collect_diff
from pr_clearance.errors import ConfigLoadError, DiffError
from pr_clearance.score import resolve_tier, score_diff
from tests.conftest import GitRepoBuilder


def test_deleted_pure_rename_binary_and_generated_weights(
    make_git_repo: Callable[[], GitRepoBuilder],
) -> None:
    """Verify flat weights for deleted, pure rename, binary, and generated files."""
    repo = make_git_repo()
    repo.write_file("src/remove_me.py", "".join(f"line_{i}\n" for i in range(500)))
    repo.write_file("src/move_me.py", "def keep():\n    return 1\n")
    repo.write_file("uv.lock", "old lock\n")
    repo.commit_all("chore: seed files")

    repo.run_git("checkout", "-b", "feature/categories")
    (repo.root / "src/remove_me.py").unlink()
    repo.run_git("mv", "src/move_me.py", "src/moved_me.py")
    repo.write_bytes("assets/logo.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\xff")
    repo.write_file("uv.lock", "new lock\n" * 500)
    repo.write_file("dist/bundle.js", "console.log(1)\n" * 400)
    repo.write_file("static/app.min.js", "a=1;\n" * 200)
    repo.write_file("src/__snapshots__/widget.snap", "snap\n" * 100)
    repo.commit_all("feat: test categories")

    diffs = collect_diff(base="dev", head="HEAD", repo_root=repo.root)
    summary = score_diff(diffs=diffs, config=ClearanceConfig(), base_ref="dev")

    by_path = {item.path: item for item in summary.file_scores}
    assert by_path["src/remove_me.py"].classification.category == "deleted"
    assert by_path["src/remove_me.py"].points == 5.0
    assert by_path["src/moved_me.py"].classification.category == "renamed"
    assert by_path["src/moved_me.py"].points == 1.0
    assert by_path["assets/logo.png"].classification.category == "binary"
    assert by_path["assets/logo.png"].points == 5.0
    assert summary.total_points == 11.0
    assert summary.tier == "easy"
    assert {item.path for item in summary.generated_files} == {
        "uv.lock",
        "dist/bundle.js",
        "static/app.min.js",
        "src/__snapshots__/widget.snap",
    }
    assert all(item.points == 0.0 for item in summary.generated_files)


def test_hunk_scoring_and_test_multiplier(
    make_git_repo: Callable[[], GitRepoBuilder],
) -> None:
    """One-liner hunks cost 2, larger hunks cost added + 0.5*removed, tests get 0.75x."""
    repo = make_git_repo()
    repo.write_file(
        "src/app.py",
        "\n".join(f"line_{i}" for i in range(30)) + "\n",
    )
    repo.commit_all("chore: seed app")

    repo.run_git("checkout", "-b", "feature/hunks")
    # Hunk 1 (line 2): 1-line edit (added=1, removed=1 => 2 changed => one-liner = 2)
    # Hunk 2 (lines 15..20): replace 4 lines with 10 lines => 10 + 0.5*4 = 12
    lines = (repo.root / "src/app.py").read_text(encoding="utf-8").splitlines()
    lines[1] = "line_1_edited"
    lines[15:19] = [f"new_{i}" for i in range(10)]
    repo.write_file("src/app.py", "\n".join(lines) + "\n")

    # Add a 95-line test file: (5 touched + 95 added) * 0.75 = 75.0
    repo.write_file(
        "tests/test_app.py",
        "".join(f"def test_{i}(): pass\n" for i in range(95)),
    )
    repo.commit_all("feat: update app and add tests")

    diffs = collect_diff(base="dev", head="HEAD", repo_root=repo.root)
    summary = score_diff(diffs=diffs, config=ClearanceConfig(), base_ref="dev")

    by_path = {item.path: item for item in summary.file_scores}
    app_score = by_path["src/app.py"]
    assert app_score.one_liner_hunks == 1
    assert app_score.hunk_points == 14.0
    assert app_score.points == 19.0

    test_score = by_path["tests/test_app.py"]
    assert test_score.classification.is_test is True
    assert test_score.classification.category == "test"
    assert test_score.points == 75.0
    assert summary.total_points == 94.0


@pytest.mark.parametrize(
    ("points", "expected_tier"),
    [
        (0.0, "easy"),
        (400.0, "easy"),
        (400.5, "moderate"),
        (1000.0, "moderate"),
        (1001.0, "heavy"),
        (1500.0, "heavy"),
        (1500.5, "split"),
    ],
)
def test_tier_boundaries(points: float, expected_tier: str) -> None:
    """Verify exact tier boundary transitions."""
    assert resolve_tier(total_points=points, config=ClearanceConfig()) == expected_tier


def test_load_config_valid_override_and_errors(tmp_path: Path) -> None:
    """Validate YAML loading, overrides, and error handling."""
    cfg_dir = tmp_path / ".github"
    cfg_dir.mkdir()
    (cfg_dir / "pr-clearance.yml").write_text(
        "budget: 1200\nlabel_prefix: review\nweights:\n  touched_file: 3\n",
        encoding="utf-8",
    )

    loaded = load_config(repo_root=tmp_path, budget_override=900)
    assert loaded.budget == 900.0
    assert loaded.label_prefix == "review"
    assert loaded.weights.touched_file == 3.0

    with pytest.raises(ConfigLoadError, match="not found"):
        load_config(config_path=Path("missing.yml"), repo_root=tmp_path)

    (cfg_dir / "bad.yml").write_text("unknown_key: 1\n", encoding="utf-8")
    with pytest.raises(ConfigLoadError, match="Invalid configuration"):
        load_config(config_path=cfg_dir / "bad.yml", repo_root=tmp_path)

    (cfg_dir / "broken.yml").write_text(": [unclosed\n", encoding="utf-8")
    with pytest.raises(ConfigLoadError, match="Invalid YAML"):
        load_config(config_path=cfg_dir / "broken.yml", repo_root=tmp_path)


def test_collect_diff_missing_base_raises(make_git_repo: Callable[[], GitRepoBuilder]) -> None:
    """Raise DiffError when base ref does not exist."""
    repo = make_git_repo()
    with pytest.raises(DiffError):
        collect_diff(base="does-not-exist", head="HEAD", repo_root=repo.root)
