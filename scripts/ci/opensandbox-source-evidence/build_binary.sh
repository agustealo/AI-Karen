#!/usr/bin/env bash
# Run ordinary Debian binary packaging using the exact preflighted image.
# No host mounts, privileges, network or candidate package installation.
set -euo pipefail
image="${1:?builder image ID}"
arch="${2:?native architecture}"
version="${3:?candidate version}"
output="${4:?build evidence directory}"
here="$(cd "$(dirname "$0")" && pwd)"
[[ "$image" =~ ^sha256:[0-9a-f]{64}$ ]]
[[ "$version" =~ ^[0-9][0-9A-Za-z.+~-]+$ ]]
test "$(docker image inspect --format '{{.Id}}' "$image")" = "$image"
test "$(docker image inspect --format '{{.Architecture}}' "$image")" = "$arch"
mkdir -p "$output"
printf '%s\n' "$image" > "$output/builder-image-id.txt"
cid="$(docker create --network none --cap-drop ALL --security-opt no-new-privileges \
    --user 65534:65534 --env HOME=/tmp/kws-home --env LC_ALL=C.UTF-8 \
    --env DEB_BUILD_OPTIONS=parallel=2 --env DEB_BUILD_PROFILES= \
    --entrypoint /bin/sh "$image" -eu -c '
    test "$(dpkg --print-architecture)" = "$1"
    unset GITLAB_CI
    umask 022
    mkdir -p "$HOME" /tmp/kws-build
    cd /source
    sha256sum -c SHA256SUMS
    dpkg-source --no-check -x "util-linux_$2.dsc" /tmp/kws-build/source
    cd /tmp/kws-build/source
    test "$(dpkg-parsechangelog -SVersion)" = "$2"
    dpkg-checkbuilddeps
    test "$(dpkg-parsechangelog -SSource)" = util-linux
    printf "native_debian_binary_build_started\n"
    dpkg-buildpackage -us -uc -b
    cd /tmp/kws-build
    mkdir evidence
    for file in ./*.deb ./*.udeb ./*.buildinfo ./*.changes; do
        if [ -f "$file" ]; then
            mv "$file" evidence/
        fi
    done
    printf "native_debian_binary_build_completed\n"
' build "$arch" "$version")"
trap 'docker rm -f "$cid" >/dev/null' EXIT
# Timeout or packaging/test failure is a failed gate. Preserve logs even then.
timeout --kill-after=20s 55m docker start -a "$cid" 2>&1 | tee "$output/build.log"
test "$(docker inspect --format '{{.State.ExitCode}}' "$cid")" = 0
grep -qx native_debian_binary_build_completed "$output/build.log"
# Linux Debian rules call dh_auto_test with fatal failures; require evidence it ran.
grep -Eq 'dh_auto_test --max-parallel=1' "$output/build.log"
mkdir "$output/packages"
docker cp "$cid:/tmp/kws-build/evidence/." "$output/packages/"
python "$here/verify_binaries.py" "$output/packages" "$here/backport_plan.json" "$arch" \
    > "$output/binary-manifest.json"
printf 'native_debian_binary_inventory_verified\n'
