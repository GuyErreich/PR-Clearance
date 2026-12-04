# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Git diff extraction and hunk parsing for pr-clearance."""

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .errors import DiffError

__all__ = [
    "DiffStatus",
    "FileDiff",
    "HunkStat",
    "collect_diff",
    "read_file_at_ref",
]

DiffStatus = Literal["added", "modified", "deleted", "renamed"]

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_DIFF_HEADER_RE = re.compile(r"^diff --git a/(.+) b/(.+)$")
_RENAME_TO_RE = re.compile(r"^rename to (.+)$")
_RENAME_FROM_RE = re.compile(r"^rename from (.+)$")


@dataclass(frozen=True, slots=True)
class HunkStat:
    """Line counts for a single unified diff hunk."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int

    @property
    def added(self) -> int:
        """Number of added lines in this hunk."""
        return self.new_count

    @property
    def removed(self) -> int:
        """Number of removed lines in this hunk."""
        return self.old_count

    @property
    def changed_lines(self) -> int:
        """Total added plus removed lines in this hunk."""
        return self.added + self.removed


@dataclass(frozen=True, slots=True)
class FileDiff:
    """Parsed git diff metadata and hunks for one file."""

    path: str
    status: DiffStatus
    added_lines: int
    removed_lines: int
    is_binary: bool
    hunks: tuple[HunkStat, ...]
    old_path: str | None = None

    @property
    def is_pure_rename(self) -> bool:
        """Return True when the file was renamed or moved without content edits."""
        return (
            self.status == "renamed"
            and self.added_lines == 0
            and self.removed_lines == 0
            and not self.hunks
        )


@dataclass(frozen=True, slots=True)
class _RawEntry:
    status: DiffStatus
    path: str
    old_path: str | None


@dataclass(frozen=True, slots=True)
class _NumstatEntry:
    path: str
    old_path: str | None
    added_lines: int
    removed_lines: int
    is_binary: bool


def _run_git_bytes(*, repo_root: Path, args: list[str]) -> bytes:
    cmd = [
        "git",
        "-C",
        str(repo_root),
        "-c",
        "diff.mnemonicPrefix=false",
        "-c",
        "diff.noprefix=false",
        *args,
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise DiffError(f"git {' '.join(args)} failed (exit {proc.returncode}): {stderr}")
    return proc.stdout


def _map_git_status(code: str) -> DiffStatus:
    letter = code[:1]
    if letter == "A":
        return "added"
    if letter == "D":
        return "deleted"
    if letter == "R":
        return "renamed"
    return "modified"


def _parse_raw_z(raw_bytes: bytes) -> list[_RawEntry]:
    tokens = [tok.decode("utf-8", errors="replace") for tok in raw_bytes.split(b"\x00")]
    entries: list[_RawEntry] = []
    idx = 0
    while idx < len(tokens):
        header = tokens[idx]
        idx += 1
        if not header:
            continue
        if not header.startswith(":"):
            raise DiffError(f"Unexpected git diff --raw record: {header!r}")
        status_code = header.split()[-1]
        status = _map_git_status(status_code)
        if status_code.startswith(("R", "C")):
            if idx + 1 >= len(tokens):
                raise DiffError("Truncated rename record in git diff --raw output")
            old_path = tokens[idx]
            new_path = tokens[idx + 1]
            idx += 2
            entries.append(_RawEntry(status=status, path=new_path, old_path=old_path))
        else:
            if idx >= len(tokens):
                raise DiffError("Truncated path record in git diff --raw output")
            path = tokens[idx]
            idx += 1
            entries.append(_RawEntry(status=status, path=path, old_path=None))
    return entries


def _parse_numstat_z(numstat_bytes: bytes) -> list[_NumstatEntry]:
    tokens = [tok.decode("utf-8", errors="replace") for tok in numstat_bytes.split(b"\x00")]
    entries: list[_NumstatEntry] = []
    idx = 0
    while idx < len(tokens):
        record = tokens[idx]
        idx += 1
        if not record:
            continue
        parts = record.split("\t", 2)
        if len(parts) != 3:
            raise DiffError(f"Unexpected git diff --numstat record: {record!r}")
        added_str, removed_str, path_part = parts
        is_binary = added_str == "-" or removed_str == "-"
        added = 0 if is_binary else int(added_str)
        removed = 0 if is_binary else int(removed_str)
        if path_part == "":
            if idx + 1 >= len(tokens):
                raise DiffError("Truncated rename record in git diff --numstat output")
            old_path = tokens[idx]
            new_path = tokens[idx + 1]
            idx += 2
            entries.append(
                _NumstatEntry(
                    path=new_path,
                    old_path=old_path,
                    added_lines=added,
                    removed_lines=removed,
                    is_binary=is_binary,
                )
            )
        else:
            entries.append(
                _NumstatEntry(
                    path=path_part,
                    old_path=None,
                    added_lines=added,
                    removed_lines=removed,
                    is_binary=is_binary,
                )
            )
    return entries


def _unquote_git_path(value: str) -> str:
    if not (value.startswith('"') and value.endswith('"')):
        return value
    inner = value[1:-1]
    raw = inner.encode("latin1", errors="replace").decode("unicode_escape")
    return raw.encode("latin1", errors="replace").decode("utf-8", errors="replace")


def _parse_hunks_by_section(patch_text: str) -> list[tuple[str | None, tuple[HunkStat, ...]]]:
    sections: list[tuple[str | None, tuple[HunkStat, ...]]] = []
    current_path: str | None = None
    current_hunks: list[HunkStat] = []
    in_section = False
    remaining_old = 0
    remaining_new = 0

    for line in patch_text.splitlines():
        if remaining_old > 0 or remaining_new > 0:
            if line.startswith("-"):
                remaining_old = max(0, remaining_old - 1)
                continue
            if line.startswith("+"):
                remaining_new = max(0, remaining_new - 1)
                continue
            if line.startswith("\\"):
                continue
            # Unexpected end of hunk body; reset and parse line normally.
            remaining_old = 0
            remaining_new = 0

        if line.startswith("diff --git "):
            if in_section:
                sections.append((current_path, tuple(current_hunks)))
            in_section = True
            current_hunks = []
            match = _DIFF_HEADER_RE.match(line)
            current_path = _unquote_git_path(match.group(2)) if match is not None else None
            continue

        if not in_section:
            continue

        rename_to = _RENAME_TO_RE.match(line)
        if rename_to is not None:
            current_path = _unquote_git_path(rename_to.group(1))
            continue

        rename_from = _RENAME_FROM_RE.match(line)
        if rename_from is not None and current_path is None:
            current_path = _unquote_git_path(rename_from.group(1))
            continue

        if line.startswith("+++ b/"):
            current_path = _unquote_git_path(line[6:])
            continue

        if line.startswith("--- a/") and current_path is None:
            current_path = _unquote_git_path(line[6:])
            continue

        hunk_match = _HUNK_RE.match(line)
        if hunk_match is not None:
            old_start = int(hunk_match.group(1))
            old_count = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
            new_start = int(hunk_match.group(3))
            new_count = int(hunk_match.group(4)) if hunk_match.group(4) is not None else 1
            current_hunks.append(
                HunkStat(
                    old_start=old_start,
                    old_count=old_count,
                    new_start=new_start,
                    new_count=new_count,
                )
            )
            remaining_old = old_count
            remaining_new = new_count

    if in_section:
        sections.append((current_path, tuple(current_hunks)))

    return sections


def _resolve_diff_range(*, repo_root: Path, base: str, head: str) -> str:
    probe = subprocess.run(
        ["git", "-C", str(repo_root), "merge-base", base, head],
        capture_output=True,
        check=False,
    )
    if probe.returncode == 0:
        return f"{base}...{head}"
    # Fallback for shallow clones or unrelated histories where merge-base is missing.
    return f"{base}..{head}"


def collect_diff(
    *,
    base: str,
    head: str = "HEAD",
    repo_root: Path | None = None,
) -> tuple[FileDiff, ...]:
    """Run git diff between `base` and `head` and parse per-file stats and hunks.

    Args:
        base: Base git ref or commit SHA.
        head: Head git ref or commit SHA. Defaults to `HEAD`.
        repo_root: Repository root directory. Defaults to the current working directory.

    Returns:
        Tuple of parsed `FileDiff` entries sorted in git diff order.

    Raises:
        DiffError: If git invocation or diff parsing fails.
    """
    root = repo_root if repo_root is not None else Path.cwd()
    diff_range = _resolve_diff_range(repo_root=root, base=base, head=head)

    raw_bytes = _run_git_bytes(
        repo_root=root,
        args=["diff", "-M", "--raw", "-z", diff_range],
    )
    raw_entries = _parse_raw_z(raw_bytes)
    if not raw_entries:
        return ()

    numstat_bytes = _run_git_bytes(
        repo_root=root,
        args=["diff", "-M", "--numstat", "-z", diff_range],
    )
    numstat_entries = _parse_numstat_z(numstat_bytes)

    patch_bytes = _run_git_bytes(
        repo_root=root,
        args=[
            "diff",
            "-M",
            "-U0",
            "--no-color",
            "--no-ext-diff",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            diff_range,
        ],
    )
    patch_text = patch_bytes.decode("utf-8", errors="replace")
    sections = _parse_hunks_by_section(patch_text)

    numstat_by_key: dict[tuple[str, str | None], _NumstatEntry] = {
        (entry.path, entry.old_path): entry for entry in numstat_entries
    }
    hunks_by_path: dict[str, tuple[HunkStat, ...]] = {}
    for sec_path, sec_hunks in sections:
        if sec_path is not None:
            hunks_by_path[sec_path] = sec_hunks

    results: list[FileDiff] = []
    for idx, raw in enumerate(raw_entries):
        num = numstat_by_key.get((raw.path, raw.old_path))
        if num is None and idx < len(numstat_entries):
            num = numstat_entries[idx]

        added = num.added_lines if num is not None else 0
        removed = num.removed_lines if num is not None else 0
        is_binary = num.is_binary if num is not None else False

        hunks = hunks_by_path.get(raw.path)
        if hunks is None and idx < len(sections):
            hunks = sections[idx][1]
        if hunks is None:
            hunks = ()

        if not hunks and not is_binary and raw.status != "deleted" and (added > 0 or removed > 0):
            hunks = (HunkStat(old_start=1, old_count=removed, new_start=1, new_count=added),)

        results.append(
            FileDiff(
                path=raw.path,
                status=raw.status,
                added_lines=added,
                removed_lines=removed,
                is_binary=is_binary,
                hunks=hunks,
                old_path=raw.old_path,
            )
        )

    return tuple(results)


def read_file_at_ref(
    *,
    repo_root: Path,
    ref: str,
    path: str,
) -> str | None:
    """Read UTF-8 text of a file at `ref`, falling back to working tree if needed.

    Args:
        repo_root: Repository root directory.
        ref: Git ref or SHA to read from.
        path: Repository-relative POSIX file path.

    Returns:
        File text if available and decodable, otherwise `None`.
    """
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "show", f"{ref}:{path}"],
        capture_output=True,
        check=False,
    )
    if proc.returncode == 0:
        return proc.stdout.decode("utf-8", errors="replace")

    candidate = repo_root / path
    if candidate.is_file():
        return candidate.read_text(encoding="utf-8", errors="replace")
    return None
