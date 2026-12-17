# Code health

Three duties watch the source: `code-health-lint` (ruff's pyflakes and syntax rules),
`code-health-types` (mypy over `src/`) and `code-health-coverage` (line coverage of `src/`,
measured weekly by running the suite under coverage.py). Each is a ratchet against
`code-health-baseline.json`: lint and type counts above their baseline are RED,
below it AMBER until someone lowers the baseline; coverage more than 0.5 points
below its baseline is RED, and more than 1 point above it is AMBER until someone
raises the baseline. A missing tool or stale report is UNKNOWN, never green.
The steward resolves them. CI runs the same script on one interpreter (Python 3.12),
because mypy's count depends on the version; the test suite itself runs on both
Python 3.10 and 3.12.
The coverage checker reports UNKNOWN if the report is unreadable or its total
does not give a finite percentage from 0 to 100. Run the lint facet before
committing Python edits, or let the `pre-commit` hook do it: it runs the lint and
type ratchets against the staged index and refuses a commit whose count rises
above the baseline (see [Delivery](wall-coordination.md)); one new finding fails
CI and holds promotion of every commit behind it, not only the change that
introduced it.
The hourly lint and type producers pass `--committed`, so they judge a
`git archive HEAD` export, not the shared working tree: a peer's half-edited
file no longer pins the signal RED for up to an hour (2026-12-16 05:28Z,
F821 0->2 from uncommitted edits while HEAD was clean). The weekly coverage
producer keeps judging the working tree; `--committed` with coverage or
`--write-baseline` is UNKNOWN. Lower a baseline from a clean tree without it.
The weekly producer runs from the live release. Its pytest subprocess imports
from the measured checkout's `src/` so the tests and imports use the same tree.

Tests that measure host-wide process discovery must pin that input in every
process that performs the discovery. Monkeypatching the pytest process does not
reach a subprocess running the real check. Drive that subprocess through a small
loader that replaces the discovery function before calling `main`.

Set `site` to the absolute path of your site home. From the repository root, create
the tool environment with the same Python version and tool versions as CI.

```sh
python3.12 -m venv "$site/code-health-venv"
"$site/code-health-venv/bin/pip" install ruff==0.17.6 mypy==2.4.1 coverage==7.17.5 pytest pytest-xdist
python3 checks/code-health.py --home "$site" --repo . --only lint
```

After fixing a finding, add `--write-baseline` to record the improved baseline:
it lowers a lint or type count and raises coverage, and refuses a worse value.
