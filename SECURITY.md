# Security Policy

## Supported versions

Security fixes are applied to the latest production release on `main` and reflected on the floating major tag (`v0` prior to `1.0.0`, then `v1`).

| Version | Supported |
|---------|-----------|
| Latest `0.x` / tag `v0` | Yes |
| Older patch releases | Best-effort only |

## Reporting a vulnerability

Please **do not** open a public issue for security reports.

Use GitHub's **private vulnerability reporting**:

1. Open [Security -> Advisories](https://github.com/GuyErreich/PR-Clearance/security/advisories) for this repository.
2. Select **Report a vulnerability**.

Include:

- Affected version, tag, or commit SHA
- Impact and reproduction steps
- Whether you are aware of active exploitation

## Scope

In scope: the `pr-clearance` Python package, CLI, composite GitHub Action (`action.yml`), and repository workflows.

Out of scope: consumer repositories invoking this Action, third-party Actions pinned by SHA, and GitHub platform issues.

## Supply chain & fork PR policy

- Third-party GitHub Actions in this repository are pinned by full commit SHA (except first-party `GuyErreich/Action-Semver-Control@v1`).
- Third-party composite actions that nest tag-pinned dependencies (such as `apache/skywalking-eyes`) run inside digest-pinned Docker containers instead of `uses:`.
- `self-check.yml` and recommended consumer workflows use `pull_request` — never `pull_request_target` — so fork PRs receive a read-only token and cannot access secrets or mutate repository state.
