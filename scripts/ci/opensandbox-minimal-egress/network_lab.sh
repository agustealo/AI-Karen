#!/usr/bin/env bash
# Hosted, disposable Docker lab only. No host networking or privileged containers.
set -euo pipefail
image="${1:?candidate image ID}"
builder="${2:?pinned builder}"
evidence="${3:?evidence directory}"
[[ "$image" =~ ^sha256:[a-f0-9]{64}$ ]]
[[ "$builder" =~ @sha256:[a-f0-9]{64}$ ]]
mkdir -p "$evidence"
tmp="$(mktemp -d)"
prefix="kws-$(python -c 'import secrets; print(secrets.token_hex(8))')"
network=""
anchor=""
egress=""
endpoints=()
cleanup() {
  local code=$? failed=0 id
  trap - EXIT
  set +e
  if [[ -n "$egress" ]]; then
    docker logs "$egress" > "$evidence/network-egress.log" 2>&1
    docker rm -f "$egress" >/dev/null || failed=1
  fi
  for id in "$anchor" "${endpoints[@]}"; do
    if [[ -n "$id" ]]; then docker rm -f "$id" >/dev/null || failed=1; fi
  done
  if [[ -n "$network" ]]; then docker network rm "$network" >/dev/null || failed=1; fi
  rm -rf "$tmp" || failed=1
  printf 'cleanup_failed=%s\n' "$failed" > "$evidence/network-cleanup.txt"
  if (( failed )); then exit 1; fi
  exit "$code"
}
trap cleanup EXIT
cp "$(dirname "$0")/network_canary.go" "$tmp/main.go"
chmod 755 "$tmp"
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  --user "$(id -u):$(id -g)" -e CGO_ENABLED=0 -e GOCACHE=/tmp/go-cache -e GO111MODULE=off \
  -v "$tmp:/fixture" -w /fixture "$builder" go build -o canary main.go
chmod 755 "$tmp/canary"
network="$(docker network create --internal "$prefix")"
test "$(docker network inspect -f '{{.Internal}}' "$network")" = true
common=(--cap-drop ALL --security-opt no-new-privileges --user 65534:65534 --read-only)
mount=(-v "$tmp/canary:/canary:ro")
for n in a b; do
  id="$(docker run -d --name "$prefix-$n" --network "$network" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" serve)"
  endpoints+=("$id")
done
anchor="$(docker run -d --name "$prefix-anchor" --network "$network" "${common[@]}" --entrypoint /bin/sleep "$image" infinity)"
ip() { docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$1"; }
a="$(ip "${endpoints[0]}")"
b="$(ip "${endpoints[1]}")"
test -n "$a" && test -n "$b" && test "$a" != "$b"
probe() {
  timeout 15s docker run --rm --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" probe "$@"
}
api() {
  local token="$1"; shift
  FIXTURE_TOKEN="$token" timeout 20s docker run --rm --network "container:$anchor" "${common[@]}" "${mount[@]}" -e FIXTURE_TOKEN --entrypoint /canary "$image" api "$@"
}
retry() {
  local attempt
  for attempt in {1..10}; do
    if "$@"; then return 0; fi
    sleep 1
  done
  return 1
}
record() { printf '%s\n' "$1" | tee -a "$evidence/network-probes.txt"; }
rules() {
  docker exec "$egress" nft -j list table inet opensandbox > "$evidence/nft-$1.json"
  python - "$evidence/nft-$1.json" <<'PY'
import json, sys
with open(sys.argv[1]) as f:
    objects = json.load(f)["nftables"]
chains = [x["chain"] for x in objects if "chain" in x]
assert any(c.get("family") == "inet" and c.get("table") == "opensandbox"
           and c.get("name") == "egress" and c.get("hook") == "output"
           and c.get("policy") == "drop" for c in chains), "missing default-drop output chain"
PY
}
retry probe allow "$a"
retry probe allow "$b"
record baseline_both_reachable
token="$(python -c 'import secrets; print(secrets.token_hex(32))')"
deny='{"defaultAction":"deny","egress":[]}'
allow="$(python -c 'import json,sys; print(json.dumps({"defaultAction":"deny","egress":[{"action":"allow","target":sys.argv[1]}]}))' "$a")"
# Egress alone has NET_ADMIN. No workload starts until authenticated readiness.
egress="$(docker run -d --name "$prefix-egress" --network "container:$anchor" --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges \
  -e OPENSANDBOX_EGRESS_MODE=dns+nft -e OPENSANDBOX_EGRESS_HTTP_ADDR=127.0.0.1:18080 \
  -e "OPENSANDBOX_EGRESS_TOKEN=$token" -e "OPENSANDBOX_EGRESS_RULES=$deny" \
  -e OPENSANDBOX_EGRESS_DNS_UPSTREAM=192.0.2.53 "$image")"
retry api "$token" GET 200 '"policy"' ''
rules initial
probe deny "$a"
probe deny "$b"
record initial_default_deny
api "" GET 401 - ''
api "" POST 401 - "$allow"
api wrong POST 401 - "$allow"
probe deny "$a"
record unauthenticated_mutations_rejected
api "$token" POST 200 '"status":"ok"' "$allow"
rules allowed
probe allow "$a"
probe deny "$b"
record authorized_selective_allow
api "$token" POST 400 - '{"defaultAction":"invalid"}'
probe allow "$a"
probe deny "$b"
record invalid_policy_preserves_enforcement
api "$token" POST 200 '"status":"ok"' "$deny"
rules revoked
probe deny "$a"
probe deny "$b"
record new_connections_revoked
# Positive/negative canary control after enforcement: remove egress only after
# all transient workload probes have exited. Baseline restoration is not a
# production lifecycle or restart-safety guarantee.
docker stop -t 15 "$egress" >/dev/null
retry probe allow "$a"
retry probe allow "$b"
record endpoint_liveness_after_enforcement
record ipv4_lab_complete
