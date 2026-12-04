# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""File classification for scoring and stack splitting."""

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Literal

from .config import ClearanceConfig
from .diff import DiffStatus, FileDiff

__all__ = [
    "FileCategory",
    "FileClassification",
    "classify_file",
    "matches_any_glob",
]

FileCategory = Literal["generated", "deleted", "renamed", "binary", "test", "source"]

_TEST_NAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^test_.*\.py$", re.IGNORECASE),
    re.compile(r"^.*_test\.py$", re.IGNORECASE),
    re.compile(r"^conftest\.py$", re.IGNORECASE),
    re.compile(r"^.*\.(test|spec)\.(ts|tsx|js|jsx|mts|cts|mjs|cjs)$", re.IGNORECASE),
    re.compile(r"^.*_test\.(go|rs)$", re.IGNORECASE),
    re.compile(r"^.*_spec\.rb$", re.IGNORECASE),
    re.compile(r"^.*Tests?\.(java|kt|cs)$"),
)

_TEST_DIRS: frozenset[str] = frozenset({"test", "tests", "__tests__", "spec", "specs"})


@dataclass(frozen=True, slots=True)
class FileClassification:
    """Classification metadata for a single diffed file."""

    path: str
    category: FileCategory
    status: DiffStatus
    is_test: bool
    is_generated: bool
    is_binary: bool


@lru_cache(maxsize=256)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    normalized = pattern.strip().lstrip("./")
    parts: list[str] = ["^"]
    idx = 0
    length = len(normalized)
    while idx < length:
        if normalized[idx : idx + 3] == "**/":
            parts.append("(?:.*/)?")
            idx += 3
            continue
        if normalized[idx : idx + 2] == "**":
            parts.append(".*")
            idx += 2
            continue
        char = normalized[idx]
        if char == "*":
            parts.append("[^/]*")
        elif char == "?":
            parts.append("[^/]")
        else:
            parts.append(re.escape(char))
        idx += 1
    parts.append("$")
    return re.compile("".join(parts))


def matches_any_glob(*, path: str, patterns: tuple[str, ...] | list[str]) -> bool:
    """Return True if a POSIX path matches any glob pattern in `patterns`.

    Args:
        path: Repository-relative POSIX path.
        patterns: Glob patterns supporting `*`, `?`, and `**`.

    Returns:
        True when at least one pattern matches `path` or its basename.
    """
    posix_path = PurePosixPath(path).as_posix()
    basename = PurePosixPath(path).name
    for pattern in patterns:
        compiled = _compile_glob(pattern)
        if compiled.match(posix_path):
            return True
        if "/" not in pattern and compiled.match(basename):
            return True
    return False


def _is_test_path(*, path: str, test_globs: list[str]) -> bool:
    if test_globs and matches_any_glob(path=path, patterns=test_globs):
        return True
    posix = PurePosixPath(path)
    name = posix.name
    if any(pattern.match(name) for pattern in _TEST_NAME_PATTERNS):
        return True
    parent_parts = {part.lower() for part in posix.parts[:-1]}
    return bool(parent_parts & _TEST_DIRS)


def classify_file(*, file_diff: FileDiff, config: ClearanceConfig) -> FileClassification:
    """Classify a `FileDiff` into a scoring category and role flags.

    Args:
        file_diff: Parsed git diff for one file.
        config: Active clearance configuration.

    Returns:
        A `FileClassification` describing how the file is scored and grouped.
    """
    is_generated = matches_any_glob(path=file_diff.path, patterns=config.generated_globs)
    is_test = not is_generated and _is_test_path(
        path=file_diff.path,
        test_globs=config.test_globs,
    )

    if is_generated:
        category: FileCategory = "generated"
    elif file_diff.status == "deleted":
        category = "deleted"
    elif file_diff.is_pure_rename:
        category = "renamed"
    elif file_diff.is_binary:
        category = "binary"
    elif is_test:
        category = "test"
    else:
        category = "source"

    return FileClassification(
        path=file_diff.path,
        category=category,
        status=file_diff.status,
        is_test=is_test,
        is_generated=is_generated,
        is_binary=file_diff.is_binary,
    )
