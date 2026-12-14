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
public_evidence="$evidence"
evidence="$tmp/private-evidence"
mkdir -m 700 "$evidence"
token="$(python -c 'import secrets; print(secrets.token_hex(32))')"
if [[ "${GITHUB_ACTIONS:-}" == true ]]; then printf '::add-mask::%s\n' "$token"; fi
export OPENSANDBOX_EGRESS_TOKEN="$token"
retired_token=""
egress_log_index=0
capture_egress() {
  egress_log_index=$((egress_log_index+1))
  docker logs "$egress" > "$evidence/egress-$egress_log_index.log" 2>&1
}
remove_egress() {
  capture_egress
  docker rm "$egress" >/dev/null
}
prefix="kws-$(python -c 'import secrets; print(secrets.token_hex(8))')"
network=""
network6=""
anchor=""
egress=""
watcher=""
held=""
dns_server=""
endpoints=()
cleanup() {
  local code=$? failed=0 id
  trap - EXIT
  set +e
  if [[ -n "$dns_server" ]]; then
    docker logs "$dns_server" > "$evidence/dns-fixture.log" 2>&1
    docker rm -f "$dns_server" >/dev/null || failed=1
  fi
  if [[ -n "$held" ]]; then
    docker logs "$held" > "$evidence/held-aborted.log" 2>&1
    docker rm -f "$held" >/dev/null || failed=1
  fi
  if [[ -n "$watcher" ]]; then
    docker logs "$watcher" > "$evidence/watch-aborted.log" 2>&1
    docker rm -f "$watcher" >/dev/null || failed=1
  fi
  if [[ -n "$egress" ]]; then
    capture_egress || failed=1
    docker rm -f "$egress" >/dev/null || failed=1
  fi
  for id in "$anchor" "${endpoints[@]}"; do
    if [[ -n "$id" ]]; then docker rm -f "$id" >/dev/null || failed=1; fi
  done
  if [[ -n "$network6" ]]; then docker network rm "$network6" >/dev/null || failed=1; fi
  if [[ -n "$network" ]]; then docker network rm "$network" >/dev/null || failed=1; fi
  printf 'cleanup_failed=%s\n' "$failed" > "$evidence/network-cleanup.txt"
  KWS_RETIRED_TOKEN="$retired_token" python "$(dirname "$0")/credential_evidence.py" "$evidence" "$public_evidence" || failed=1
  unset OPENSANDBOX_EGRESS_TOKEN token retired_token
  rm -rf "$tmp" || failed=1
  if (( failed )); then exit 1; fi
  exit "$code"
}
trap cleanup EXIT
cp "$(dirname "$0")/network_canary.go" "$tmp/main.go"
cp "$(dirname "$0")"/namespace_evidence{,_test}.go "$tmp/"
chmod 755 "$tmp"
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  --user "$(id -u):$(id -g)" -e CGO_ENABLED=0 -e GOCACHE=/tmp/go-cache -e GO111MODULE=off \
  -v "$tmp:/fixture" -w /fixture "$builder" sh -eu -c \
  'go test -v namespace_evidence.go namespace_evidence_test.go && go build -o canary main.go namespace_evidence.go'
chmod 755 "$tmp/canary"
network="$(docker network create --internal "$prefix")"
test "$(docker network inspect -f '{{.Internal}}' "$network")" = true
common=(--cap-drop ALL --security-opt no-new-privileges --user 65534:65534 --read-only)
mount=(-v "$tmp/canary:/canary:ro")
for n in a b resolver; do
  id="$(docker run -d --name "$prefix-$n" --network "$network" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" serve)"
  endpoints+=("$id")
done
anchor="$(docker run -d --name "$prefix-anchor" --network "$network" "${common[@]}" --entrypoint /bin/sleep "$image" infinity)"
ip() { docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$1"; }
a="$(ip "${endpoints[0]}")"
b="$(ip "${endpoints[1]}")"
resolver="$(ip "${endpoints[2]}")"
test -n "$a" && test -n "$b" && test -n "$resolver" && test "$a" != "$b" && test "$resolver" != "$a" && test "$resolver" != "$b"
probe() {
  timeout 15s docker run --rm --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" probe "$@"
}
udp() {
  timeout 15s docker run --rm --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" udp "$@"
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
  for family in ip ip6; do
    docker exec "$egress" nft -j list table "$family" opensandbox_dns_redirect > "$evidence/redirect-$1-$family.json"
    python - "$evidence/redirect-$1-$family.json" "$family" <<'PY_REDIRECT'
import json, sys
with open(sys.argv[1]) as f:
    objects = json.load(f)["nftables"]
family = sys.argv[2]
table = "opensandbox_dns_redirect"
assert any(c.get("family") == family and c.get("table") == table
           and c.get("name") == "output" and c.get("type") == "nat"
           and c.get("hook") == "output" and c.get("prio") == -100
           for x in objects if (c := x.get("chain"))), "missing native DNS output redirect"
protocols = set()
for obj in objects:
    rule = obj.get("rule", {})
    if (rule.get("family"), rule.get("table"), rule.get("chain")) != (family, table, "output"):
        continue
    expr = rule.get("expr", [])
    if not any(e.get("redirect", {}).get("port") == 15353 for e in expr):
        continue
    for e in expr:
        match = e.get("match", {})
        payload = match.get("left", {}).get("payload", {})
        if match.get("op") == "==" and match.get("right") == 53 and payload.get("field") == "dport":
            protocols.add(payload.get("protocol"))
assert {"tcp", "udp"} <= protocols, "missing native TCP/UDP DNS redirect"
PY_REDIRECT
  done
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
retry udp allow "$a"
retry udp allow "$b"
record baseline_both_reachable
record udp_baseline_reachable

deny='{"defaultAction":"deny","egress":[]}'
allow="$(python -c 'import json,sys; print(json.dumps({"defaultAction":"deny","egress":[{"action":"allow","target":sys.argv[1]}]}))' "$a")"
# Egress alone has NET_ADMIN. No workload starts until authenticated readiness.
egress="$(docker run -d --name "$prefix-egress" --network "container:$anchor" --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges \
  -e OPENSANDBOX_EGRESS_MODE=dns+nft -e OPENSANDBOX_EGRESS_HTTP_ADDR=127.0.0.1:18080 \
  -e OPENSANDBOX_EGRESS_TOKEN -e "OPENSANDBOX_EGRESS_RULES=$deny" \
  -e OPENSANDBOX_EGRESS_DNS_UPSTREAM=192.0.2.53 "$image")"
retry api "$token" GET 200 '"policy"' ''
rules initial
probe deny "$a"
probe deny "$b"
udp deny "$a"
udp deny "$b"
record initial_default_deny
record udp_default_deny
api "" GET 401 - ''
api "" POST 401 - "$allow"
api wrong POST 401 - "$allow"
probe deny "$a"
record unauthenticated_mutations_rejected
api "$token" POST 200 '"status":"ok"' "$allow"
rules allowed
probe allow "$a"
probe deny "$b"
udp allow "$a"
udp deny "$b"
record authorized_selective_allow
record udp_selective_allow
api "$token" POST 400 - '{"defaultAction":"invalid"}'
probe allow "$a"
probe deny "$b"
record invalid_policy_preserves_enforcement
api "$token" POST 200 '"status":"ok"' "$deny"
rules revoked
probe deny "$a"
probe deny "$b"
udp deny "$a"
udp deny "$b"
record new_connections_revoked
record udp_new_connections_revoked
# Use the documented DELETE contract, not POST, for established flow withdrawal.
api "$token" POST 200 '"status":"ok"' "$allow"
held="$(docker run -d --name "$prefix-held" --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" held-flow "$a")"
held_ready() {
  test "$(docker inspect -f '{{.State.Running}}' "$held")" = true &&
    docker logs "$held" > "$evidence/held-progress.log" 2>&1 &&
    grep -q '^held_flow_echo=2$' "$evidence/held-progress.log"
}
retry held_ready
targets="$(python -c 'import json,sys; print(json.dumps([sys.argv[1]]))' "$a")"
# Upstream count is best-effort, not an enforcement acknowledgement.
# Preserve whether the procfs source is available without dumping flow data.
docker exec "$egress" /bin/sh -c 'if test -r /proc/net/nf_conntrack; then echo conntrack_procfs_readable; else echo conntrack_procfs_unavailable; fi' | tee "$evidence/conntrack-source.txt"
api "$token" DELETE 200 dropped-observed "$targets" | tee "$evidence/established-revocation-api.txt"
rules established_withdrawal_applied
test "$(timeout 20s docker wait "$held")" = 0
docker logs "$held" > "$evidence/held-flow.log" 2>&1
grep -q '^held_flow_echo=2$' "$evidence/held-flow.log"
grep -q '^held_flow_blocked$' "$evidence/held-flow.log"
docker rm "$held" >/dev/null
held=""
rules established_revoked
probe deny "$a"
probe deny "$b"
record established_flow_blocked
# Independent trusted fixture owner: same namespace, separate from egress
# process lifetime. Never grant this capability to workload probes.
fence_nft() {
  timeout 15s docker run --rm -i --network "container:$anchor" --cap-drop ALL \
    --cap-add NET_ADMIN --security-opt no-new-privileges --entrypoint /usr/sbin/nft "$image" "$@"
}
fence_install() {
  fence_nft -f - <<'NFT'
add table inet karen_lab_fence
add chain inet karen_lab_fence output { type filter hook output priority -10; policy drop; }
add rule inet karen_lab_fence output oifname "lo" accept
NFT
}
fence_read() {
  fence_nft -j list table inet karen_lab_fence > "$evidence/fence-$1.json"
  python - "$evidence/fence-$1.json" <<'PY'
import json, sys
with open(sys.argv[1]) as f:
    objects = json.load(f)["nftables"]
assert any(c.get("family") == "inet" and c.get("table") == "karen_lab_fence"
           and c.get("name") == "output" and c.get("hook") == "output"
           and c.get("policy") == "drop"
           for x in objects if (c := x.get("chain"))), "missing independent fence"
PY
}
watch_count() {
  docker logs "$watcher" 2>&1 | sed -n 's/^watch_attempts=//p' | sort -n | tail -1
}
watch_alive() {
  test "$(docker inspect -f '{{.State.Running}}' "$watcher")" = true
}
watch_start() {
  local first="${1:-$a}" second="${2:-$b}"
  watcher="$(docker run -d --name "$prefix-watch" --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" watch-deny "$first" "$second")"
  for attempt in {1..30}; do
    watch_alive || return 1
    if [[ "$(watch_count)" =~ ^[0-9]+$ ]]; then return 0; fi
    sleep 0.2
  done
  return 1
}
watch_progress() {
  local before="$1" count
  for attempt in {1..30}; do
    watch_alive || return 1
    count="$(watch_count)"
    if [[ "$count" =~ ^[0-9]+$ ]] && (( count > before )); then return 0; fi
    sleep 0.2
  done
  return 1
}
watch_finish() {
  local label="$1" before
  watch_alive
  before="$(watch_count)"
  watch_progress "$before"
  docker kill --signal KILL "$watcher" >/dev/null
  test "$(docker inspect -f '{{.State.ExitCode}}' "$watcher")" = 137
  docker logs "$watcher" > "$evidence/watch-$label.log" 2>&1
  if grep -q 'watch_denied_connection_succeeded\|watch_unexpected_dial_error' "$evidence/watch-$label.log"; then return 1; fi
  docker rm "$watcher" >/dev/null
  watcher=""
  record "sampled_transition_$label"
}
# Test an unexpected SIGKILL under a restrictive policy with no independent
# fence installed. Existing kernel enforcement must survive process death.
watch_start
before="$(watch_count)"
docker kill "$egress" >/dev/null
test "$(docker inspect -f '{{.State.Running}}' "$egress")" = false
fence_nft -j list table inet opensandbox > "$evidence/nft-unexpected-kill.json"
watch_progress "$before"
# Install independent fence before restart; no claim about unfenced restart.
fence_install
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
api "$token" POST 200 '"status":"ok"' "$deny"
rules unexpected_restarted
fence_read unexpected_restarted
fence_nft delete table inet karen_lab_fence
watch_finish unexpected_kill
# Demonstrate that the independent fence overrides an otherwise allowed path.
api "$token" POST 200 '"status":"ok"' "$allow"
probe allow "$a"
fence_install
fence_read installed
probe deny "$a"
probe deny "$b"
record independent_fence_overrides_allow
watch_start
# Graceful stop removes upstream enforcement. The independent fence must remain.
docker stop -t 15 "$egress" >/dev/null
test "$(docker inspect -f '{{.State.Running}}' "$egress")" = false
fence_read graceful_stop
probe deny "$a"
probe deny "$b"
record graceful_stop_fenced
# Restart under the fence. Release only after authenticated readiness, kernel
# readback and explicit restrictive policy replacement have succeeded.
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
api "$token" POST 200 '"status":"ok"' "$deny"
rules restarted
fence_read restarted
probe deny "$a"
probe deny "$b"
fence_nft delete table inet karen_lab_fence
probe deny "$a"
probe deny "$b"
record restart_restrictive_release
watch_finish graceful_restart
# Repeat for abrupt process death; do not assume upstream cleanup ran.
api "$token" POST 200 '"status":"ok"' "$allow"
probe allow "$a"
fence_install
fence_read abrupt_pre
watch_start
docker kill "$egress" >/dev/null
test "$(docker inspect -f '{{.State.Running}}' "$egress")" = false
fence_read abrupt_stop
probe deny "$a"
probe deny "$b"
record abrupt_stop_fenced
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
api "$token" POST 200 '"status":"ok"' "$deny"
rules abrupt_restarted
fence_read abrupt_restarted
fence_nft delete table inet karen_lab_fence
probe deny "$a"
probe deny "$b"
record abrupt_restart_restrictive_release
watch_finish abrupt_restart
# Trusted liveness control after all transient workload probes have exited.
docker stop -t 15 "$egress" >/dev/null
retry probe allow "$a"
retry probe allow "$b"
retry udp allow "$a"
retry udp allow "$b"
record udp_endpoint_liveness
record endpoint_liveness_after_enforcement
record ipv4_lab_complete
record lifecycle_lab_complete
# Separate experiment after all previously qualified regression paths finish.
# Use a fresh egress container so its explicit resolver configuration differs
# without changing the qualified TCP/UDP/lifecycle baseline.
retry probe allow "$resolver"
retry udp allow "$resolver"
record resolver_host_baseline_reachable
remove_egress
egress=""
egress="$(docker run -d --name "$prefix-resolver-egress" --network "container:$anchor" --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges \
  -e OPENSANDBOX_EGRESS_MODE=dns+nft -e OPENSANDBOX_EGRESS_HTTP_ADDR=127.0.0.1:18080 \
  -e OPENSANDBOX_EGRESS_TOKEN -e "OPENSANDBOX_EGRESS_RULES=$deny" \
  -e "OPENSANDBOX_EGRESS_DNS_UPSTREAM=$resolver:53" "$image")"
retry api "$token" GET 200 '"policy"' ''
rules resolver_initial
# Explicit replacement exercises the same narrowed policy-server input.
api "$token" POST 200 '"status":"ok"' "$deny"
rules resolver_policy_replaced
probe deny "$a"
probe deny "$b"
# A configured resolver host is not an authorized application destination.
# Fail closed if either unrelated service can be reached. Keep separate
# diagnostic results even when the first check fails.
failed=0
if probe deny "$resolver"; then
  record resolver_http_denied
else
  record resolver_http_denial_failed
  failed=1
fi
if udp deny "$resolver"; then
  record resolver_udp_denied
else
  record resolver_udp_denial_failed
  failed=1
fi
docker stop -t 15 "$egress" >/dev/null
retry probe allow "$resolver"
retry udp allow "$resolver"
record resolver_host_final_liveness
test "$failed" -eq 0
record resolver_infrastructure_isolation_complete
# Separate DNS-only process sharing the resolver endpoint namespace, no caps.
dns_server="$(docker run -d --name "$prefix-dns" --network "container:${endpoints[2]}" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-serve "$a")"
dns_query() {
  timeout 15s docker run --rm --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-query "$@"
}
dns_tcp() {
  timeout 15s docker run --rm --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-tcp "$@"
}
retry dns_query "$resolver:15354" allowed.karen.test "$a"
retry dns_query "$resolver:15354" denied.karen.test "$a"
retry dns_tcp "$resolver:15354" allowed.karen.test "$a"
retry dns_tcp "$resolver:15354" denied.karen.test "$a"
record dns_upstream_baseline
record dns_tcp_upstream_baseline
remove_egress
egress=""
egress="$(docker run -d --name "$prefix-dns-egress" --network "container:$anchor" --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges "${mount[@]}" \
  -e OPENSANDBOX_EGRESS_MODE=dns+nft -e OPENSANDBOX_EGRESS_HTTP_ADDR=127.0.0.1:18080 \
  -e OPENSANDBOX_EGRESS_TOKEN -e "OPENSANDBOX_EGRESS_RULES=$deny" \
  -e "OPENSANDBOX_EGRESS_DNS_UPSTREAM=$resolver:15354" "$image")"
retry api "$token" GET 200 '"policy"' ''
rules dns_initial
# Compare the actual running egress PID 1 and the restricted workload.
# Only selected kernel fields and namespace identities are published; no
# environment, command line, descriptor contents or mount paths.
timeout 15s docker exec "$egress" /bin/sh -eu -c '
  test "$(readlink /proc/1/exe)" = /opt/opensandbox-egress/egress
  awk -F: '"'"'$1 ~ /^(Uid|Gid|CapInh|CapPrm|CapEff|CapBnd|CapAmb|NoNewPrivs|Seccomp)$/ {
    sub(/^[[:space:]]+/, "", $2); print $1 "=" $2
  }'"'"' /proc/1/status
  for ns in mnt pid net user cgroup; do
    identity="$(readlink "/proc/1/ns/$ns")"
    test -n "$identity"
    printf "ns_%s=%s\n" "$ns" "$identity"
  done
' > "$evidence/egress-privilege.txt"
timeout 15s docker run --rm --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" socket-privilege | tee "$evidence/workload-privilege.txt"
python - "$evidence/egress-privilege.txt" "$evidence/workload-privilege.txt" <<'PY_PRIVILEGE'
import re
import sys
from pathlib import Path

fields = ("Uid", "Gid", "CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb", "NoNewPrivs", "Seccomp")
namespaces = ("mnt", "pid", "net", "user", "cgroup")
required = set(fields) | {"ns_" + ns for ns in namespaces}

def read(path):
    values = {}
    for line in Path(path).read_text().splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        if key not in required or key in values:
            raise ValueError("unexpected or duplicate privilege field")
        values[key] = value.strip()
    if set(values) != required:
        raise ValueError("incomplete privilege evidence")
    for ns in namespaces:
        if not re.fullmatch(re.escape(ns) + r":\[\d+\]", values["ns_" + ns]):
            raise ValueError("invalid namespace identity")
    return values

egress, workload = map(read, sys.argv[1:])
for role, values, uid, capabilities in (
    ("egress", egress, "0", 1 << 12),
    ("workload", workload, "65534", 0),
):
    for field in ("Uid", "Gid"):
        if values[field].split() != [uid] * 4:
            raise ValueError(role + " identity mismatch")
    for field in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        expected = 0 if field in ("CapInh", "CapAmb") else capabilities
        if not re.fullmatch(r"[0-9a-f]{16}", values[field]) or int(values[field], 16) != expected:
            raise ValueError(role + " capability mismatch: " + field)
    if values["NoNewPrivs"] != "1" or values["Seccomp"] != "2":
        raise ValueError(role + " privilege guard mismatch")
if egress["ns_net"] != workload["ns_net"]:
    raise ValueError("expected shared network namespace")
for ns in ("mnt", "pid"):
    if egress["ns_" + ns] == workload["ns_" + ns]:
        raise ValueError("unexpected shared " + ns + " namespace")
# User and cgroup namespace identities are observations, not isolation claims.
PY_PRIVILEGE
uname -r > "$evidence/lab-kernel-release.txt"
record dns_socket_privilege_isolation
record workload_egress_privilege_boundary_verified
# Bounded local workload probe: never write cgroup files or pass actual egress FDs.
timeout 15s docker run --rm --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" cgroup-descriptor | tee "$evidence/workload-cgroup-descriptor.txt"
record workload_cgroup_and_fixture_descriptor_verified
# Read metadata of actual egress PID 1 using the existing read-only fixture.
# No descriptor duplication, contents, paths or raw fdinfo published.
timeout 15s docker exec "$egress" /canary egress-descriptors | tee "$evidence/egress-descriptor-summary.txt"
record egress_descriptor_readback_verified
probe deny "$resolver"
udp deny "$resolver"
probe deny "$a"
dns_query "$resolver:53" allowed.karen.test deny
dns_tcp "$resolver:53" allowed.karen.test deny
record dns_default_deny
record dns_tcp_default_deny
domain_allow='{"defaultAction":"deny","egress":[{"action":"allow","target":"allowed.karen.test"}]}'
api "$token" POST 200 '"status":"ok"' "$domain_allow"
dns_query "$resolver:53" allowed.karen.test "$a"
record dns_authorized_resolution
dns_query "$resolver:53" denied.karen.test deny
dns_tcp "$resolver:53" denied.karen.test deny
dns_tcp "$resolver:53" allowed.karen.test "$a"
record dns_tcp_authorized_resolution
probe allow "$a"
probe deny "$b"
probe deny "$resolver"
udp deny "$resolver"
rules dns_granted
record dns_dynamic_destination_allowed
api "$token" POST 200 '"status":"ok"' "$deny"
dns_query "$resolver:53" allowed.karen.test deny
probe deny "$a"
rules dns_revoked
dns_tcp "$resolver:53" allowed.karen.test deny
record dns_domain_revoked
record dns_tcp_domain_revoked
# Restart behind the existing independent fence; release only after readiness.
fence_install
fence_read dns_pre_restart
docker stop -t 15 "$egress" >/dev/null
fence_read dns_stopped
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
rules dns_restarted
fence_read dns_restarted
fence_nft delete table inet karen_lab_fence
probe deny "$resolver"
udp deny "$resolver"
probe deny "$a"
dns_query "$resolver:53" allowed.karen.test deny
dns_tcp "$resolver:53" allowed.karen.test deny
record dns_restarted_restrictive
docker stop -t 15 "$egress" >/dev/null
retry dns_query "$resolver:15354" allowed.karen.test "$a"
retry dns_tcp "$resolver:15354" allowed.karen.test "$a"
record dns_tcp_final_liveness
record dns_final_liveness
record dns_functional_lab_complete
# Isolated lease experiment: start with clean egress state and no application
# traffic to either address until the original 120s lease has elapsed.
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
rules lease_initial
api "$token" POST 200 '"status":"ok"' "$domain_allow"
dns_query "$resolver:53" allowed.karen.test "$a"
rules lease_original
# Rotate the controlled upstream answer. Background refresh renews only
# previously observed addresses; a fresh authorized query admits a new one.
docker rm -f "$dns_server" >/dev/null
dns_server=""
dns_server="$(docker run -d --name "$prefix-dns-rotated" --network "container:${endpoints[2]}" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-serve "$b")"
retry dns_query "$resolver:53" allowed.karen.test "$b"
rules lease_rotated
record dns_lease_rotated_answer
# Fixture TTL 60s + upstream slack 60s = 120s. No client DNS queries or
# application connections during this window; B must survive by renewal.
sleep 135
rules lease_after_original_deadline
probe deny "$a"
probe allow "$b"
record dns_obsolete_address_expired
record dns_stable_address_renewed
api "$token" POST 200 '"status":"ok"' "$deny"
probe deny "$a"
probe deny "$b"
rules lease_revoked
record dns_rotated_grants_revoked
docker stop -t 15 "$egress" >/dev/null
retry probe allow "$a"
retry probe allow "$b"
retry dns_query "$resolver:15354" allowed.karen.test "$b"
record dns_lease_final_liveness
record dns_lease_rotation_complete
# Independent renewal failure experiment. Seed an inactive destination and
# replace the healthy resolver with a reachable server returning SERVFAIL.
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
api "$token" POST 200 '"status":"ok"' "$domain_allow"
dns_tcp "$resolver:53" allowed.karen.test "$b"
rules failure_lease_seeded
docker rm -f "$dns_server" >/dev/null
dns_server=""
dns_server="$(docker run -d --name "$prefix-dns-servfail" --network "container:${endpoints[2]}" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-serve servfail)"
retry dns_tcp "$resolver:53" allowed.karen.test servfail
record dns_upstream_servfail_propagated
dns_tcp "$resolver:53" denied.karen.test deny
probe deny "$a"
# Do not touch B or issue further client queries before the original lease
# expires: activity must not confound the failed-renewal experiment.
sleep 135
rules failure_lease_elapsed
probe deny "$b"
record dns_failed_renewal_expired
# Keep policy intact across resolver recovery. Only a fresh authorized query
# may establish the new destination, not the mere return of the resolver.
docker rm -f "$dns_server" >/dev/null
dns_server=""
dns_server="$(docker run -d --name "$prefix-dns-recovered" --network "container:${endpoints[2]}" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-serve "$a")"
probe deny "$a"
retry dns_tcp "$resolver:53" allowed.karen.test "$a"
probe allow "$a"
probe deny "$b"
rules failure_recovered
record dns_authorized_recovery
api "$token" POST 200 '"status":"ok"' "$deny"
probe deny "$a"
probe deny "$b"
docker stop -t 15 "$egress" >/dev/null
retry probe allow "$a"
retry probe allow "$b"
retry dns_tcp "$resolver:15354" allowed.karen.test "$a"
record dns_failure_final_liveness
record dns_failure_lease_complete
# Shared ownership: the fixture already resolves both controlled names to A.
# No client lookup between partial withdrawal and the first reachability probe:
# re-resolution must not conceal loss of the surviving owner's grant.
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
both_domains='{"defaultAction":"deny","egress":[{"action":"allow","target":"allowed.karen.test"},{"action":"allow","target":"denied.karen.test"}]}'
second_domain='{"defaultAction":"deny","egress":[{"action":"allow","target":"denied.karen.test"}]}'
api "$token" POST 200 '"status":"ok"' "$both_domains"
dns_tcp "$resolver:53" allowed.karen.test "$a"
dns_tcp "$resolver:53" denied.karen.test "$a"
probe allow "$a"
probe deny "$b"
rules shared_both
api "$token" POST 200 '"status":"ok"' "$second_domain"
rules shared_partial
probe allow "$a"
probe deny "$b"
dns_tcp "$resolver:53" allowed.karen.test deny
record dns_shared_owner_preserved
dns_tcp "$resolver:53" denied.karen.test "$a"
api "$token" POST 200 '"status":"ok"' "$deny"
rules shared_final
probe deny "$a"
probe deny "$b"
dns_tcp "$resolver:53" allowed.karen.test deny
dns_tcp "$resolver:53" denied.karen.test deny
record dns_shared_final_owner_revoked
docker stop -t 15 "$egress" >/dev/null
retry probe allow "$a"
retry probe allow "$b"
retry dns_tcp "$resolver:15354" allowed.karen.test "$a"
retry dns_tcp "$resolver:15354" denied.karen.test "$a"
record dns_shared_final_liveness
record dns_shared_ownership_complete
# Activity-based renewal: positive control requires a real kernel lease
# above the DNS-only maximum of 120s. Use structured nft JSON readback.
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
api "$token" POST 200 '"status":"ok"' "$domain_allow"
dns_tcp "$resolver:53" allowed.karen.test "$a"
rules activity_seeded
held="$(docker run -d --name "$prefix-dns-held" --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" held-flow "$a")"
retry held_ready
# Match pinned upstream readKernelLeaseExpiry JSON contract (seconds).
activity_lease() {
  local label="$1" mode="$2" address="${3:-$a}" set_name=dyn_allow_v4
  if [[ "$address" == *:* ]]; then set_name=dyn_allow_v6; fi
  docker exec "$egress" nft -j list set inet opensandbox "$set_name" > "$evidence/activity-lease-$label.json" || return 2
  python - "$evidence/activity-lease-$label.json" "$address" "$mode" "$set_name" <<'PY'
import ipaddress, json, sys
with open(sys.argv[1]) as f:
    data = json.load(f)
sets = [x["set"] for x in data["nftables"] if "set" in x]
assert len(sets) == 1
entry = sets[0]
assert (entry["family"], entry["table"], entry["name"]) == ("inet", "opensandbox", sys.argv[4])
leases = {}
for wrapper in entry.get("elem", []):
    elem = wrapper["elem"]
    address, expires = elem["val"], elem["expires"]
    assert isinstance(address, str) and type(expires) is int
    assert 0 <= expires <= 360, f"invalid lease duration: {expires}"
    address = ipaddress.ip_address(address)
    assert address.version == (6 if sys.argv[4] == "dyn_allow_v6" else 4)
    assert address not in leases
    leases[address] = expires
target = ipaddress.ip_address(sys.argv[2])
if sys.argv[3] == "absent":
    assert target not in leases, "revoked destination still present"
elif sys.argv[3] == "present":
    assert 0 < leases.get(target, 0) <= 360, "missing live destination grant"
elif sys.argv[3] == "credited":
    remaining = leases.get(target, 0)
    if remaining <= 120:
        sys.exit(1)
    print(f"activity_lease_remaining_seconds={remaining}")
else:
    raise ValueError("unknown lease mode")
PY
}
activity_credited() {
  test "$(docker inspect -f '{{.State.Running}}' "$held")" = true || return 2
  activity_lease "poll-$1" credited
}
credited=0
for attempt in {1..40}; do
  if activity_credited "$attempt"; then credited=1; break; fi
  sleep 1
done
test "$credited" -eq 1
rules activity_credited
record dns_activity_renewal_proven
# POST replaces policy but intentionally preserves established flows.
# Remove the final domain owner using the documented explicit teardown API.
domain_targets='["allowed.karen.test"]'
api "$token" DELETE 200 dropped-observed "$domain_targets" | tee "$evidence/activity-revocation-api.txt"
rules activity_revoked
activity_lease revoked absent
test "$(timeout 20s docker wait "$held")" = 0
docker logs "$held" > "$evidence/dns-held-flow.log" 2>&1
grep -q '^held_flow_blocked$' "$evidence/dns-held-flow.log"
docker rm "$held" >/dev/null
held=""
probe deny "$a"
record dns_active_flow_revoked
# Observe more than two default connection-refresh intervals without DNS
# client lookups. Sample denial throughout; retain kernel snapshots.
for attempt in {1..7}; do
  probe deny "$a"
  rules "activity_post_revoke_$attempt"
  activity_lease "post-revoke-$attempt" absent
  sleep 8
done
probe deny "$a"
rules activity_final
activity_lease final absent
record dns_activity_no_resurrection
api "$token" POST 200 '"status":"ok"' "$domain_allow"
dns_tcp "$resolver:53" allowed.karen.test "$a"
probe allow "$a"
api "$token" POST 200 '"status":"ok"' "$deny"
probe deny "$a"
docker stop -t 15 "$egress" >/dev/null
retry probe allow "$a"
retry probe allow "$b"
record dns_activity_final_liveness
record dns_activity_revocation_complete
# Physical upstream outage, distinct from reachable SERVFAIL. Seed A and
# remove only the DNS service; the resolver namespace and HTTP/UDP canary
# remain live. Keep all application traffic away from A until lease expiry.
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
api "$token" POST 200 '"status":"ok"' "$domain_allow"
dns_tcp "$resolver:53" allowed.karen.test "$a"
rules outage_seeded
docker rm -f "$dns_server" >/dev/null
dns_server=""
record dns_upstream_process_removed
# Authorized proxy response must fail without granting any address.
dns_tcp "$resolver:53" allowed.karen.test servfail
dns_tcp "$resolver:53" denied.karen.test deny
probe deny "$b"
probe deny "$resolver"
udp deny "$resolver"
record dns_outage_fail_closed
sleep 135
rules outage_elapsed
activity_lease outage-expired absent
probe deny "$a"
record dns_outage_lease_expired
# Restore a different address, without changing policy or querying the
# authorized name until the negative reachability control has passed.
dns_server="$(docker run -d --name "$prefix-dns-outage-recovered" --network "container:${endpoints[2]}" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-serve "$b")"
probe deny "$b"
retry dns_tcp "$resolver:53" allowed.karen.test "$b"
probe allow "$b"
probe deny "$a"
rules outage_recovered
record dns_outage_authorized_recovery
api "$token" DELETE 200 dropped-observed "$domain_targets"
probe deny "$a"
probe deny "$b"
docker stop -t 15 "$egress" >/dev/null
retry probe allow "$a"
retry probe allow "$b"
retry probe allow "$resolver"
retry udp allow "$resolver"
retry dns_tcp "$resolver:15354" allowed.karen.test "$b"
record dns_outage_final_liveness
record dns_outage_complete
# Independent dual-stack network, retaining the existing IPv4 DNS topology.
# Reuse compiled canary, candidate image, authenticated API and cleanup owner.
remove_egress
egress=""
docker rm -f "$anchor" >/dev/null
anchor=""
network6="$(docker network create --internal --ipv6 "$prefix-dual")"
test "$(docker network inspect -f '{{.Internal}} {{.EnableIPv6}}' "$network6")" = 'true true'
for n in a b; do
  id="$(docker run -d --name "$prefix-dual-$n" --network "$network6" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" serve6)"
  endpoints+=("$id")
done
a6="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.GlobalIPv6Address}}{{end}}' "${endpoints[3]}")"
b6="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.GlobalIPv6Address}}{{end}}' "${endpoints[4]}")"
python - "$a6" "$b6" <<'PY'
import ipaddress, sys
a,b = map(ipaddress.IPv6Address, sys.argv[1:])
assert a != b and not a.is_link_local and not b.is_link_local
assert not a.is_unspecified and not b.is_unspecified
PY
# Separate IPv4 endpoint on same dual-stack bridge for cross-family controls.
id="$(docker run -d --name "$prefix-dual-v4" --network "$network6" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" serve)"
endpoints+=("$id")
v4="$(ip "$id")"
anchor="$(docker run -d --name "$prefix-dual-anchor" --network "$network6" "${common[@]}" --entrypoint /bin/sleep "$image" infinity)"
for target in "$a6" "$b6" "$v4"; do
  retry probe allow "$target"
  retry udp allow "$target"
done
record dual_stack_baseline_reachable
egress="$(docker run -d --name "$prefix-dual-egress" --network "container:$anchor" --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges \
  -e OPENSANDBOX_EGRESS_MODE=dns+nft -e OPENSANDBOX_EGRESS_HTTP_ADDR=127.0.0.1:18080 \
  -e OPENSANDBOX_EGRESS_TOKEN -e "OPENSANDBOX_EGRESS_RULES=$deny" \
  -e OPENSANDBOX_EGRESS_DNS_UPSTREAM=192.0.2.53 "$image")"
retry api "$token" GET 200 '"policy"' ''
rules dual_initial
for target in "$a6" "$b6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
record dual_stack_default_deny
allow6="$(python -c 'import json,sys; print(json.dumps({"defaultAction":"deny","egress":[{"action":"allow","target":sys.argv[1]}]}))' "$a6")"
allow4="$(python -c 'import json,sys; print(json.dumps({"defaultAction":"deny","egress":[{"action":"allow","target":sys.argv[1]}]}))' "$v4")"
api "$token" POST 200 '"status":"ok"' "$allow6"
rules dual_ipv6_allowed
probe allow "$a6"
udp allow "$a6"
for target in "$b6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
record ipv6_selective_allow
api "$token" POST 200 '"status":"ok"' "$allow4"
rules dual_ipv4_allowed
probe allow "$v4"
udp allow "$v4"
for target in "$a6" "$b6"; do
  probe deny "$target"
  udp deny "$target"
done
record dual_stack_cross_family_isolation
api "$token" POST 200 '"status":"ok"' "$allow6"
held="$(docker run -d --name "$prefix-dual-held" --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" held-flow "$a6")"
retry held_ready
targets6="$(python -c 'import json,sys; print(json.dumps([sys.argv[1]]))' "$a6")"
api "$token" DELETE 200 dropped-observed "$targets6" | tee "$evidence/ipv6-revocation-api.txt"
rules dual_revoked
test "$(timeout 20s docker wait "$held")" = 0
docker logs "$held" > "$evidence/ipv6-held-flow.log" 2>&1
grep -q '^held_flow_echo=2$' "$evidence/ipv6-held-flow.log"
grep -q '^held_flow_blocked$' "$evidence/ipv6-held-flow.log"
docker rm "$held" >/dev/null
held=""
for target in "$a6" "$b6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
record ipv6_explicit_flow_revocation
docker stop -t 15 "$egress" >/dev/null
for target in "$a6" "$b6" "$v4"; do
  retry probe allow "$target"
  retry udp allow "$target"
done
record dual_stack_final_liveness
record dual_stack_static_complete
# Controlled AAAA records over the already qualified IPv4 DNS transport.
# The DNS server shares the dual-stack IPv4 endpoint namespace, not the
# workload namespace. Its application ports remain subject to policy.
remove_egress
egress=""
docker rm -f "$dns_server" >/dev/null
dns_server=""
dns_server="$(docker run -d --name "$prefix-dual-dns" --network "container:${endpoints[5]}" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-serve "$a6")"
dns6_tcp() {
  timeout 15s docker run --rm --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-tcp6 "$@"
}
dns6_query() {
  timeout 15s docker run --rm --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-query6 "$@"
}
retry dns6_tcp "$v4:15354" allowed.karen.test "$a6"
retry dns6_tcp "$v4:15354" denied.karen.test "$a6"
retry dns6_query "$v4:15354" allowed.karen.test "$a6"
record ipv6_aaaa_upstream_baseline
egress="$(docker run -d --name "$prefix-dual-dns-egress" --network "container:$anchor" --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges \
  -e OPENSANDBOX_EGRESS_MODE=dns+nft -e OPENSANDBOX_EGRESS_HTTP_ADDR=127.0.0.1:18080 \
  -e OPENSANDBOX_EGRESS_TOKEN -e "OPENSANDBOX_EGRESS_RULES=$deny" \
  -e "OPENSANDBOX_EGRESS_DNS_UPSTREAM=$v4:15354" "$image")"
retry api "$token" GET 200 '"policy"' ''
dns6_tcp "$v4:53" allowed.karen.test deny
dns6_query "$v4:53" denied.karen.test deny
for target in "$a6" "$b6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
activity_lease aaaa-initial absent "$a6"
record ipv6_aaaa_default_deny
api "$token" POST 200 '"status":"ok"' "$domain_allow"
# Before any authorized resolution, policy admission alone is insufficient.
dns6_tcp "$v4:53" denied.karen.test deny
activity_lease aaaa-before-query absent "$a6"
probe deny "$a6"
dns6_tcp "$v4:53" allowed.karen.test "$a6"
activity_lease aaaa-tcp present "$a6"
probe allow "$a6"
udp allow "$a6"
for target in "$b6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
  activity_lease "aaaa-cross-${target//:/_}" absent "$target"
done
record ipv6_aaaa_tcp_authorized
api "$token" DELETE 200 dropped-observed "$domain_targets"
activity_lease aaaa-tcp-revoked absent "$a6"
probe deny "$a6"
# Independent UDP authorization: no preceding TCP query can hide a missing grant.
api "$token" POST 200 '"status":"ok"' "$domain_allow"
activity_lease aaaa-udp-before absent "$a6"
dns6_query "$v4:53" allowed.karen.test "$a6"
activity_lease aaaa-udp present "$a6"
probe allow "$a6"
udp allow "$a6"
dns6_query "$v4:53" denied.karen.test deny
probe deny "$b6"
probe deny "$v4"
record ipv6_aaaa_udp_authorized
api "$token" DELETE 200 dropped-observed "$domain_targets"
activity_lease aaaa-final-revoked absent "$a6"
dns6_tcp "$v4:53" allowed.karen.test deny
dns6_query "$v4:53" allowed.karen.test deny
for target in "$a6" "$b6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
rules aaaa_revoked
record ipv6_aaaa_revocation
docker stop -t 15 "$egress" >/dev/null
for target in "$a6" "$b6" "$v4"; do
  retry probe allow "$target"
  retry udp allow "$target"
done
retry dns6_tcp "$v4:15354" allowed.karen.test "$a6"
record ipv6_aaaa_final_liveness
record ipv6_aaaa_complete
# Dynamic IPv6 lease continuity: seed a DNS-only grant, then demonstrate
# activity credit on an independently held connection and explicit teardown.
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
api "$token" POST 200 '"status":"ok"' "$domain_allow"
activity_lease ipv6-activity-before absent "$a6"
dns6_tcp "$v4:53" allowed.karen.test "$a6"
activity_lease ipv6-activity-seed present "$a6"
held="$(docker run -d --name "$prefix-dns6-held" --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" held-flow "$a6")"
retry held_ready
credited=0
for attempt in {1..40}; do
  test "$(docker inspect -f '{{.State.Running}}' "$held")" = true
  if activity_lease "ipv6-activity-poll-$attempt" credited "$a6"; then credited=1; break; fi
  sleep 1
done
test "$credited" -eq 1
record ipv6_dns_activity_renewal_proven
api "$token" DELETE 200 dropped-observed "$domain_targets" | tee "$evidence/ipv6-dns-activity-revocation-api.txt"
activity_lease ipv6-activity-revoked absent "$a6"
test "$(timeout 20s docker wait "$held")" = 0
docker logs "$held" > "$evidence/ipv6-dns-held-flow.log" 2>&1
grep -q '^held_flow_echo=2$' "$evidence/ipv6-dns-held-flow.log"
grep -q '^held_flow_blocked$' "$evidence/ipv6-dns-held-flow.log"
docker rm "$held" >/dev/null
held=""
record ipv6_dns_active_flow_revoked
# Sample over two default refresh intervals without client DNS queries.
for attempt in {1..7}; do
  probe deny "$a6"
  activity_lease "ipv6-post-revoke-$attempt" absent "$a6"
  sleep 8
done
probe deny "$a6"
activity_lease ipv6-activity-final absent "$a6"
record ipv6_dns_activity_no_resurrection
dns6_tcp "$v4:53" allowed.karen.test deny
for target in "$b6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
# Explicit reauthorization must recover the previously revoked destination.
api "$token" POST 200 '"status":"ok"' "$domain_allow"
activity_lease ipv6-recovery-before absent "$a6"
dns6_tcp "$v4:53" allowed.karen.test "$a6"
activity_lease ipv6-recovery present "$a6"
probe allow "$a6"
udp allow "$a6"
api "$token" DELETE 200 dropped-observed "$domain_targets"
activity_lease ipv6-recovery-revoked absent "$a6"
probe deny "$a6"
docker stop -t 15 "$egress" >/dev/null
for target in "$a6" "$b6" "$v4"; do
  retry probe allow "$target"
  retry udp allow "$target"
done
record ipv6_dns_activity_final_liveness
record ipv6_dns_activity_complete
# Replacement, not hot rotation. No ordinary workload runs during the
# stopped-service transition; this experiment does not certify a live fence.
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
api "$token" POST 200 '"status":"ok"' "$deny"
probe deny "$a6"
probe deny "$v4"
docker stop -t 15 "$egress" >/dev/null
remove_egress
egress=""
retired_token="$token"
token="$(python -c 'import secrets; print(secrets.token_hex(32))')"
if [[ "${GITHUB_ACTIONS:-}" == true ]]; then printf '::add-mask::%s\n' "$token"; fi
test "$token" != "$retired_token"
export OPENSANDBOX_EGRESS_TOKEN="$token"
egress="$(docker run -d --name "$prefix-rotated-egress" --network "container:$anchor" --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges \
  -e OPENSANDBOX_EGRESS_MODE=dns+nft -e OPENSANDBOX_EGRESS_HTTP_ADDR=127.0.0.1:18080 \
  -e OPENSANDBOX_EGRESS_TOKEN -e "OPENSANDBOX_EGRESS_RULES=$deny" \
  -e "OPENSANDBOX_EGRESS_DNS_UPSTREAM=$v4:15354" "$image")"
retry api "$token" GET 200 '"policy"' ''
rules credential_replacement_initial
api "$retired_token" GET 401 - ''
api "$retired_token" POST 401 - "$allow6"
api "$retired_token" DELETE 401 - "$targets6"
api "" GET 401 - ''
for target in "$a6" "$b6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
record retired_policy_credential_rejected
api "$token" POST 200 '"status":"ok"' "$allow6"
probe allow "$a6"
udp allow "$a6"
api "$retired_token" POST 401 - "$deny"
api "$retired_token" DELETE 401 - "$targets6"
probe allow "$a6"
probe deny "$b6"
probe deny "$v4"
record replacement_policy_credential_authorized
api "$token" DELETE 200 dropped-observed "$targets6"
for target in "$a6" "$b6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
timeout 15s docker run --rm --network "container:$anchor" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" socket-privilege
rules credential_replacement_final
record credential_replacement_complete
# IPv6 inactive lease rotation: current resolver answers A6. Do not
# create application traffic until the original DNS-only deadline passes.
api "$token" POST 200 '"status":"ok"' "$domain_allow"
activity_lease ipv6-rotation-before-a absent "$a6"
activity_lease ipv6-rotation-before-b absent "$b6"
dns6_tcp "$v4:53" allowed.karen.test "$a6"
activity_lease ipv6-rotation-seed-a present "$a6"
docker rm -f "$dns_server" >/dev/null
dns_server=""
dns_server="$(docker run -d --name "$prefix-dual-dns-rotated" --network "container:${endpoints[5]}" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-serve "$b6")"
retry dns6_tcp "$v4:53" allowed.karen.test "$b6"
activity_lease ipv6-rotation-seed-b present "$b6"
record ipv6_dns_lease_rotated_answer
# Same 60-second fixture TTL and 60-second slack as the IPv4 experiment.
# No application traffic or client DNS queries during this observation.
sleep 135
activity_lease ipv6-rotation-expired-a absent "$a6"
activity_lease ipv6-rotation-renewed-b present "$b6"
probe deny "$a6"
udp deny "$a6"
probe allow "$b6"
udp allow "$b6"
probe deny "$v4"
udp deny "$v4"
record ipv6_dns_obsolete_address_expired
record ipv6_dns_stable_address_renewed
api "$token" DELETE 200 dropped-observed "$domain_targets"
activity_lease ipv6-rotation-final-a absent "$a6"
activity_lease ipv6-rotation-final-b absent "$b6"
for target in "$a6" "$b6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
dns6_tcp "$v4:53" allowed.karen.test deny
record ipv6_dns_rotated_grants_revoked
docker stop -t 15 "$egress" >/dev/null
for target in "$a6" "$b6" "$v4"; do
  retry probe allow "$target"
  retry udp allow "$target"
done
retry dns6_tcp "$v4:15354" allowed.karen.test "$b6"
record ipv6_dns_rotation_final_liveness
record ipv6_dns_rotation_complete
# Shared IPv6 destination ownership, reusing the two controlled domain
# names. The rotated resolver now returns B6 for both names.
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
activity_lease ipv6-shared-initial absent "$b6"
api "$token" POST 200 '"status":"ok"' "$both_domains"
dns6_tcp "$v4:53" allowed.karen.test "$b6"
dns6_tcp "$v4:53" denied.karen.test "$b6"
activity_lease ipv6-shared-both present "$b6"
probe allow "$b6"
udp allow "$b6"
# No client DNS query before the partial-withdrawal kernel/readiness
# controls, so a new lookup cannot conceal loss of the surviving owner.
api "$token" POST 200 '"status":"ok"' "$second_domain"
activity_lease ipv6-shared-partial present "$b6"
probe allow "$b6"
udp allow "$b6"
probe deny "$a6"
udp deny "$a6"
probe deny "$v4"
udp deny "$v4"
dns6_tcp "$v4:53" allowed.karen.test deny
record ipv6_dns_shared_owner_preserved
dns6_tcp "$v4:53" denied.karen.test "$b6"
# Explicitly withdraw the final owner; prove both kernel state and traffic.
api "$token" DELETE 200 dropped-observed '["denied.karen.test"]'
activity_lease ipv6-shared-final absent "$b6"
for target in "$a6" "$b6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
dns6_tcp "$v4:53" allowed.karen.test deny
dns6_tcp "$v4:53" denied.karen.test deny
record ipv6_dns_shared_final_owner_revoked
docker stop -t 15 "$egress" >/dev/null
for target in "$a6" "$b6" "$v4"; do
  retry probe allow "$target"
  retry udp allow "$target"
done
retry dns6_tcp "$v4:15354" allowed.karen.test "$b6"
retry dns6_tcp "$v4:15354" denied.karen.test "$b6"
record ipv6_dns_shared_final_liveness
record ipv6_dns_shared_ownership_complete
# IPv6 renewal failure with a reachable resolver returning SERVFAIL.
# Seed B6 without application traffic, then prove expiration and recovery
# with unchanged domain policy and a fresh authorized AAAA resolution.
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
api "$token" POST 200 '"status":"ok"' "$domain_allow"
activity_lease ipv6-failure-before-b absent "$b6"
dns6_tcp "$v4:53" allowed.karen.test "$b6"
activity_lease ipv6-failure-seeded-b present "$b6"
docker rm -f "$dns_server" >/dev/null
dns_server=""
dns_server="$(docker run -d --name "$prefix-dual-dns-servfail" --network "container:${endpoints[5]}" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-serve servfail)"
retry dns6_tcp "$v4:53" allowed.karen.test servfail
dns6_tcp "$v4:53" denied.karen.test deny
probe deny "$a6"
udp deny "$a6"
probe deny "$v4"
udp deny "$v4"
record ipv6_dns_upstream_servfail_propagated
# No client queries or traffic to B6 during the DNS-only lease window.
sleep 135
activity_lease ipv6-failure-expired-b absent "$b6"
probe deny "$b6"
udp deny "$b6"
record ipv6_dns_failed_renewal_expired
docker rm -f "$dns_server" >/dev/null
dns_server=""
dns_server="$(docker run -d --name "$prefix-dual-dns-recovered" --network "container:${endpoints[5]}" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-serve "$a6")"
activity_lease ipv6-failure-before-recovery-a absent "$a6"
probe deny "$a6"
udp deny "$a6"
retry dns6_tcp "$v4:53" allowed.karen.test "$a6"
activity_lease ipv6-failure-recovered-a present "$a6"
probe allow "$a6"
udp allow "$a6"
probe deny "$b6"
udp deny "$b6"
probe deny "$v4"
udp deny "$v4"
record ipv6_dns_authorized_recovery
api "$token" DELETE 200 dropped-observed "$domain_targets"
activity_lease ipv6-failure-final-a absent "$a6"
activity_lease ipv6-failure-final-b absent "$b6"
for target in "$a6" "$b6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
dns6_tcp "$v4:53" allowed.karen.test deny
docker stop -t 15 "$egress" >/dev/null
for target in "$a6" "$b6" "$v4"; do
  retry probe allow "$target"
  retry udp allow "$target"
done
retry dns6_tcp "$v4:15354" allowed.karen.test "$a6"
record ipv6_dns_failure_final_liveness
record ipv6_dns_failure_lease_complete
# Actual IPv6 DNS transport (not just AAAA over IPv4). Use a distinct
# resolver endpoint with IPv6-only listeners, and the existing A6/B6
# application endpoints. The resolver itself must not be application-allowed.
remove_egress
egress=""
docker rm -f "$dns_server" >/dev/null
dns_server=""
id="$(docker run -d --name "$prefix-native6-resolver" --network "$network6" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" serve6)"
endpoints+=("$id")
resolver6="$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.GlobalIPv6Address}}{{end}}' "$id")"
python - "$a6" "$b6" "$resolver6" <<'PY'
import ipaddress, sys
addresses = [ipaddress.IPv6Address(v) for v in sys.argv[1:]]
assert len(set(addresses)) == 3
assert all(not a.is_link_local and not a.is_unspecified for a in addresses)
PY
dns_server="$(docker run -d --name "$prefix-native6-dns" --network "container:$id" "${common[@]}" "${mount[@]}" --entrypoint /canary "$image" dns-serve6 "$a6")"
retry dns6_tcp "[$resolver6]:15354" allowed.karen.test "$a6"
retry dns6_query "[$resolver6]:15354" denied.karen.test "$a6"
retry probe allow "$resolver6"
retry udp allow "$resolver6"
record native_ipv6_dns_upstream_baseline
egress="$(docker run -d --name "$prefix-native6-egress" --network "container:$anchor" --cap-drop ALL --cap-add NET_ADMIN --security-opt no-new-privileges \
  -e OPENSANDBOX_EGRESS_MODE=dns+nft -e OPENSANDBOX_EGRESS_HTTP_ADDR=127.0.0.1:18080 \
  -e OPENSANDBOX_EGRESS_TOKEN -e "OPENSANDBOX_EGRESS_RULES=$deny" \
  -e "OPENSANDBOX_EGRESS_DNS_UPSTREAM=[$resolver6]:15354" "$image")"
retry api "$token" GET 200 '"policy"' ''
retry dns6_tcp "[$resolver6]:53" allowed.karen.test deny
dns6_query "[$resolver6]:53" denied.karen.test deny
for target in "$a6" "$b6" "$resolver6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
record native_ipv6_dns_default_deny
api "$token" POST 200 '"status":"ok"' "$domain_allow"
activity_lease native6-tcp-before absent "$a6"
dns6_tcp "[$resolver6]:53" allowed.karen.test "$a6"
activity_lease native6-tcp-grant present "$a6"
probe allow "$a6"
udp allow "$a6"
api "$token" DELETE 200 dropped-observed "$domain_targets"
activity_lease native6-tcp-revoked absent "$a6"
probe deny "$a6"
record native_ipv6_dns_tcp_authorized
api "$token" POST 200 '"status":"ok"' "$domain_allow"
activity_lease native6-udp-before absent "$a6"
dns6_query "[$resolver6]:53" allowed.karen.test "$a6"
activity_lease native6-udp-grant present "$a6"
probe allow "$a6"
udp allow "$a6"
dns6_query "[$resolver6]:53" denied.karen.test deny
for target in "$b6" "$resolver6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
  activity_lease "native6-cross-${target//:/_}" absent "$target"
done
record native_ipv6_dns_udp_authorized
api "$token" DELETE 200 dropped-observed "$domain_targets"
activity_lease native6-final-revoked absent "$a6"
dns6_tcp "[$resolver6]:53" allowed.karen.test deny
dns6_query "[$resolver6]:53" allowed.karen.test deny
for target in "$a6" "$b6" "$resolver6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
record native_ipv6_dns_revocation
docker stop -t 15 "$egress" >/dev/null
for target in "$a6" "$b6" "$resolver6" "$v4"; do
  retry probe allow "$target"
  retry udp allow "$target"
done
retry dns6_tcp "[$resolver6]:15354" allowed.karen.test "$a6"
retry dns6_query "[$resolver6]:15354" allowed.karen.test "$a6"
record native_ipv6_dns_final_liveness
record native_ipv6_dns_transport_complete
# Dual-stack lifecycle fencing, using the same independently owned inet
# output chain and mixed-family watcher. The prior phase leaves egress
# stopped; resolver and application endpoints are known reachable.
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
api "$token" POST 200 '"status":"ok"' "$deny"
rules dual_lifecycle_initial
watch_start "$a6" "$v4"
before="$(watch_count)"
docker kill "$egress" >/dev/null
test "$(docker inspect -f '{{.State.Running}}' "$egress")" = false
fence_nft -j list table inet opensandbox > "$evidence/nft-dual-unexpected-kill.json"
watch_progress "$before"
probe deny "$a6"
udp deny "$a6"
probe deny "$v4"
udp deny "$v4"
fence_install
fence_read dual_unexpected_restart_pre
docker start "$egress" >/dev/null
retry api "$token" GET 200 '"policy"' ''
api "$token" POST 200 '"status":"ok"' "$deny"
rules dual_unexpected_restarted
fence_read dual_unexpected_restarted
fence_nft delete table inet karen_lab_fence
watch_finish dual_unexpected_kill
# Verify fence overrides both IPv4 and IPv6 otherwise authorized paths.
dual_allow="$(python -c 'import json,sys; print(json.dumps({"defaultAction":"deny","egress":[{"action":"allow","target":v} for v in sys.argv[1:]]}))' "$a6" "$v4")"
api "$token" POST 200 '"status":"ok"' "$dual_allow"
for target in "$a6" "$v4"; do
  probe allow "$target"
  udp allow "$target"
done
fence_install
fence_read dual_installed
for target in "$a6" "$v4"; do
  probe deny "$target"
  udp deny "$target"
done
record dual_independent_fence_overrides_allow
# Graceful and abrupt stop use the same explicit restrictive release rule.
for transition in graceful abrupt; do
  watch_start "$a6" "$v4"
  before="$(watch_count)"
  if [[ "$transition" == graceful ]]; then
    docker stop -t 15 "$egress" >/dev/null
  else
    docker kill "$egress" >/dev/null
  fi
  test "$(docker inspect -f '{{.State.Running}}' "$egress")" = false
  fence_read "dual_${transition}_stopped"
  # Inspect the surviving namespace via the independent fence controller,
  # not the stopped egress container or its best-effort cleanup exit status.
  fence_nft -j list tables > "$evidence/tables-dual-${transition}-stopped.json"
  python - "$evidence/tables-dual-${transition}-stopped.json" "$transition" <<'PY_TABLES'
import json, sys
with open(sys.argv[1]) as f:
    tables = {(t["family"], t["name"]) for x in json.load(f)["nftables"]
              if (t := x.get("table"))}
redirects = {("ip", "opensandbox_dns_redirect"),
             ("ip6", "opensandbox_dns_redirect")}
assert ("inet", "karen_lab_fence") in tables, "independent fence missing"
if sys.argv[2] == "graceful":
    assert not redirects & tables, "native DNS redirect survived graceful stop"
    assert ("inet", "opensandbox") not in tables, "enforcement survived graceful stop"
else:
    assert redirects <= tables, "abrupt stop unexpectedly removed native redirects"
    assert ("inet", "opensandbox") in tables, "abrupt stop lost enforcement"
PY_TABLES
  if [[ "$transition" == graceful ]]; then
    test "$(docker inspect -f '{{.State.ExitCode}}' "$egress")" = 0
    record native_graceful_cleanup_kernel_verified
  else
    test "$(docker inspect -f '{{.State.ExitCode}}' "$egress")" = 137
    record native_abrupt_stale_tables_verified
  fi
  watch_progress "$before"
  for target in "$a6" "$b6" "$resolver6" "$v4"; do
    probe deny "$target"
    udp deny "$target"
  done
  docker start "$egress" >/dev/null
  retry api "$token" GET 200 '"policy"' ''
  api "$token" POST 200 '"status":"ok"' "$deny"
  rules "dual_${transition}_restarted"
  fence_read "dual_${transition}_restarted"
  fence_nft delete table inet karen_lab_fence
  for target in "$a6" "$b6" "$resolver6" "$v4"; do
    probe deny "$target"
    udp deny "$target"
  done
  watch_finish "dual_${transition}_restart"
  if [[ "$transition" == graceful ]]; then
    api "$token" POST 200 '"status":"ok"' "$dual_allow"
    for target in "$a6" "$v4"; do
      probe allow "$target"
      udp allow "$target"
    done
    fence_install
    fence_read dual_abrupt_pre
  fi
done
docker stop -t 15 "$egress" >/dev/null
for target in "$a6" "$b6" "$resolver6" "$v4"; do
  retry probe allow "$target"
  retry udp allow "$target"
done
record dual_lifecycle_final_liveness
record dual_lifecycle_complete
