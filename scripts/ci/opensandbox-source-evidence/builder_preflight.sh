#!/usr/bin/env bash
# Disposable native builder preflight followed by ordinary binary packaging.
# No package publication, runtime installation or host privilege changes.
set -euo pipefail
arch="${1:?native architecture}"
archive="${2:?authenticated source evidence}"
candidate="${3:?replayed source evidence}"
output="${4:?preflight evidence directory}"
here="$(cd "$(dirname "$0")" && pwd)"
case "$arch:$(uname -m)" in
    amd64:x86_64|arm64:aarch64) ;;
    *) printf 'native architecture mismatch\n' >&2; exit 1 ;;
esac
mkdir -p "$output"
context="$(mktemp -d)"
tag="kws-debian-builder-preflight:$arch"
trap 'rm -rf "$context"; docker image rm "$tag" >/dev/null 2>&1 || true' EXIT
base="$(cat "$here/../opensandbox_debian_base.txt")"
[[ "$base" =~ ^debian@sha256:[a-f0-9]{64}$ ]]
test "$(cat "$archive/base-image.txt")" = "$base"
read -r source_version candidate_version < <(python - "$here/backport_plan.json" <<'PY'
import json, sys
from pathlib import Path
plan = json.loads(Path(sys.argv[1]).read_text())
print(plan["source_version"], plan["candidate_version"])
PY
)
[[ "$source_version" =~ ^[0-9][0-9A-Za-z.+~-]+$ ]]
[[ "$candidate_version" =~ ^[0-9][0-9A-Za-z.+~-]+$ ]]
mkdir -p "$context/source"
python "$here/verify_candidate.py" "$candidate" "$here/backport_plan.json" > "$context/source/SHA256SUMS"
cp "$candidate"/source/* "$context/source/"
cp "$archive"/{archive-keyring.gpg,kws-apt.conf,kws-sources.list} "$context/"
# Reuse acquisition archive configuration; add binary entries only for the
# same authenticated suites in the isolated builder.
cat > "$context/Dockerfile" <<'DOCKER'
ARG BASE
FROM ${BASE}
ARG SOURCE_VERSION
COPY archive-keyring.gpg kws-apt.conf kws-sources.list /tmp/kws-config/
RUN set -eu; \
    cmp /tmp/kws-config/archive-keyring.gpg /usr/share/keyrings/debian-archive-keyring.gpg; \
    mkdir -p /tmp/kws-lists/partial; \
    cp /tmp/kws-config/kws-sources.list /tmp/kws-sources.list; \
    sed 's/^deb-src /deb /' /tmp/kws-config/kws-sources.list >> /tmp/kws-sources.list; \
    export APT_CONFIG=/tmp/kws-config/kws-apt.conf; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get install -y --no-install-recommends build-essential dpkg-dev; \
    apt-get build-dep -y --no-install-recommends "util-linux=$SOURCE_VERSION"; \
    apt-get check; \
    rm -rf /tmp/kws-lists
COPY source/ /source/
DOCKER
docker pull --platform "linux/$arch" "$base"
test "$(docker image inspect --format '{{.Architecture}}' "$base")" = "$arch"
printf '%s\n' "$base" > "$output/base-image.txt"
docker build --platform "linux/$arch" --build-arg "BASE=$base" \
    --build-arg "SOURCE_VERSION=$source_version" --tag "$tag" "$context" \
    2>&1 | tee "$output/builder-build.log"
test "$(docker image inspect --format '{{.Architecture}}' "$tag")" = "$arch"
docker image inspect --format '{{.Id}}' "$tag" > "$output/builder-image-id.txt"
timeout 180s docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,noexec,mode=1777 \
    --user 65534:65534 --entrypoint /bin/sh "$tag" -eu -c '
    test "$(dpkg --print-architecture)" = "$1"
    cd /source
    sha256sum -c SHA256SUMS
    dpkg-source --no-check -x "util-linux_$2.dsc" /tmp/source
    cd /tmp/source
    test "$(dpkg-parsechangelog -SVersion)" = "$2"
    dpkg-checkbuilddeps
    cc --version
    dpkg-query -W -f="\${binary:Package}\t\${Version}\n"
    printf "native_debian_build_dependencies_verified\n"
' preflight "$arch" "$candidate_version" 2>&1 | tee "$output/preflight.txt"
grep -qx native_debian_build_dependencies_verified "$output/preflight.txt"
bash "$here/build_binary.sh" "$(cat "$output/builder-image-id.txt")" "$arch" \
    "$candidate_version" "$output/binary-build"
