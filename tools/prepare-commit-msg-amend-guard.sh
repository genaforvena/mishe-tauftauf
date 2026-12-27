#!/bin/sh
# Prepare-commit-msg hook: refuse to amend a commit that is already on origin/main.
#
# Why here: tools/post-commit-push.sh publishes HEAD in the background. If an author
# amends after the push lands (2026-12-27 05:03Z: docs pushed e3ae1ba3 at 05:03:01
# and amended the subject at 05:03:50), local main and origin/main diverge and the
# delivery gate blocks until a mind reconciles the two histories. Git passes the
# amended sha as $3 for `git commit --amend` and for -c/-C. If HEAD is already
# reachable from origin/main, an amend can only rewrite published history, so
# refuse and ask for a new commit instead.
# Skips quietly when the repo has no origin/main ref or the commit is not an amend.
set -u

msg_file=${1:-}
source=${2:-}
sha=${3:-}
# git passes $3 for -c/-C; with --amend -m it passes only source="message",
# so also read the invoking git command line for --amend (Linux /proc).
amend=0
[ -n "$sha" ] && amend=1
if [ "$amend" -eq 0 ] && [ -r "/proc/$PPID/cmdline" ]; then
	case "$(tr '\0' ' ' < "/proc/$PPID/cmdline" 2>/dev/null)" in
		*" --amend"*|*"--amend "*) amend=1 ;;
	esac
fi
[ "$amend" -eq 1 ] || exit 0

root=$(git rev-parse --show-toplevel 2>/dev/null) || exit 0
head=$(git -C "$root" rev-parse HEAD 2>/dev/null) || exit 0
origin=$(git -C "$root" rev-parse -q --verify refs/remotes/origin/main 2>/dev/null) || exit 0

if git -C "$root" merge-base --is-ancestor "$head" "$origin" 2>/dev/null; then
	printf '%s\n' "refusing to amend $(printf '%s' "$head" | cut -c1-8): it is already on origin/main; make a new commit instead (or reconcile the divergence before amending)." >&2
	exit 1
fi
exit 0
