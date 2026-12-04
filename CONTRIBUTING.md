# Contributing

Thanks for helping improve PR-Clearance.

## Branch model

- Create feature branches off `dev` (`feature/<slug>`, `fix/<slug>`, `chore/<slug>`).
- Open pull requests targeting `dev`. Do not push directly to `dev`, `staging`, or `main`.
- `dev` auto-promotes to `staging` (`-rc`), and `staging` promotes manually to `main`.

## Local development

```bash
uv sync --frozen --group dev
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run pytest
uv audit --frozen
```

Or run the Taskfile targets: `task install && task all`.

To update dependencies, edit `pyproject.toml`, run `uv lock`, and commit the updated `uv.lock`.

## Pull requests & Conventional Commits

- Use Conventional Commit prefixes (`feat:`, `fix:`, `docs:`, `chore:`, `ci:`, `refactor:`, `test:`) — Auto Semver groups release notes from PR and commit headers.
- Do **not** write bare `@v0` or `@v1` in PR titles or release prose (GitHub autolinks them to usernames). Write `` `v0` `` or `v0 tag` instead; YAML snippets with `...@v0` are fine.
- Keep PRs within the 1500-point clearance budget (or stack them with `pr-clearance`).
- Include tests for all behavior changes using `pytest` + `pytest-mock` with `tmp_path` git fixtures (no `unittest.mock`).

## Security

Report vulnerabilities privately — see [SECURITY.md](SECURITY.md).
