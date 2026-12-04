#!/usr/bin/env bash
set -euo pipefail
mkdir -p "$RUNNER_TEMP/kws-scan"
cd "$RUNNER_TEMP/kws-scan"
case "$(uname -m)" in
  x86_64) suffix=64bit; digest=c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6 ;;
  aarch64) suffix=ARM64; digest=fd74c0251b136a68532f1cdbe38c3a52c2da1b4f11b0b81f643babfbc36ca595 ;;
  *) echo 'Unsupported scanner host architecture' >&2; exit 1 ;;
esac
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --max-time 180 -o trivy.tar.gz "https://github.com/aquasecurity/trivy/releases/download/v0.77.0/trivy_0.77.0_Linux-$suffix.tar.gz"
printf '%s  trivy.tar.gz\n' "$digest" | sha256sum --check
tar -xOzf trivy.tar.gz trivy > trivy
chmod 0700 trivy
./trivy --version
