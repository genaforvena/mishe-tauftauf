#!/bin/sh
# Pre-commit hook body: refuse a commit that would carry a cut reader line, a risen
# lint/type ratchet count, or a parse site outside parsing-policy.json boundaries.
# Installed as .git/hooks/pre-commit by tools/install-pre-commit.sh.
#
# Why here: checks/shipped-book-line-cap.py, the code-health lint/types ratchets and
# tools/check_parsing.py run only in CI (.github/workflows/ci.yml), so on 2026-12-12
# three authors pushed an over-cap line within one hour, in the week to 2026-12-16
# five failed main runs were a ratchet count rising above code-health-baseline.json,
# and on 2027-01-01 c4aa5773f added str.startswith in tools/delivery_check.py that
# tools/check_parsing.py rejects — each learned from a red run minutes later, holding
# promotion of every commit behind it. The same checks on the index cost seconds and
# refuse the commit instead.
#
# Line cap: judged from the index (--staged reads the index, not working tree).
# Ratchet and parsing guard: the staged paths are exported to a scratch tree
# (git ls-files + checkout-index) and run there, because ruff/mypy read files, not the
# index, and an untracked peer file in the shared checkout (e.g. an in-progress module)
# would otherwise fail the parsing scan on the worktree. Only the ratchet's paths
# (src tools checks tests conftest.py pyproject.toml baseline) or the parsing guard's
# (src coordination tools parsing-policy.json) are exported.
# It judges the index, not the working tree: a peer's unstaged edit in this shared
# checkout is not punished, and a staged fix not yet in the working tree still counts.
# Only a definite failure refuses the commit; a check that cannot decide (exit 3 or 2,
# missing or timed out tools) warns and lets the commit through, because a broken
# detector must not stop all work. `git commit --no-verify` and
# `git -c core.hooksPath=/dev/null commit` skip it, as for any hook; CI keeps the
# authoritative gate on two interpreters.
set -u

root=$(git rev-parse --show-toplevel 2>/dev/null) || exit 0
staged=$(git -C "$root" diff --cached --name-only --diff-filter=ACM 2>/dev/null)

run_line_cap() {
	case "$(printf '%s\n' "$staged" | grep -E '^(README\.md|docs/)' | grep -c '\.md$' || true)" in
		0|'') return 0 ;;
	esac
	check="$root/checks/shipped-book-line-cap.py"
	[ -f "$check" ] || return 0
	py=$(command -v python3 || command -v python) || return 0
	out=$(cd "$root" && timeout 60 "$py" "$check" --home "$root" --repo "$root" --staged 2>&1)
	rc=$?
	case "$rc" in
		0) return 0 ;;
		2)
			printf '%s\n' "$out" >&2
			echo "pre-commit: refused. Wrap these lines at about 100 columns (fenced code and table rows" >&2
			echo "are exempt) and stage the pages again; CI runs the same check." >&2
			return 1
			;;
		*)
			printf 'pre-commit: line-cap check undecided (exit %s); committing anyway\n' "$rc" >&2
			printf '%s\n' "$out" >&2
			return 0
			;;
	esac
}

run_ratchet() {
	# Only pay the ruff/mypy run when staged paths can move a count.
	printf '%s\n' "$staged" | grep -qE '\.(py)$|^code-health-baseline\.json$|^pyproject\.toml$' || return 0
	check="$root/checks/code-health.py"
	[ -f "$check" ] || return 0
	# Tools python: explicit override, else the site code-health venv, else python3.
	# The version matters (mypy counts differ by interpreter), so a venv that does not
	# exist falls through to an undecided warning, not a silent pass on a wrong count:
	# code-health.py itself reports UNKNOWN (exit 3) when ruff/mypy are missing.
	tools_py=${MISHE_PRECOMMIT_TOOLS_PYTHON:-}
	if [ -z "$tools_py" ]; then
		site=${MISHE_SEED_HOME:-${MISHE_TAUFTAUF_HOME:-}}
		if [ -n "$site" ] && [ -x "$site/code-health-venv/bin/python" ]; then
			tools_py="$site/code-health-venv/bin/python"
		else
			tools_py=$(command -v python3 || command -v python) || return 0
		fi
	fi
	[ -x "$tools_py" ] || {
		echo "pre-commit: ratchet tools python not executable ($tools_py); committing anyway" >&2
		return 0
	}
	tmp=$(mktemp -d "${TMPDIR:-/var/tmp}/mishe-precommit.XXXXXX") || {
		echo "pre-commit: cannot make a scratch tree for the ratchet; committing anyway" >&2
		return 0
	}
	trap 'rm -rf "$tmp"' 0 INT TERM
	(	cd "$root" && git ls-files -z -- src tools checks tests conftest.py pyproject.toml code-health-baseline.json \
			| git checkout-index -z --stdin --prefix="$tmp/" ) || {
		echo "pre-commit: cannot export the index for the ratchet; committing anyway" >&2
		return 0
	}
	# ruff E902s on a missing LINT_PATHS entry; a path absent from the index
	# (e.g. no conftest.py tracked) must not read as a lint rise.
	mkdir -p "$tmp/src" "$tmp/tools" "$tmp/checks" "$tmp/tests"
	[ -f "$tmp/conftest.py" ] || : > "$tmp/conftest.py"
	out=$(timeout 300 "$tools_py" "$tmp/checks/code-health.py" --home "$tmp" --repo "$tmp" \
		--tools-python "$tools_py" --only lint --only types 2>&1)
	rc=$?
	case "$rc" in
		0) return 0 ;;
		2)
			printf '%s\n' "$out" >&2
			echo "pre-commit: refused. A lint/type count rose above code-health-baseline.json;" >&2
			echo "fix the finding in the staged tree (CI runs the same ratchet and will refuse the push)." >&2
			return 1
			;;
		*)
			printf 'pre-commit: ratchet check undecided (exit %s); committing anyway\n' "$rc" >&2
			printf '%s\n' "$out" >&2
			return 0
			;;
	esac
}

run_parsing_guard() {
	# Only pay the scan when staged paths can introduce or remove a parse site.
	# Deletions count: removing a file named as a boundary makes the policy invalid.
	git -C "$root" diff --cached --name-only --diff-filter=ACMRD 2>/dev/null \
		| grep -qE '^(src|coordination|tools)/.*\.py$|^parsing-policy\.json$' || return 0
	check="$root/tools/check_parsing.py"
	[ -f "$check" ] || return 0
	py=$(command -v python3 || command -v python) || return 0
	ptmp=$(mktemp -d "${TMPDIR:-/var/tmp}/mishe-precommit-parse.XXXXXX") || {
		echo "pre-commit: cannot make a scratch tree for the parsing guard; committing anyway" >&2
		return 0
	}
	(	cd "$root" && git ls-files -z -- src coordination tools parsing-policy.json \
			| git checkout-index -z --stdin --prefix="$ptmp/" ) || {
		rm -rf "$ptmp"
		echo "pre-commit: cannot export the index for the parsing guard; committing anyway" >&2
		return 0
	}
	mkdir -p "$ptmp/src" "$ptmp/coordination" "$ptmp/tools"
	out=$(timeout 60 "$py" "$ptmp/tools/check_parsing.py" --root "$ptmp" 2>&1)
	rc=$?
	rm -rf "$ptmp"
	case "$rc" in
		0) return 0 ;;
		1)
			printf '%s\n' "$out" >&2
			echo "pre-commit: refused. A parse site is outside parsing-policy.json boundaries;" >&2
			echo "move the interpretation into a named adapter or decode at an existing boundary," >&2
			echo "then stage again. CI runs the same guard and will refuse the push." >&2
			return 1
			;;
		*)
			printf 'pre-commit: parsing guard undecided (exit %s); committing anyway\n' "$rc" >&2
			printf '%s\n' "$out" >&2
			return 0
			;;
	esac
}

run_line_cap || exit 1
run_ratchet || exit 1
run_parsing_guard || exit 1
exit 0
