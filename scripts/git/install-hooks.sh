#!/bin/sh
# Install this repository's git hooks and close the "new branch tracks main" trap.
#
# Run once per clone:  sh scripts/git/install-hooks.sh
#
# Idempotent and repo-local (never touches your global git config):
#   core.hooksPath=scripts/git/hooks   -> hooks/pre-push refuses pushes to main
#   branch.autoSetupMerge=false        -> `git switch -c x origin/main` no longer
#                                        makes origin/main the new branch's upstream,
#                                        so a GUI push targets origin/x, not main
#
# The hooks live under scripts/ rather than a top-level .githooks/ because
# tests/architecture/test_repository_root_contract.py only admits owned root
# entries, and scripts/ is the existing owner for repository tooling.
set -eu

root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"

HOOKS_DIR=scripts/git/hooks

if [ ! -f "$HOOKS_DIR/pre-push" ]; then
    echo "install-hooks: $HOOKS_DIR/pre-push is missing; are you in the repository root?" >&2
    exit 1
fi

chmod +x "$HOOKS_DIR/pre-push"
git config core.hooksPath "$HOOKS_DIR"
git config branch.autoSetupMerge false

echo "core.hooksPath            = $(git config --get core.hooksPath)"
echo "branch.autoSetupMerge     = $(git config --get branch.autoSetupMerge)"
echo "hooks present             = $(ls "$HOOKS_DIR" | tr '\n' ' ')"
echo
echo "Now: new branches do not inherit main as their upstream, and any local push"
echo "that would update refs/heads/main is refused before it reaches the remote."
