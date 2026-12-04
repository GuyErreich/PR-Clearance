# Copyright (c) 2026 Guy Erreich
#
# SPDX-License-Identifier: MIT
"""Configuration models and YAML loader for pr-clearance."""

from pathlib import Path
from typing import Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors import ConfigLoadError

__all__ = [
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_GENERATED_GLOBS",
    "ClearanceConfig",
    "TierThresholds",
    "WeightsConfig",
    "load_config",
]

DEFAULT_CONFIG_PATH: Final[Path] = Path(".github/pr-clearance.yml")

DEFAULT_GENERATED_GLOBS: Final[tuple[str, ...]] = (
    "*.lock",
    "package-lock.json",
    "uv.lock",
    "dist/**",
    "**/dist/**",
    "*.min.*",
    "*.snap",
    "*.snapshot",
    "__snapshots__/**",
    "**/__snapshots__/**",
    "snapshots/**",
    "**/snapshots/**",
)


class WeightsConfig(BaseModel):
    """Scoring weights for diff elements."""

    model_config = ConfigDict(extra="forbid")

    deleted_file: float = Field(default=5.0, ge=0.0)
    rename_file: float = Field(default=1.0, ge=0.0)
    binary_file: float = Field(default=5.0, ge=0.0)
    generated_file: float = Field(default=0.0, ge=0.0)
    touched_file: float = Field(default=5.0, ge=0.0)
    one_liner_hunk: float = Field(default=2.0, ge=0.0)
    one_liner_max_lines: int = Field(default=2, ge=1)
    added_line: float = Field(default=1.0, ge=0.0)
    removed_line: float = Field(default=0.5, ge=0.0)
    test_multiplier: float = Field(default=0.75, ge=0.0)


class TierThresholds(BaseModel):
    """Upper-bound point thresholds for clearance tiers."""

    model_config = ConfigDict(extra="forbid")

    easy: float = Field(default=400.0, gt=0.0)
    moderate: float = Field(default=1000.0, gt=0.0)
    heavy: float | None = Field(default=None, gt=0.0)


class ClearanceConfig(BaseModel):
    """Top-level configuration loaded from `.github/pr-clearance.yml`."""

    model_config = ConfigDict(extra="forbid")

    budget: float = Field(default=1500.0, gt=0.0)
    label_prefix: str = Field(default="clearance", min_length=1)
    weights: WeightsConfig = Field(default_factory=WeightsConfig)
    tiers: TierThresholds = Field(default_factory=TierThresholds)
    generated_globs: list[str] = Field(default_factory=lambda: list(DEFAULT_GENERATED_GLOBS))
    test_globs: list[str] = Field(default_factory=list)

    @property
    def heavy_threshold(self) -> float:
        """Return the upper bound for the heavy tier."""
        return self.tiers.heavy if self.tiers.heavy is not None else self.budget


def load_config(
    *,
    config_path: Path | None = None,
    repo_root: Path | None = None,
    budget_override: float | None = None,
    label_prefix_override: str | None = None,
) -> ClearanceConfig:
    """Load and validate configuration from YAML with optional CLI overrides.

    Args:
        config_path: Explicit config path. Must exist when passed.
        repo_root: Repository root used to resolve the default config path.
        budget_override: Optional override for the review point budget.
        label_prefix_override: Optional override for the clearance label prefix.

    Returns:
        Validated `ClearanceConfig` instance.

    Raises:
        ConfigLoadError: If an explicit config file is missing, unreadable, or invalid.
    """
    root = repo_root if repo_root is not None else Path.cwd()
    explicit = config_path is not None
    target = config_path if config_path is not None else root / DEFAULT_CONFIG_PATH
    if not target.is_absolute():
        target = root / target

    if not target.exists():
        if explicit:
            raise ConfigLoadError(f"Configuration file not found: {target}")
        config = ClearanceConfig()
    else:
        try:
            raw_text = target.read_text(encoding="utf-8")
            parsed = yaml.safe_load(raw_text)
        except OSError as exc:
            raise ConfigLoadError(f"Failed to read configuration file {target}: {exc}") from exc
        except yaml.YAMLError as exc:
            raise ConfigLoadError(f"Invalid YAML in {target}: {exc}") from exc

        if parsed is None:
            config = ClearanceConfig()
        elif not isinstance(parsed, dict):
            raise ConfigLoadError(f"Expected YAML mapping in {target}, got {type(parsed).__name__}")
        else:
            try:
                config = ClearanceConfig.model_validate(parsed)
            except ValidationError as exc:
                raise ConfigLoadError(f"Invalid configuration in {target}: {exc}") from exc

    updates: dict[str, float | str] = {}
    if budget_override is not None:
        if budget_override <= 0:
            raise ConfigLoadError(f"Budget must be positive, got {budget_override}")
        updates["budget"] = budget_override
    if label_prefix_override is not None:
        stripped = label_prefix_override.strip()
        if not stripped:
            raise ConfigLoadError("Label prefix cannot be empty")
        updates["label_prefix"] = stripped

    if updates:
        config = config.model_copy(update=updates)

    return config
