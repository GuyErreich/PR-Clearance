# PR-Clearance

Measure pull-request review cost in points and propose deterministic stacked-PR split plans before a PR grows past review capacity.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)

## CLI Usage

Run directly against your local branch with [`uvx`](https://docs.astral.sh/uv/guides/tools/) (no PyPI install required yet):

```bash
uvx --from git+https://github.com/GuyErreich/PR-Clearance@v0 pr-clearance score --base dev --format markdown
```

For machine-readable JSON (used by automation and agent skills):

```bash
uvx --from git+https://github.com/GuyErreich/PR-Clearance@v0 pr-clearance score --base dev --format json
```

Useful flags:

- `--base <ref>`: Base branch or commit SHA to diff against (required).
- `--head <ref>`: Head ref to compare (default: `HEAD`).
- `--format json|markdown`: Output format (default: `markdown`).
- `--config <path>`: Path to YAML config (default: `.github/pr-clearance.yml`).
- `--budget <points>`: Override the default `1500` point review budget.
- `--label-prefix <prefix>`: Override the default `clearance` label prefix.
- `--fail-on-split`: Exit `1` when total points exceed the budget.

## Scoring Model

Review cost defaults to a **1500-point budget**:

| Element | Rule |
|---|---|
| Deleted file | Flat **5 pts** regardless of size |
| Pure rename / move | Flat **1 pt** |
| Binary file | Flat **5 pts** |
| Generated, lock, or vendored file | **0 pts** (listed separately) |
| One-liner hunk (`<= 2` changed lines) | **2 pts** |
| Any other hunk | `added + 0.5 * removed` |
| Touched file context switch | **+5 pts** per non-flat file |
| Test files | **0.75x** multiplier |

Default generated globs: `*.lock`, `package-lock.json`, `uv.lock`, `dist/**`, `**/dist/**`, `*.min.*`, `*.snap`, `*.snapshot`, `__snapshots__/**`, `**/__snapshots__/**`, `snapshots/**`, `**/snapshots/**`.

Tiers and labels:

- `clearance/easy`: `<= 400` pts
- `clearance/moderate`: `401 – 1000` pts
- `clearance/heavy`: `1001 – 1500` pts
- `clearance/split`: `> 1500` pts (triggers deterministic split planning)

### Deterministic Split Planner

When a diff exceeds budget, `pr-clearance` builds an ordered stack plan without model calls:

1. Peels cheap layers first: **deletions** only, then **pure renames/moves**.
2. Groups each remaining source file with its matched tests (e.g. `test_x.py`, `x.test.ts`, `x_test.go`) and package directory into atomic **units**.
3. Scans Python and TS/JS relative imports via regex to order foundations before consumers.
4. Bin-packs ordered units into layers up to `1500` points without splitting any unit.
5. Sets `needs_logic_split` when a single unit exceeds budget or an import cycle exists.
6. Emits the suggested `gh stack init --base <base> <b1> <b2> ...` command.

## Configuration

Optional configuration lives in `.github/pr-clearance.yml`:

```yaml
budget: 1500
label_prefix: clearance

tiers:
  easy: 400
  moderate: 1000

weights:
  deleted_file: 5.0
  rename_file: 1.0
  binary_file: 5.0
  generated_file: 0.0
  touched_file: 5.0
  one_liner_hunk: 2.0
  one_liner_max_lines: 2
  added_line: 1.0
  removed_line: 0.5
  test_multiplier: 0.75
```

## GitHub Action Usage

Pin the floating major tag `@v0` (moves to `@v1` at `1.0.0`) and pass `fetch-depth: 0` so git can compute `base.sha...head.sha`:

```yaml
name: PR Clearance

on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]

concurrency:
  group: pr-clearance-${{ github.event.pull_request.number }}
  cancel-in-progress: true

permissions:
  contents: read
  pull-requests: write
  issues: write

jobs:
  clearance:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout repository
        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7
        with:
          fetch-depth: 0

      - name: Run PR Clearance
        uses: GuyErreich/PR-Clearance@v0
        with:
          github-token: ${{ secrets.GITHUB_TOKEN }}
```

### Action Inputs

| Input | Default | Description |
|---|---|---|
| `github-token` | `${{ github.token }}` | Token for updating the sticky PR comment and `clearance/*` labels. |
| `config-path` | `.github/pr-clearance.yml` | Path to YAML configuration file. |
| `budget` | `""` | Override review point budget. |
| `label-prefix` | `""` | Override label prefix (default `clearance`). |
| `fail-on-split` | `"false"` | Fail the step when total points exceed budget. |
| `comment` | `"true"` | Create/update the single `<!-- pr-clearance:v1 -->` PR comment. |

### Fork PRs and Security (`pull_request` vs `pull_request_target`)

Always trigger this Action on `pull_request` — **never** `pull_request_target` with untrusted fork checkouts. On `pull_request`, GitHub issues a read-only `GITHUB_TOKEN` to fork PRs, which prevents fork code from mutating repository labels or secrets. PR Clearance detects fork PRs (and `401`/`403` token denials), writes the score breakdown to the workflow job summary, logs a warning, and skips PR comment/label mutations cleanly.

## License

[MIT](LICENSE)
