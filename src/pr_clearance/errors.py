# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Semantic exceptions for pr-clearance."""

__all__ = [
    "ConfigLoadError",
    "DiffError",
    "GitHubSyncError",
    "PRClearanceError",
]


class PRClearanceError(Exception):
    """Base error raised by pr-clearance operations."""


class ConfigLoadError(PRClearanceError):
    """Raised when a clearance configuration file cannot be read or validated."""


class DiffError(PRClearanceError):
    """Raised when git diff inspection fails."""


class GitHubSyncError(PRClearanceError):
    """Raised when communicating with the GitHub API fails unexpectedly."""
