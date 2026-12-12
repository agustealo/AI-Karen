#!/bin/sh
# Real APT/dpkg transaction against an inert fixture in a separate temp root.
# Run only on an isolated CI builder or an explicitly disposable test host.
set -eu
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
here="$(cd "$(dirname "$0")" && pwd -P)"
. "$here/local_apt.sh"
test "$(id -u)" -eq 0
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
chmod 755 "$work"
mkdir -p "$work/root/var/lib/dpkg" "$work/conf" "$work/log" \
    "$work/tree/DEBIAN" "$work/tree/usr/share/kws-fixture" "$work/apt"
: > "$work/root/var/lib/dpkg/status"
arch="$(dpkg --print-architecture)"
make_deb() {
    printf 'Package: kws-fixture\nVersion: 1:%s\nArchitecture: %s\nMaintainer: Fixture <fixture@example.invalid>\nDescription: inert isolated fixture\n' "$1" "$arch" > "$work/tree/DEBIAN/control"
    printf '%s\n' "$1" > "$work/tree/usr/share/kws-fixture/data"
    dpkg-deb --build --root-owner-group "$work/tree" "$work/kws-fixture_1%3a$1""_$arch.deb"
}
make_deb 1
make_deb 2
sha256sum /var/lib/dpkg/status > "$work/host-before"
cat > "$work/apt.conf" <<CONF
Dir::Etc::parts "$work/conf";
Dir::Etc::main "/dev/null";
Dir::State "$work";
Dir::State::status "$work/root/var/lib/dpkg/status";
Dir::Cache "$work/apt";
Dir::Log "$work/log";
DPkg::Options { "--root=$work/root"; "--admindir=$work/root/var/lib/dpkg"; };
CONF
export APT_CONFIG="$work/apt.conf"
init_local_apt "$work/apt"
local_apt "$work/apt" -y install "$work/kws-fixture_1%3a1_$arch.deb"
local_apt "$work/apt" --simulate install "$work/kws-fixture_1%3a2_$arch.deb" > "$work/plan"
grep -F 'Inst kws-fixture [1:1] (1:2 ' "$work/plan"
local_apt "$work/apt" -y install "$work/kws-fixture_1%3a2_$arch.deb"
test "$(dpkg-query --admindir="$work/root/var/lib/dpkg" -W -f='${Version}' kws-fixture)" = 1:2
test "$(cat "$work/root/usr/share/kws-fixture/data")" = 2
sha256sum -c "$work/host-before"
test ! -e /usr/share/kws-fixture/data
printf 'offline_local_apt_fixture_upgrade_verified\n'
