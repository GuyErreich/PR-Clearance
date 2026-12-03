# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Review-cost scoring model and tier classification."""

from dataclasses import dataclass
from typing import Literal

from .classify import FileClassification, classify_file
from .config import ClearanceConfig
from .diff import FileDiff, HunkStat

__all__ = [
    "ClearanceTier",
    "FileScore",
    "ScoreSummary",
    "resolve_tier",
    "score_diff",
    "score_file",
]

ClearanceTier = Literal["easy", "moderate", "heavy", "split"]


@dataclass(frozen=True, slots=True)
class FileScore:
    """Computed review cost and metadata for one changed file."""

    diff: FileDiff
    classification: FileClassification
    points: float
    hunk_points: float
    touched_points: float
    one_liner_hunks: int

    @property
    def path(self) -> str:
        """Repository-relative path of the file."""
        return self.diff.path


@dataclass(frozen=True, slots=True)
class ScoreSummary:
    """Aggregated clearance score and per-file breakdown."""

    base_ref: str
    head_ref: str
    total_points: float
    budget: float
    tier: ClearanceTier
    label: str
    within_budget: bool
    file_scores: tuple[FileScore, ...]
    generated_files: tuple[FileScore, ...]


def _score_hunk(*, hunk: HunkStat, config: ClearanceConfig) -> tuple[float, bool]:
    changed = hunk.changed_lines
    if changed == 0:
        return (0.0, False)
    if changed <= config.weights.one_liner_max_lines:
        return (config.weights.one_liner_hunk, True)
    cost = hunk.added * config.weights.added_line + hunk.removed * config.weights.removed_line
    return (cost, False)


def score_file(*, file_diff: FileDiff, config: ClearanceConfig) -> FileScore:
    """Compute review cost points for a single `FileDiff`.

    Args:
        file_diff: Parsed diff metadata and hunks.
        config: Active clearance configuration.

    Returns:
        `FileScore` containing point breakdown and classification.
    """
    classification = classify_file(file_diff=file_diff, config=config)
    weights = config.weights

    if classification.category == "generated":
        return FileScore(
            diff=file_diff,
            classification=classification,
            points=weights.generated_file,
            hunk_points=0.0,
            touched_points=0.0,
            one_liner_hunks=0,
        )

    if classification.category == "deleted":
        return FileScore(
            diff=file_diff,
            classification=classification,
            points=weights.deleted_file,
            hunk_points=0.0,
            touched_points=0.0,
            one_liner_hunks=0,
        )

    if classification.category == "renamed":
        return FileScore(
            diff=file_diff,
            classification=classification,
            points=weights.rename_file,
            hunk_points=0.0,
            touched_points=0.0,
            one_liner_hunks=0,
        )

    if classification.category == "binary":
        return FileScore(
            diff=file_diff,
            classification=classification,
            points=weights.binary_file,
            hunk_points=0.0,
            touched_points=0.0,
            one_liner_hunks=0,
        )

    hunk_points = 0.0
    one_liner_count = 0
    for hunk in file_diff.hunks:
        cost, is_one_liner = _score_hunk(hunk=hunk, config=config)
        hunk_points += cost
        if is_one_liner:
            one_liner_count += 1

    touched_points = weights.touched_file
    raw_total = touched_points + hunk_points
    if classification.is_test:
        raw_total = round(raw_total * weights.test_multiplier, 4)

    return FileScore(
        diff=file_diff,
        classification=classification,
        points=raw_total,
        hunk_points=hunk_points,
        touched_points=touched_points,
        one_liner_hunks=one_liner_count,
    )


def resolve_tier(*, total_points: float, config: ClearanceConfig) -> ClearanceTier:
    """Map total points to a clearance tier using configured thresholds.

    Args:
        total_points: Total review cost points for the diff.
        config: Active clearance configuration.

    Returns:
        Tier name: `easy`, `moderate`, `heavy`, or `split`.
    """
    if total_points > config.budget:
        return "split"
    if total_points <= config.tiers.easy:
        return "easy"
    if total_points <= config.tiers.moderate:
        return "moderate"
    if total_points <= config.heavy_threshold:
        return "heavy"
    return "split"


def score_diff(
    *,
    diffs: tuple[FileDiff, ...],
    config: ClearanceConfig,
    base_ref: str,
    head_ref: str = "HEAD",
) -> ScoreSummary:
    """Score all files in a diff and return the aggregated summary.

    Args:
        diffs: Parsed file diffs.
        config: Active clearance configuration.
        base_ref: Base git reference used for the diff.
        head_ref: Head git reference used for the diff.

    Returns:
        `ScoreSummary` with tier, label, scored files, and generated files.
    """
    scored: list[FileScore] = []
    generated: list[FileScore] = []

    for file_diff in diffs:
        entry = score_file(file_diff=file_diff, config=config)
        if entry.classification.category == "generated":
            generated.append(entry)
        else:
            scored.append(entry)

    total_points = round(sum(item.points for item in scored), 2)
    tier = resolve_tier(total_points=total_points, config=config)
    label = f"{config.label_prefix}/{tier}"

    return ScoreSummary(
        base_ref=base_ref,
        head_ref=head_ref,
        total_points=total_points,
        budget=config.budget,
        tier=tier,
        label=label,
        within_budget=tier != "split",
        file_scores=tuple(scored),
        generated_files=tuple(generated),
    )
