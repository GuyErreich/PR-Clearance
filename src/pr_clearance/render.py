# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""JSON and Markdown report renderers for pr-clearance."""

from typing import Final

from pydantic import BaseModel

from .score import FileScore, ScoreSummary
from .split import SplitPlan

__all__ = [
    "COMMENT_MARKER",
    "JsonFileBreakdown",
    "JsonReport",
    "JsonSplitLayer",
    "JsonSplitPlan",
    "render_json",
    "render_markdown",
]

COMMENT_MARKER: Final[str] = "<!-- pr-clearance:v1 -->"


class JsonFileBreakdown(BaseModel):
    """JSON representation of one scored or generated file."""

    path: str
    old_path: str | None
    category: str
    status: str
    is_test: bool
    is_generated: bool
    is_binary: bool
    added_lines: int
    removed_lines: int
    hunks: int
    one_liner_hunks: int
    points: float


class JsonSplitLayer(BaseModel):
    """JSON representation of one stack layer."""

    index: int
    branch: str
    kind: str
    files: list[str]
    points: float
    depends_on: list[str]
    over_budget: bool
    rationale: str


class JsonSplitPlan(BaseModel):
    """JSON representation of a deterministic split plan."""

    base_ref: str
    budget: float
    needs_logic_split: bool
    over_budget_units: list[str]
    cycle_units: list[str]
    stack_command: str
    layers: list[JsonSplitLayer]


class JsonReport(BaseModel):
    """Top-level JSON output schema for `pr-clearance score --format json`."""

    base_ref: str
    head_ref: str
    total_points: float
    budget: float
    tier: str
    label: str
    within_budget: bool
    files: list[JsonFileBreakdown]
    generated_files: list[JsonFileBreakdown]
    split_plan: JsonSplitPlan | None


def _fmt_points(value: float) -> str:
    if value.is_integer():
        return f"{int(value):,}"
    return f"{value:,.2f}"


def _file_to_json(entry: FileScore) -> JsonFileBreakdown:
    return JsonFileBreakdown(
        path=entry.path,
        old_path=entry.diff.old_path,
        category=entry.classification.category,
        status=entry.classification.status,
        is_test=entry.classification.is_test,
        is_generated=entry.classification.is_generated,
        is_binary=entry.classification.is_binary,
        added_lines=entry.diff.added_lines,
        removed_lines=entry.diff.removed_lines,
        hunks=len(entry.diff.hunks),
        one_liner_hunks=entry.one_liner_hunks,
        points=entry.points,
    )


def _split_to_json(plan: SplitPlan) -> JsonSplitPlan:
    return JsonSplitPlan(
        base_ref=plan.base_ref,
        budget=plan.budget,
        needs_logic_split=plan.needs_logic_split,
        over_budget_units=list(plan.over_budget_units),
        cycle_units=list(plan.cycle_units),
        stack_command=plan.stack_command,
        layers=[
            JsonSplitLayer(
                index=layer.index,
                branch=layer.branch,
                kind=layer.kind,
                files=[fs.path for fs in layer.files],
                points=layer.points,
                depends_on=list(layer.depends_on),
                over_budget=layer.over_budget,
                rationale=layer.rationale,
            )
            for layer in plan.layers
        ],
    )


def render_json(
    *,
    summary: ScoreSummary,
    split_plan: SplitPlan | None = None,
) -> str:
    """Serialize a score summary and optional split plan as formatted JSON.

    Args:
        summary: Computed diff score summary.
        split_plan: Optional deterministic split proposal.

    Returns:
        JSON string suitable for machine consumption.
    """
    report = JsonReport(
        base_ref=summary.base_ref,
        head_ref=summary.head_ref,
        total_points=summary.total_points,
        budget=summary.budget,
        tier=summary.tier,
        label=summary.label,
        within_budget=summary.within_budget,
        files=[_file_to_json(item) for item in summary.file_scores],
        generated_files=[_file_to_json(item) for item in summary.generated_files],
        split_plan=_split_to_json(split_plan) if split_plan is not None else None,
    )
    return report.model_dump_json(indent=2)


def _format_file_details(entry: FileScore) -> str:
    cat = entry.classification.category
    if cat == "deleted":
        return "deleted (flat)"
    if cat == "renamed":
        return f"renamed from `{entry.diff.old_path}`"
    if cat == "binary":
        return "binary (flat)"
    if cat == "generated":
        return "generated/lock (excluded)"
    return f"+{entry.diff.added_lines} / -{entry.diff.removed_lines}"


def render_markdown(
    *,
    summary: ScoreSummary,
    split_plan: SplitPlan | None = None,
) -> str:
    """Render a Markdown report with marker, breakdown table, and split plan.

    Args:
        summary: Computed diff score summary.
        split_plan: Optional deterministic split proposal when over budget.

    Returns:
        Markdown string beginning with `<!-- pr-clearance:v1 -->`.
    """
    status_text = "Within budget" if summary.within_budget else "Split recommended"
    pts_str = _fmt_points(summary.total_points)
    budget_str = _fmt_points(summary.budget)
    lines: list[str] = [
        COMMENT_MARKER,
        f"## PR Clearance: `{summary.label}` ({pts_str} / {budget_str} pts)",
        "",
        f"**Status:** {status_text} · **Tier:** `{summary.tier}` · "
        f"**Scored files:** {len(summary.file_scores)} · "
        f"**Generated/excluded:** {len(summary.generated_files)}",
        "",
    ]

    if summary.file_scores:
        lines.extend(
            [
                "### File Breakdown",
                "",
                "| File | Category | Details | Points |",
                "|------|----------|---------|-------:|",
            ]
        )
        sorted_files = sorted(
            summary.file_scores,
            key=lambda item: (-item.points, item.path),
        )
        for item in sorted_files:
            details = _format_file_details(item)
            lines.append(
                f"| `{item.path}` | `{item.classification.category}` | {details} | "
                f"{_fmt_points(item.points)} |"
            )
        lines.append("")
    else:
        lines.extend(["No scored file changes detected.", ""])

    if summary.generated_files:
        lines.extend(
            [
                "### Generated / Lock / Vendored Files (0 pts)",
                "",
            ]
        )
        for item in sorted(summary.generated_files, key=lambda entry: entry.path):
            lines.append(f"- `{item.path}`")
        lines.append("")

    if split_plan is not None and split_plan.layers:
        lines.extend(
            [
                "### Proposed Stack Split",
                "",
            ]
        )
        if split_plan.needs_logic_split:
            reasons: list[str] = []
            if split_plan.over_budget_units:
                units_list = ", ".join(f"`{u}`" for u in split_plan.over_budget_units)
                reasons.append(f"over-budget unit(s): {units_list}")
            if split_plan.cycle_units:
                cycles_list = ", ".join(f"`{u}`" for u in split_plan.cycle_units)
                reasons.append(f"import cycle(s): {cycles_list}")
            lines.extend(
                [
                    f"> **Escalation (`needs_logic_split`):** {'; '.join(reasons)}.",
                    "",
                ]
            )

        lines.extend(
            [
                "| Layer | Branch | Files | Points | Depends On | Rationale |",
                "|------:|--------|------:|-------:|------------|-----------|",
            ]
        )
        for layer in split_plan.layers:
            deps = (
                ", ".join(f"`{d}`" for d in layer.depends_on)
                if layer.depends_on
                else f"`{split_plan.base_ref}`"
            )
            flag = " (over budget)" if layer.over_budget else ""
            lines.append(
                f"| {layer.index} | `{layer.branch}` | {len(layer.files)} | "
                f"{_fmt_points(layer.points)}{flag} | {deps} | {layer.rationale} |"
            )
        lines.append("")

        if split_plan.stack_command:
            lines.extend(
                [
                    "Suggested command:",
                    "",
                    "```bash",
                    split_plan.stack_command,
                    "```",
                    "",
                ]
            )

    return "\n".join(lines).rstrip() + "\n"
