#!/bin/sh
# Install tools/pre-commit.sh as this checkout's pre-commit hook (symlink).
# Refuses to replace a pre-commit hook it did not install. The retired
# tools/pre-commit-line-cap.sh name is accepted as ours so an existing install
# migrates by re-running this script.
set -eu

root=$(git rev-parse --show-toplevel)
src="$root/tools/pre-commit.sh"
old_src="$root/tools/pre-commit-line-cap.sh"
dst="$(git rev-parse --git-path hooks)/pre-commit"
case "$dst" in /*) ;; *) dst="$root/$dst" ;; esac

[ -x "$src" ] || chmod +x "$src"

if [ -e "$dst" ] || [ -L "$dst" ]; then
	target="$(readlink -f "$dst" 2>/dev/null || true)"
	if [ "$target" != "$(readlink -f "$src")" ] && [ "$target" != "$(readlink -f "$old_src")" ]; then
		echo "refusing: $dst exists and is not this hook" >&2
		exit 1
	fi
else
	mkdir -p "$(dirname "$dst")"
fi

ln -sfn "$src" "$dst"
echo "installed: $dst -> $src"

# Also install the amend guard (prepare-commit-msg): refuse amending a commit that
# is already on origin/main, which diverges local main from origin after the
# post-commit push hook publishes it.
guard_src="$root/tools/prepare-commit-msg-amend-guard.sh"
guard_dst="$(git rev-parse --git-path hooks)/prepare-commit-msg"
case "$guard_dst" in /*) ;; *) guard_dst="$root/$guard_dst" ;; esac
[ -x "$guard_src" ] || chmod +x "$guard_src"
if [ -e "$guard_dst" ] || [ -L "$guard_dst" ]; then
	if [ "$(readlink -f "$guard_dst" 2>/dev/null || true)" != "$(readlink -f "$guard_src")" ]; then
		echo "refusing: $guard_dst exists and is not this hook" >&2
		exit 1
	fi
else
	mkdir -p "$(dirname "$guard_dst")"
fi
ln -sfn "$guard_src" "$guard_dst"
echo "installed: $guard_dst -> $guard_src"
