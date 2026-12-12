#!/bin/sh
# Lab image build only: package-manager-supported removal of one verified package.
set -eu
export LC_ALL=C
export DEBIAN_FRONTEND=noninteractive
# Accept only the reviewed action. Test mode reads a plan on stdin and never
# queries packages, invokes APT or mutates anything.
validate_plan() {
    awk '
        $1 == "Remv" { count++; if ($2 != "mount") bad=1 }
        $1 == "Inst" || $1 == "Conf" || $1 == "Purg" { bad=1 }
        END { exit !(count == 1 && !bad) }
    '
}
case "$#" in
    0) ;;
    1) test "$1" = --validate-plan; validate_plan; exit ;;
    *) exit 2 ;;
esac
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
installed_packages() {
    dpkg-query -W -f='${db:Status-Status}\t${binary:Package}\t${Version}\n' > "$work/status"
    awk -F '\t' '$1 == "installed" { print $2 "\t" $3 }' "$work/status" > "$work/installed"
    sort "$work/installed"
}
# Recheck actual build-stage state. Never override essential/protected policy.
state="$(dpkg-query -W -f='${db:Status-Status}\t${Essential}\t${Protected}\t${Version}' mount)"
expected="$(printf 'installed\tno\tno\t2.41.5-0+deb13u1')"
test "$state" = "$expected"
installed_packages > "$work/before"
awk -F '\t' '$1 != "mount"' "$work/before" > "$work/expected"
apt-get --simulate --no-auto-remove --no-download remove mount > "$work/plan"
cat "$work/plan"
validate_plan < "$work/plan"
apt-get -y --no-auto-remove --no-download remove mount
installed_packages > "$work/after"
# Reject additional removals, upgrades, installations or package-version changes.
cmp "$work/expected" "$work/after"
apt-get check
for name in mount umount; do
    if command -v "$name" >/dev/null 2>&1; then
        printf 'unexpected executable after removal: %s\n' "$name" >&2
        exit 1
    fi
    for prefix in /bin /sbin /usr/bin /usr/sbin /usr/local/bin /usr/local/sbin; do
        test ! -e "$prefix/$name"
        test ! -L "$prefix/$name"
    done
done
printf 'lab_mount_only_removal_verified\n'
