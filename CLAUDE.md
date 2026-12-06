# deck2video: working rules

- **Run `scripts/check` before every push and every PR, and fix what it reports.** It runs ruff
  (lint and format), mypy and the full pytest suite, the same checks CI used to run on each PR. CI
  no longer builds pull requests (only pushes to `main`, a cheap safety net), so a failure found
  there costs action minutes and extra turns. `scripts/check --fast` skips the browser tests for
  quick iterations; the full run is still required before the PR.
- `scripts/install-hooks` makes a pre-push hook run it automatically. Do not bypass it with
  `--no-verify`.
- If `uv` or Chromium is missing, say so and stop; do not open the PR on unchecked code.
- Format with `uv run ruff format .` rather than by hand.
