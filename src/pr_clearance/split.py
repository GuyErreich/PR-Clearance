# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Deterministic stack-split planner without model calls."""

import heapq
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from .diff import read_file_at_ref
from .score import FileScore, ScoreSummary

__all__ = [
    "LayerKind",
    "SplitLayer",
    "SplitPlan",
    "WorkUnit",
    "plan_split",
]

LayerKind = Literal["deletions", "renames", "units", "generated"]

_PY_FROM_IMPORT_RE = re.compile(
    r"^\s*from\s+(\.+)([A-Za-z0-9_.]*)\s+import\s+([^\n#]+)",
    re.MULTILINE,
)
_PY_ABS_IMPORT_RE = re.compile(
    r"^\s*(?:from\s+([A-Za-z0-9_.]+)\s+import|import\s+([A-Za-z0-9_.]+))",
    re.MULTILINE,
)
_JS_IMPORT_RE = re.compile(
    r"""(?:import|export)\s+(?:[^'"]*?\s+from\s+)?['"](\.[^'"]+)['"]"""
    r"""|require\(\s*['"](\.[^'"]+)['"]\s*\)""",
)

_PY_EXTS: tuple[str, ...] = (".py",)
_JS_EXTS: tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
_JS_INDEX_FILES: tuple[str, ...] = (
    "index.ts",
    "index.tsx",
    "index.js",
    "index.jsx",
    "index.mts",
    "index.mjs",
)


@dataclass(frozen=True, slots=True)
class WorkUnit:
    """Atomic unit (source file + matched tests + package dir) that is never split."""

    unit_id: str
    package_dir: str
    files: tuple[FileScore, ...]
    points: float
    over_budget: bool


@dataclass(frozen=True, slots=True)
class SplitLayer:
    """One proposed PR layer in a stacked sequence."""

    index: int
    branch: str
    kind: LayerKind
    files: tuple[FileScore, ...]
    points: float
    depends_on: tuple[str, ...]
    over_budget: bool
    rationale: str


@dataclass(frozen=True, slots=True)
class SplitPlan:
    """Deterministic split recommendation and `gh stack` command."""

    base_ref: str
    budget: float
    layers: tuple[SplitLayer, ...]
    needs_logic_split: bool
    over_budget_units: tuple[str, ...]
    cycle_units: tuple[str, ...]
    stack_command: str


def _extract_test_subject(path: str) -> str | None:
    name = PurePosixPath(path).name
    lower = name.lower()

    if lower.endswith(".py"):
        stem = name[:-3]
        if stem.lower().startswith("test_"):
            return stem[5:].lower()
        if stem.lower().endswith("_test"):
            return stem[:-5].lower()
        return None

    for ext in (
        ".test.ts",
        ".test.tsx",
        ".test.js",
        ".test.jsx",
        ".spec.ts",
        ".spec.tsx",
        ".spec.js",
        ".spec.jsx",
        ".test.mts",
        ".test.mjs",
    ):
        if lower.endswith(ext):
            return name[: -len(ext)].lower()

    for ext in ("_test.go", "_test.rs", "_spec.rb"):
        if lower.endswith(ext):
            return name[: -len(ext)].lower()

    for suffix in ("Tests.java", "Test.java", "Tests.kt", "Test.kt", "Tests.cs", "Test.cs"):
        if name.endswith(suffix):
            return name[: -len(suffix)].lower()

    return None


def _source_stem(path: str) -> str:
    return PurePosixPath(path).stem.lower()


def _package_dir(path: str) -> str:
    parent = PurePosixPath(path).parent.as_posix()
    return "." if parent == "" else parent


def _dir_similarity_score(*, test_path: str, source_path: str) -> tuple[int, int]:
    test_parts = [p.lower() for p in PurePosixPath(test_path).parts[:-1]]
    src_parts = [p.lower() for p in PurePosixPath(source_path).parts[:-1]]
    if test_parts == src_parts:
        return (2, len(src_parts))
    overlap = len(set(test_parts) & set(src_parts) - {"src", "lib", "tests", "test", "__tests__"})
    return (1 if overlap > 0 else 0, overlap)


def _match_test_to_source(
    *,
    test_score: FileScore,
    sources: list[FileScore],
) -> FileScore | None:
    subject = _extract_test_subject(test_score.path)
    if not subject:
        return None
    candidates = [src for src in sources if _source_stem(src.path) == subject]
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    ranked = sorted(
        candidates,
        key=lambda src: (
            _dir_similarity_score(test_path=test_score.path, source_path=src.path),
            src.path,
        ),
        reverse=True,
    )
    return ranked[0]


def _build_units(*, remaining: list[FileScore], budget: float) -> list[WorkUnit]:
    sources = [fs for fs in remaining if not fs.classification.is_test]
    tests = [fs for fs in remaining if fs.classification.is_test]

    grouped: dict[str, list[FileScore]] = {src.path: [src] for src in sources}
    unmatched_tests: list[FileScore] = []

    for test_fs in tests:
        owner = _match_test_to_source(test_score=test_fs, sources=sources)
        if owner is not None:
            grouped[owner.path].append(test_fs)
        else:
            unmatched_tests.append(test_fs)

    # Group unmatched tests by their directory so related suite files stay together.
    unmatched_by_dir: dict[str, list[FileScore]] = {}
    for test_fs in unmatched_tests:
        unmatched_by_dir.setdefault(_package_dir(test_fs.path), []).append(test_fs)

    units: list[WorkUnit] = []
    for owner_path in sorted(grouped):
        files = tuple(sorted(grouped[owner_path], key=lambda item: item.path))
        pts = round(sum(item.points for item in files), 2)
        units.append(
            WorkUnit(
                unit_id=owner_path,
                package_dir=_package_dir(owner_path),
                files=files,
                points=pts,
                over_budget=pts > budget,
            )
        )

    for pkg_dir in sorted(unmatched_by_dir):
        files = tuple(sorted(unmatched_by_dir[pkg_dir], key=lambda item: item.path))
        pts = round(sum(item.points for item in files), 2)
        units.append(
            WorkUnit(
                unit_id=files[0].path,
                package_dir=pkg_dir,
                files=files,
                points=pts,
                over_budget=pts > budget,
            )
        )

    return units


def _normalize_posix(parts: list[str]) -> str | None:
    resolved: list[str] = []
    for part in parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not resolved:
                return None
            resolved.pop()
        else:
            resolved.append(part)
    return "/".join(resolved)


def _resolve_python_candidates(*, file_path: str, text: str) -> set[str]:
    targets: set[str] = set()
    file_dir = PurePosixPath(file_path).parent

    for dots_str, mod_str, names_str in _PY_FROM_IMPORT_RE.findall(text):
        up_levels = len(dots_str) - 1
        base_parts = list(file_dir.parts)
        if up_levels > len(base_parts):
            continue
        anchor_parts = base_parts[: len(base_parts) - up_levels]
        rel_parts = [p for p in mod_str.split(".") if p]
        joined = _normalize_posix([*anchor_parts, *rel_parts])
        if joined is not None:
            if joined:
                targets.add(f"{joined}.py")
                targets.add(f"{joined}/__init__.py")
            else:
                targets.add("__init__.py")
        if not mod_str:
            for raw_name in names_str.split(","):
                symbol = raw_name.strip().split(" as ")[0].strip()
                if symbol and symbol.isidentifier():
                    sub_joined = _normalize_posix([*anchor_parts, symbol])
                    if sub_joined:
                        targets.add(f"{sub_joined}.py")
                        targets.add(f"{sub_joined}/__init__.py")

    for from_mod, imp_mod in _PY_ABS_IMPORT_RE.findall(text):
        mod = from_mod or imp_mod
        if not mod or mod.startswith("."):
            continue
        mod_path = "/".join(mod.split("."))
        targets.add(f"{mod_path}.py")
        targets.add(f"{mod_path}/__init__.py")
        targets.add(f"src/{mod_path}.py")
        targets.add(f"src/{mod_path}/__init__.py")

    return targets


def _resolve_js_candidates(*, file_path: str, text: str) -> set[str]:
    targets: set[str] = set()
    file_dir_parts = list(PurePosixPath(file_path).parent.parts)

    for imp_spec, req_spec in _JS_IMPORT_RE.findall(text):
        spec = imp_spec or req_spec
        if not spec:
            continue
        normalized = _normalize_posix([*file_dir_parts, *spec.split("/")])
        if normalized is None:
            continue

        targets.add(normalized)
        stem_base = normalized
        for js_ext in _JS_EXTS:
            if normalized.endswith(js_ext):
                stem_base = normalized[: -len(js_ext)]
                break

        for ext in _JS_EXTS:
            targets.add(f"{stem_base}{ext}")
            targets.add(f"{normalized}{ext}")
        for idx_file in _JS_INDEX_FILES:
            targets.add(f"{normalized}/{idx_file}")

    return targets


def _build_import_graph(
    *,
    units: list[WorkUnit],
    head_ref: str,
    repo_root: Path | None,
) -> tuple[dict[str, set[str]], dict[str, int]]:
    path_to_unit: dict[str, str] = {}
    for unit in units:
        for file_score in unit.files:
            path_to_unit[file_score.path] = unit.unit_id

    # edges[foundation_id] contains consumer_ids (foundation -> consumer)
    edges: dict[str, set[str]] = {unit.unit_id: set() for unit in units}
    in_degree: dict[str, int] = {unit.unit_id: 0 for unit in units}

    if repo_root is None:
        return (edges, in_degree)

    for unit in units:
        for file_score in unit.files:
            if file_score.classification.is_binary:
                continue
            path = file_score.path
            suffix = PurePosixPath(path).suffix.lower()
            if suffix not in _PY_EXTS and suffix not in _JS_EXTS:
                continue
            text = read_file_at_ref(repo_root=repo_root, ref=head_ref, path=path)
            if not text:
                continue

            if suffix in _PY_EXTS:
                candidates = _resolve_python_candidates(file_path=path, text=text)
            else:
                candidates = _resolve_js_candidates(file_path=path, text=text)

            for target_path in candidates:
                foundation_id = path_to_unit.get(target_path)
                if (
                    foundation_id is not None
                    and foundation_id != unit.unit_id
                    and unit.unit_id not in edges[foundation_id]
                ):
                    edges[foundation_id].add(unit.unit_id)
                    in_degree[unit.unit_id] += 1

    return (edges, in_degree)


def _topo_order_units(
    *,
    units: list[WorkUnit],
    edges: dict[str, set[str]],
    in_degree: dict[str, int],
) -> tuple[list[WorkUnit], tuple[str, ...]]:
    unit_map = {unit.unit_id: unit for unit in units}
    remaining_deg = dict(in_degree)
    heap: list[tuple[str, str]] = [
        (unit.package_dir, unit.unit_id) for unit in units if remaining_deg[unit.unit_id] == 0
    ]
    heapq.heapify(heap)

    ordered: list[WorkUnit] = []
    visited: set[str] = set()
    while heap:
        _, uid = heapq.heappop(heap)
        if uid in visited:
            continue
        visited.add(uid)
        ordered.append(unit_map[uid])
        for consumer_id in sorted(edges[uid]):
            remaining_deg[consumer_id] -= 1
            if remaining_deg[consumer_id] == 0:
                consumer = unit_map[consumer_id]
                heapq.heappush(heap, (consumer.package_dir, consumer_id))

    if len(ordered) == len(units):
        return (ordered, ())

    cycle_units = sorted(uid for uid in unit_map if uid not in visited)
    for uid in sorted(
        cycle_units,
        key=lambda item: (remaining_deg[item], unit_map[item].package_dir, item),
    ):
        ordered.append(unit_map[uid])
    return (ordered, tuple(cycle_units))


def _slugify_segment(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return cleaned or "root"


def _layer_slug(*, index: int, prefix: str, pkg_dirs: list[str]) -> str:
    if prefix in ("deletions", "renames", "generated"):
        return f"stack/{index:02d}-{prefix}"
    unique_dirs = sorted({_slugify_segment(d) for d in pkg_dirs})
    if len(unique_dirs) == 1:
        suffix = unique_dirs[0]
    else:
        suffix = f"{unique_dirs[0]}-and-{len(unique_dirs) - 1}-more"
    return f"stack/{index:02d}-{suffix[:40].rstrip('-')}"


def _pack_cheap_files(
    *,
    files: list[FileScore],
    kind: Literal["deletions", "renames"],
    budget: float,
    start_index: int,
    prev_branch: str | None,
) -> tuple[list[SplitLayer], int, str | None]:
    if not files:
        return ([], start_index, prev_branch)

    ordered = sorted(files, key=lambda item: item.path)
    layers: list[SplitLayer] = []
    bucket: list[FileScore] = []
    bucket_pts = 0.0
    idx = start_index
    last_branch = prev_branch

    def flush() -> None:
        nonlocal idx, last_branch, bucket, bucket_pts
        if not bucket:
            return
        branch = _layer_slug(index=idx, prefix=kind, pkg_dirs=[])
        depends = (last_branch,) if last_branch is not None else ()
        rationale = (
            "Remove deleted files before behavioral changes"
            if kind == "deletions"
            else "Apply pure renames/moves before code edits"
        )
        layers.append(
            SplitLayer(
                index=idx,
                branch=branch,
                kind=kind,
                files=tuple(bucket),
                points=round(bucket_pts, 2),
                depends_on=depends,
                over_budget=bucket_pts > budget,
                rationale=rationale,
            )
        )
        last_branch = branch
        idx += 1
        bucket = []
        bucket_pts = 0.0

    for item in ordered:
        if bucket and bucket_pts + item.points > budget:
            flush()
        bucket.append(item)
        bucket_pts += item.points

    flush()
    return (layers, idx, last_branch)


def _pack_units(
    *,
    ordered_units: list[WorkUnit],
    generated_files: tuple[FileScore, ...],
    budget: float,
    start_index: int,
    prev_branch: str | None,
) -> list[SplitLayer]:
    layers: list[SplitLayer] = []
    current_units: list[WorkUnit] = []
    current_points = 0.0
    idx = start_index
    last_branch = prev_branch
    attached_generated = False

    def flush(*, forced_over_budget: bool = False) -> None:
        nonlocal idx, last_branch, current_units, current_points, attached_generated
        if not current_units:
            return
        files: list[FileScore] = [file_score for unit in current_units for file_score in unit.files]
        if not attached_generated and generated_files:
            files.extend(generated_files)
            attached_generated = True

        pkg_dirs = [unit.package_dir for unit in current_units]
        branch = _layer_slug(index=idx, prefix="units", pkg_dirs=pkg_dirs)
        depends = (last_branch,) if last_branch is not None else ()
        over = forced_over_budget or any(unit.over_budget for unit in current_units)
        rationale = (
            "Single unit exceeds budget; escalate to logic split"
            if over
            else "Cohesive source + test units in dependency order"
        )
        layers.append(
            SplitLayer(
                index=idx,
                branch=branch,
                kind="units",
                files=tuple(files),
                points=round(current_points, 2),
                depends_on=depends,
                over_budget=over,
                rationale=rationale,
            )
        )
        last_branch = branch
        idx += 1
        current_units = []
        current_points = 0.0

    for unit in ordered_units:
        if unit.over_budget:
            flush()
            current_units = [unit]
            current_points = unit.points
            flush(forced_over_budget=True)
            continue

        if current_units and current_points + unit.points > budget:
            flush()

        current_units.append(unit)
        current_points += unit.points

    flush()

    if not attached_generated and generated_files:
        if layers:
            last = layers[-1]
            layers[-1] = SplitLayer(
                index=last.index,
                branch=last.branch,
                kind=last.kind,
                files=last.files + generated_files,
                points=last.points,
                depends_on=last.depends_on,
                over_budget=last.over_budget,
                rationale=last.rationale,
            )
        else:
            branch = _layer_slug(index=idx, prefix="generated", pkg_dirs=[])
            depends = (last_branch,) if last_branch is not None else ()
            layers.append(
                SplitLayer(
                    index=idx,
                    branch=branch,
                    kind="generated",
                    files=generated_files,
                    points=0.0,
                    depends_on=depends,
                    over_budget=False,
                    rationale="Generated, lock, and vendored updates",
                )
            )

    return layers


def plan_split(
    *,
    summary: ScoreSummary,
    repo_root: Path | None = None,
) -> SplitPlan:
    """Build a deterministic stacked-PR split plan for a scored diff.

    Args:
        summary: Scored diff summary from `score_diff`.
        repo_root: Repository root used to read file contents for import analysis.

    Returns:
        `SplitPlan` with ordered layers, escalation flags, and `gh stack init` command.
    """
    deletions: list[FileScore] = []
    renames: list[FileScore] = []
    remaining: list[FileScore] = []

    for item in summary.file_scores:
        if item.classification.category == "deleted":
            deletions.append(item)
        elif item.classification.category == "renamed":
            renames.append(item)
        else:
            remaining.append(item)

    layers: list[SplitLayer] = []
    next_idx = 1
    prev_branch: str | None = None

    del_layers, next_idx, prev_branch = _pack_cheap_files(
        files=deletions,
        kind="deletions",
        budget=summary.budget,
        start_index=next_idx,
        prev_branch=prev_branch,
    )
    layers.extend(del_layers)

    ren_layers, next_idx, prev_branch = _pack_cheap_files(
        files=renames,
        kind="renames",
        budget=summary.budget,
        start_index=next_idx,
        prev_branch=prev_branch,
    )
    layers.extend(ren_layers)

    units = _build_units(remaining=remaining, budget=summary.budget)
    edges, in_degree = _build_import_graph(
        units=units,
        head_ref=summary.head_ref,
        repo_root=repo_root,
    )
    ordered_units, cycle_units = _topo_order_units(
        units=units,
        edges=edges,
        in_degree=in_degree,
    )

    unit_layers = _pack_units(
        ordered_units=ordered_units,
        generated_files=summary.generated_files,
        budget=summary.budget,
        start_index=next_idx,
        prev_branch=prev_branch,
    )
    layers.extend(unit_layers)

    over_budget_units = tuple(unit.unit_id for unit in ordered_units if unit.over_budget)
    needs_logic_split = bool(over_budget_units or cycle_units)

    branch_args = " ".join(layer.branch for layer in layers)
    stack_cmd = f"gh stack init --base {summary.base_ref} {branch_args}".strip() if layers else ""

    return SplitPlan(
        base_ref=summary.base_ref,
        budget=summary.budget,
        layers=tuple(layers),
        needs_logic_split=needs_logic_split,
        over_budget_units=over_budget_units,
        cycle_units=cycle_units,
        stack_command=stack_cmd,
    )
