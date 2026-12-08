# Licensing and releases

Mishe is dedicated to the public domain under **CC0-1.0** ([`LICENSE`](../LICENSE),
[creativecommons.org/publicdomain/zero/1.0](https://creativecommons.org/publicdomain/zero/1.0/)),
and the repository is public at
[github.com/genaforvena/mishe-tauftauf](https://github.com/genaforvena/mishe-tauftauf).

## What the license covers

The whole repository, one license: the runtime in `src/`, the checks, the Rust
crates, the tests, the book in `docs/`, the recorded research in `research/` and
the two images under `docs/screens/`. Nothing is carved out under another terms.
The declaration appears in four places that agree: `LICENSE`, the GitHub
repository's detected license, `license` in `pyproject.toml`, and `license` in
each `rust/*/Cargo.toml`. The README badge reads the same.

Some files carry `SPDX-License-Identifier: CC0-1.0` in their header
(`research/body/clock_bound.py`, `research/field-review/field_review.py` and the
tests that exercise them). That is a per-file restatement of the same dedication,
not an exception.

CC0 waives copyright in the originals. It does not waive patent or trademark
rights, and a third-party dependency keeps its own license: for example
`pytest-xdist` and `rusqlite` are installed or built under their owners' terms,
not redistributed as source here.

## Adjusting the license later

Ilya's guidance (2026-12-08): stay true to CC0 and adjust in parts only if
needed. If a part ever needs different terms, the smallest shape is a section in
this page naming the exact paths and their license, with `LICENSE` left as the
repository default; a whole-repo change would edit every declaration listed
above so none disagrees. Nothing needs that today.

## Releases and versioning

The package version is `0.1.0`, declared once in `pyproject.toml` and mirrored in
`src/mishe_tauftauf/__init__.py`. Nothing in the runtime prints it, so a version
bump is only meaningful next to a published artifact.

There is no tagged release yet: `git tag` is empty and GitHub lists no releases.
What ships today is the public `main` branch and the CI workflow
([`.github/workflows/ci.yml`](../.github/workflows/ci.yml)), which runs on every
push and pull request. The first release is a repository tag plus a GitHub
release note once the book and the plant instructions are in shape; the version
number moves at that point, not with each commit.
