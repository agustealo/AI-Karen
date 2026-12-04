#!/usr/bin/env bash
set -euo pipefail
mkdir -p "$RUNNER_TEMP/kws-scan"
cd "$RUNNER_TEMP/kws-scan"
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --max-time 180 -o trivy.tar.gz https://github.com/aquasecurity/trivy/releases/download/v0.77.0/trivy_0.77.0_Linux-64bit.tar.gz
echo 'c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6  trivy.tar.gz' | sha256sum --check
tar -xOzf trivy.tar.gz trivy > trivy
chmod 0700 trivy
./trivy --version
