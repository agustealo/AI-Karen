#!/bin/sh
# Run only in the disposable pinned Debian source-acquisition container.
# APT authenticates the archive and source hashes. Never run source code.
set -eu
export LC_ALL=C
version="${1:?exact source version}"
case "$version" in *[!0-9A-Za-z.+:~\-]*|"") exit 2;; esac
keyring=/usr/share/keyrings/debian-archive-keyring.gpg
test -s "$keyring"
mkdir -p /evidence/downloads /evidence/indices /tmp/kws-lists/partial
chmod 755 /evidence /evidence/indices /tmp/kws-lists
chown _apt:root /evidence/downloads /tmp/kws-lists/partial
# The archive signature, signed index and SHA-256 chain, not HTTP
# transport, establish the archive trust boundary.
cat > /tmp/kws-sources.list <<EOF
deb-src [signed-by=$keyring] http://deb.debian.org/debian trixie main
deb-src [signed-by=$keyring] http://deb.debian.org/debian-security trixie-security main
EOF
cat > /tmp/kws-apt.conf <<'EOF'
Dir::Etc::sourcelist "/tmp/kws-sources.list";
Dir::Etc::sourceparts "-";
Dir::State::lists "/tmp/kws-lists";
Acquire::Check-Valid-Until "true";
Acquire::AllowInsecureRepositories "false";
Acquire::AllowDowngradeToInsecureRepositories "false";
APT::Get::AllowUnauthenticated "false";
APT::Update::Error-Mode "any";
Acquire::Retries "2";
Acquire::http::Timeout "30";
EOF
export APT_CONFIG=/tmp/kws-apt.conf
apt-get update > /evidence/apt-update.log 2>&1 || { cat /evidence/apt-update.log >&2; exit 1; }
apt-cache showsrc util-linux > /evidence/source-records.txt
cd /evidence/downloads
apt-get source --download-only --only-source "util-linux=$version" > /evidence/apt-source.log 2>&1 || { cat /evidence/apt-source.log >&2; exit 1; }
cp /tmp/kws-lists/*_InRelease /tmp/kws-lists/*_Sources* /evidence/indices/
cp "$keyring" /evidence/archive-keyring.gpg
cp /tmp/kws-sources.list /tmp/kws-apt.conf /evidence/
printf '%s\n' "$version" > /evidence/requested-version.txt
printf 'archive_authenticated_download_completed\n'
