#!/bin/sh
# Pre-commit hook body: refuse a commit whose staged reader pages carry a prose line the
# reader view cuts. Installed as .git/hooks/pre-commit by tools/install-pre-commit-line-cap.sh.
#
# Why here: checks/shipped-book-line-cap.py runs only in CI (.github/workflows/ci.yml), so on
# 2026-12-12 three authors pushed an over-cap line in docs/outer-windows.md within one hour and
# each learned from a failed main run, which cancelled the sibling job and delayed every later
# push. The same check on the index (--staged) costs milliseconds and refuses the commit.
#
# It judges the index, not the working tree: a long line already wrapped but not re-added is
# still refused, and a peer's unstaged edit in this shared checkout is not. Only exit 2 (a cut
# line) refuses the commit; a check that cannot decide (exit 3, e.g. git missing) warns and
# lets the commit through, because a broken detector must not stop all work. `git commit
# --no-verify` and `git -c core.hooksPath=/dev/null commit` skip it, as for any hook; CI keeps
# the authoritative gate.
set -u

root=$(git rev-parse --show-toplevel 2>/dev/null) || exit 0
check="$root/checks/shipped-book-line-cap.py"
[ -f "$check" ] || exit 0

staged=$(git -C "$root" diff --cached --name-only --diff-filter=ACM -- README.md docs 2>/dev/null \
	| grep -c '\.md$' || true)
[ "${staged:-0}" -gt 0 ] || exit 0

py=$(command -v python3 || command -v python) || exit 0
out=$(cd "$root" && timeout 60 "$py" "$check" --home "$root" --repo "$root" --staged 2>&1)
rc=$?
case "$rc" in
	0) exit 0 ;;
	2)
		printf '%s\n' "$out" >&2
		echo "pre-commit: refused. Wrap these lines at about 100 columns (fenced code and table rows" >&2
		echo "are exempt) and stage the pages again; CI runs the same check." >&2
		exit 1
		;;
	*)
		printf 'pre-commit: line-cap check undecided (exit %s); committing anyway\n' "$rc" >&2
		printf '%s\n' "$out" >&2
		exit 0
		;;
esac
