#!/bin/sh
# Install this repository's git hooks and close the "new branch tracks main" trap.
#
# Run once per clone:  sh scripts/git/install-hooks.sh
#
# Idempotent and repo-local (never touches your global git config):
#   core.hooksPath=.githooks          -> .githooks/pre-push refuses pushes to main
#   branch.autoSetupMerge=false       -> `git switch -c x origin/main` no longer
#                                        makes origin/main the new branch's upstream,
#                                        so a GUI push targets origin/x, not main
set -eu

root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"

if [ ! -f .githooks/pre-push ]; then
    echo "install-hooks: .githooks/pre-push is missing; are you in the repository root?" >&2
    exit 1
fi

chmod +x .githooks/pre-push
git config core.hooksPath .githooks
git config branch.autoSetupMerge false

echo "core.hooksPath            = $(git config --get core.hooksPath)"
echo "branch.autoSetupMerge     = $(git config --get branch.autoSetupMerge)"
echo "hooks present             = $(ls .githooks | tr '\n' ' ')"
echo
echo "Now: new branches do not inherit main as their upstream, and any local push"
echo "that would update refs/heads/main is refused before it reaches the remote."
