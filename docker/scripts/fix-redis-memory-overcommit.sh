#!/bin/bash
#
# Fix Redis's "WARNING Memory overcommit must be enabled!" host setting.
#
# Redis forks for every BGSAVE (docker/redis.conf enables three save rules) and
# relies on the kernel letting the child's copy-on-write pages be overcommitted.
# With vm.overcommit_memory=0 the heuristic commit check can refuse the fork, so
# background saves silently fail. Redis recommends vm.overcommit_memory=1.
#
# Usage: sudo bash docker/scripts/fix-redis-memory-overcommit.sh
#
# Idempotent and safe to re-run. Persists via /etc/sysctl.d/ (not /etc/sysctl.conf:
# on Debian/Ubuntu that file is only applied at boot if the vendor
# /etc/sysctl.d/99-sysctl.conf -> /etc/sysctl.conf symlink exists, and it often
# does not, which is exactly how this setting silently disappears after a reboot).

set -euo pipefail

SYSCTL_FILE="/etc/sysctl.d/99-redis-overcommit.conf"
KEY="vm.overcommit_memory"
WANT="1"

if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: this script must run as root (it changes a kernel parameter)." >&2
    echo "Re-run as: sudo bash $0" >&2
    exit 1
fi

CURRENT=$(cat "/proc/sys/$KEY" 2>/dev/null || echo "unknown")
echo "Current $KEY = $CURRENT"

if [ "$CURRENT" != "$WANT" ]; then
    echo "Setting $KEY = $WANT ..."
    if command -v sysctl >/dev/null 2>&1; then
        sysctl -w "$KEY=$WANT" >/dev/null
    else
        # No sysctl binary: write the proc node directly (root shell, so the
        # redirect itself is privileged - never "sudo echo 1 > /proc/...").
        echo "$WANT" > "/proc/sys/$KEY"
    fi
fi

echo "Persisting to $SYSCTL_FILE ..."
printf '# Redis BGSAVE fork overcommit (see docker/scripts/fix-redis-memory-overcommit.sh)\n%s = %s\n' "$KEY" "$WANT" > "$SYSCTL_FILE"
chmod 0644 "$SYSCTL_FILE"

# Drop a contradictory legacy /etc/sysctl.conf line if one exists, so the two
# files can never disagree at boot.
if grep -qE "^[[:space:]]*$KEY" /etc/sysctl.conf 2>/dev/null; then
    echo "Removing superseded $KEY line from /etc/sysctl.conf ..."
    sed -i "/^[[:space:]]*${KEY//./\\.}/d" /etc/sysctl.conf
fi

NEW=$(cat "/proc/sys/$KEY")
echo "New $KEY = $NEW"

if [ "$NEW" != "$WANT" ]; then
    echo "WARNING: $KEY did not take effect (still $NEW)." >&2
    exit 1
fi

echo "SUCCESS: $KEY = $WANT (live now and persisted for future boots)."
echo "Redis only reads this at startup for its warning; no restart is required."
