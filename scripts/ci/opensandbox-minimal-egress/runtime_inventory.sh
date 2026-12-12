#!/usr/bin/env bash
# Lab evidence only. No package removal or production applicability decisions.
set -euo pipefail
image="${1:?candidate image ID}"
output="${2:?inventory output}"
metadata="${3:?compiled file metadata probe}"
test -f "$metadata" && test -x "$metadata"
[[ "$image" =~ ^sha256:[a-f0-9]{64}$ ]]
test "$(docker image inspect --format '{{.Id}}' "$image")" = "$image"
# Execute inventory utilities from the scanned candidate and the one read-only
# compiled metadata fixture. No other host mounts, credentials, network,
# writable root or elevated capabilities.
timeout 90s docker run --rm -i --network none --cap-drop ALL \
  --security-opt no-new-privileges --read-only --user 65534:65534 \
  -v "$metadata:/kws-file-metadata:ro" \
  --entrypoint /bin/sh "$image" -eu -s > "$output" <<'SH'
export LC_ALL=C
printf 'schema=kws.runtime-dependency-inventory.v1\n'
printf 'scope=declared_roots_loader_resolution_and_targeted_file_metadata_not_runtime_reachability\n'
owner() {
    # Debian usrmerge may register either spelling; do not pretend a lookup
    # miss is evidence that a file has no owning package.
    path="$1"
    if dpkg-query -S "$path" 2>/dev/null; then return; fi
    case "$path" in
        /usr/lib/*|/usr/bin/*|/usr/sbin/*) alternate="${path#/usr}" ;;
        /lib/*|/bin/*|/sbin/*) alternate="/usr$path" ;;
        *) alternate="$path" ;;
    esac
    if [ "$alternate" != "$path" ] && dpkg-query -S "$alternate" 2>/dev/null; then return; fi
    printf 'owner_unresolved=%s\n' "$path"
}
inspect_root() {
    role="$1"; root="$2"
    test -x "$root"
    resolved="$(readlink -f "$root")"
    test -f "$resolved"
    printf '\nroot=%s role=%s resolved=%s\n' "$root" "$role" "$resolved"
    sha256sum "$resolved"
    owner "$resolved"
    # ldd is used only on the locally built, scanned candidate in this
    # isolated container. Record loader-resolved paths, including transitives.
    set +e
    dependencies="$(ldd "$resolved" 2>&1)"
    status=$?
    set -e
    printf 'loader_status=%s\n%s\n' "$status" "$dependencies"
    if [ "$status" -ne 0 ]; then
        case "$dependencies" in
            *"not a dynamic executable"*|*"statically linked"*) ;;
            *) return 1 ;;
        esac
    fi
    if printf '%s\n' "$dependencies" | grep -F 'not found'; then return 1; fi
    printf '%s\n' "$dependencies" | awk '{for(i=1;i<=NF;i++) if($i ~ /^\//) print $i}' |
        sort -u | while IFS= read -r library; do
            test -f "$library"
            printf 'library=%s\n' "$library"
            owner "$library"
        done
}
printf 'installed_packages_begin\n'
dpkg-query -W -f='${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n'
printf 'installed_packages_end\n'
inspect_root candidate_entrypoint /opt/opensandbox-egress/egress
# Require actual absence, not merely omission from the declared roots.
# dpkg-query can report residual config entries, so inspect installed status.
installed="$(dpkg-query -W -f='${db:Status-Status}\n' iptables 2>/dev/null || true)"
test "$installed" != installed
for command in iptables ip6tables iptables-save iptables-restore ip6tables-save ip6tables-restore \
    iptables-nft ip6tables-nft iptables-legacy ip6tables-legacy xtables-nft-multi xtables-legacy-multi; do
    if command -v "$command" >/dev/null 2>&1; then
        printf 'unexpected_legacy_executable=%s\n' "$command" >&2
        exit 1
    fi
    for prefix in /bin /sbin /usr/bin /usr/sbin; do
        test ! -e "$prefix/$command"
        test ! -L "$prefix/$command"
    done
done
printf 'legacy_xtables_package_and_executables_absent\n'
# procps is a dependency of the inactive supervisor cleanup hook, not a qualified runtime requirement.
procps_status="$(dpkg-query -W -f='${db:Status-Status}\n' procps 2>/dev/null || true)"
test "$procps_status" != installed
for command in pkill pgrep ps sysctl vmstat top free uptime watch; do
    if command -v "$command" >/dev/null 2>&1; then
        printf 'unexpected_procps_executable=%s\n' "$command" >&2
        exit 1
    fi
    for prefix in /bin /sbin /usr/bin /usr/sbin; do
        test ! -e "$prefix/$command"
        test ! -L "$prefix/$command"
    done
done
printf 'procps_package_and_selected_executables_absent\n'
# The strict native profile must qualify without iproute2 utilities.
iproute_status="$(dpkg-query -W -f='${db:Status-Status}\n' iproute2 2>/dev/null || true)"
test "$iproute_status" != installed
for command in ip ss tc bridge rtmon nstat lnstat rtacct routel ip-tunnel tipc devlink rdma vdpa; do
    if command -v "$command" >/dev/null 2>&1; then
        printf 'unexpected_iproute2_executable=%s\n' "$command" >&2
        exit 1
    fi
    for prefix in /bin /sbin /usr/bin /usr/sbin; do
        test ! -e "$prefix/$command"
        test ! -L "$prefix/$command"
    done
done
printf 'iproute2_package_and_selected_executables_absent\n'
inspect_root candidate_network_tool "$(command -v nft)"
inspect_root bundled_not_qualified /opt/opensandbox-egress/supervisor
inspect_root bundled_not_qualified /opt/opensandbox-egress/egress-trace
inspect_root lab_anchor /bin/sleep
inspect_root lab_shell /bin/sh
printf 'cleanup_script=present_not_execution_proven\n'
test -f /opt/opensandbox-egress/cleanup.sh
sha256sum /opt/opensandbox-egress/cleanup.sh
# Record exact source-package inventory and actual relevant files. Package
# labels are not evidence that all binaries contain affected code.
printf 'util_linux_source_inventory_begin\n'
package_records="$(dpkg-query -W -f='${db:Status-Status}\t${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n')"
util_records="$(printf '%s\n' "$package_records" | awk -F '\t' '$1=="installed" && $4=="util-linux"')"
test -n "$util_records"
printf '%s\n' "$util_records"
util_packages="$(printf '%s\n' "$util_records" | cut -f2)"
inspect_metadata() (
    candidate="$1"
    if [ ! -e "$candidate" ] && [ ! -L "$candidate" ]; then
        printf 'path_not_observed=%s\n' "$candidate"
        return
    fi
    if [ -L "$candidate" ]; then
        printf 'symlink=%s target=%s\n' "$candidate" "$(readlink "$candidate")"
    fi
    resolved="$(readlink -f "$candidate")"
    if [ -d "$resolved" ]; then return; fi
    test -f "$resolved"
    printf 'metadata_path=%s resolved=%s\n' "$candidate" "$resolved"
    /kws-file-metadata "$resolved"
    owner "$resolved"
)
for package in $util_packages; do
    printf 'util_linux_manifest_package=%s\n' "$package"
    manifest="$(dpkg-query -L "$package")"
    test -n "$manifest"
    while IFS= read -r candidate; do
        case "$candidate" in
            /bin/*|/sbin/*|/usr/bin/*|/usr/sbin/*|/lib/*|/usr/lib/*)
                inspect_metadata "$candidate" ;;
        esac
    done <<EOF
$manifest
EOF
done
# Explicit path observations complement package manifests (including aliases
# and files not registered to the source package). Not a global absence claim.
for command in mount umount nsenter unshare findmnt mountpoint; do
    if target="$(command -v "$command")"; then
        printf 'advisory_command=%s path=%s\n' "$command" "$target"
        inspect_metadata "$target"
        inspect_root advisory_executable "$target"
    else
        printf 'advisory_command_not_on_path=%s\n' "$command"
    fi
    for prefix in /bin /sbin /usr/bin /usr/sbin /usr/local/bin /usr/local/sbin; do
        inspect_metadata "$prefix/$command"
    done
done
for config in /etc/fstab /etc/fstab.d /etc/mtab /etc/mtab.d /etc/filesystems /etc/mount /etc/mount.conf; do
    if [ -e "$config" ] || [ -L "$config" ]; then
        stat -c 'mount_configuration=%n mode=%a uid=%u gid=%g type=%F' "$config"
    else
        printf 'mount_configuration_not_observed=%s\n' "$config"
    fi
done
# Package necessity evidence only: actual candidate dpkg relationship fields
# and one offline APT simulation. Never change the package database.
printf 'package_relationships_begin\n'
dpkg-query -W -f='${db:Status-Status}\t${binary:Package}\t${Version}\t${Essential}\t${Protected}\t${Pre-Depends}\t${Depends}\n'
printf 'package_relationships_end\n'
status_before="$(sha256sum /var/lib/dpkg/status)"
printf 'mount_package_state_begin\n'
dpkg-query -W -f='${binary:Package}\t${Version}\t${Essential}\t${Protected}\t${db:Status-Status}\n' mount
printf 'mount_package_state_end\n'
# Simulation is deliberately not a qualification waiver. A nonzero solver
# result is evidence of a blocked/unavailable plan, not permission to force.
printf 'mount_removal_simulation_begin\n'
if plan="$(apt-get --simulate --no-auto-remove remove mount 2>&1)"; then
    printf 'solver_exit=0\n%s\n' "$plan"
    # Preserve all solver actions; no automatic removal or eligibility claim.
    printf 'mount_removal_simulation_status=plan_requires_review\n'
else
    result=$?
    printf 'solver_exit=%s\n%s\n' "$result" "$plan"
    printf 'mount_removal_simulation_status=blocked_or_unavailable\n'
fi
printf 'mount_removal_simulation_end\n'
test "$(sha256sum /var/lib/dpkg/status)" = "$status_before"
printf 'package_database_unchanged_after_simulation\n'
printf 'util_linux_source_inventory_complete\n'
printf 'runtime_inventory_complete\n'
SH
grep -qx 'runtime_inventory_complete' "$output"
grep -qx 'util_linux_source_inventory_complete' "$output"
grep -qx 'package_database_unchanged_after_simulation' "$output"
printf 'runtime_dependency_inventory_complete\n'
