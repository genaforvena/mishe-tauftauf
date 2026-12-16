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
