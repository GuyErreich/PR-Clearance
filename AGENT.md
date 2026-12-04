# Workspace Agent Notes

This repository contains the `pr-clearance` Python package, CLI, and composite GitHub Action.

## Validate

- Base branch for branch/PR diffs: `dev` (feature work). Staging tracks `staging`; production tracks `main`.
- Install / sync: `uv sync --frozen --group dev` (or `task install`) — must succeed.
- Lint: `uv run ruff check .` (or `task lint`) — 0 errors required.
- Format: `uv run ruff format --check .` (or `task format-check`) — must succeed.
- Types: `uv run ty check` (or `task type-check`) — must succeed.
- Tests: `uv run pytest` (or `task test`) — must succeed.
- Dependency audit: `uv audit --frozen` (or `task audit`) — must succeed.
- Dependency licenses: `task license-deps` — must succeed (MIT, BSD, Apache-2.0, ISC, PSF, MPL-2.0 only).
- License headers: `task license-check` — must succeed (`Copyright (c) 2026 Guy Erreich` / `SPDX-License-Identifier: MIT`).
- Workflows: `actionlint -color` (or `task actionlint`) — must succeed.
- Secrets: Gitleaks in CI (`secret-scan.yml`); locally `pre-commit run gitleaks --all-files`.

Run the Validate suite before commit, push, or PR milestones and record raw shell exit codes.

## Branch Model

- `feature/*` -> PR into `dev` (`-dev` pre-releases via Auto Semver)
- `dev` -> `staging` (auto-promoted `-rc` pre-releases)
- `staging` -> `main` (manual promotion via `promote.yml`; production tags update floating major tag `v0` / `v1`)
