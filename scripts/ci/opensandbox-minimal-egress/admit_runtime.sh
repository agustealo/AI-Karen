#!/bin/sh
# Only in a disposable image build, with read-only reviewed package context.
set -eu
export LC_ALL=C DEBIAN_FRONTEND=noninteractive
validate_plan() {
    awk -v arch="$2" '
        NR==FNR { old[$1]=$2; new[$1]=$3; next }
        $1=="Remv" || $1=="Purg" { bad=1 }
        $1=="Inst" || $1=="Conf" {
            name=$2
            sub(":" arch "$","",name)
            if (!(name in old)) { bad=1; next }
            if ($1=="Inst") {
                if (++inst[name]!=1 || $3!="[" old[name] "]" || $4!="(" new[name]) bad=1
            } else {
                if (++conf[name]!=1 || $3!="(" new[name]) bad=1
            }
        }
        END {
            for (name in old) if(inst[name]!=1 || conf[name]!=1) bad=1
            exit bad ? 1 : 0
        }
    ' "$1" -
}
if [ "$#" -eq 3 ] && [ "$1" = --validate-plan ]; then
    validate_plan "$2" "$3"
    exit
fi
# Nonmutating test mode shares the exact argument construction used by APT.
mode=install
if [ "$#" -eq 2 ] && [ "$1" = --package-paths ]; then
    mode=paths
    shift
fi
test "$#" -eq 1
dir="$(cd "$1" && pwd -P)"
case "$dir" in /*) ;; *) exit 1;; esac
set -- "$dir"/*.deb
test "$#" -eq 8
for deb in "$@"; do
    test -f "$deb"
    test ! -L "$deb"
done
if [ "$mode" = paths ]; then
    printf '%s\n' "$@"
    exit
fi
test "$(id -u)" -eq 0
test ! -d /run/systemd/system
arch="$(dpkg --print-architecture)"
case "$arch" in amd64|arm64) ;; *) exit 1;; esac
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
chmod 755 "$work"
. "$(dirname "$0")/local_apt.sh"
init_local_apt "$work/apt"
cd "$dir"
test "$(wc -l < versions.tsv)" -eq 8
test "$(wc -l < SHA256SUMS)" -eq 8
# Bind the checksum manifest to every exact APT input filename.
for deb in "$@"; do printf '%s\n' "${deb##*/}"; done > "$work/filenames"
awk 'NF!=2 || length($1)!=64 || $1 !~ /^[0-9a-f]+$/ { bad=1 } {print $2} END {exit bad?1:0}' SHA256SUMS > "$work/checksum-names"
sort "$work/filenames" > "$work/expected-names"
sort "$work/checksum-names" > "$work/actual-names"
cmp "$work/expected-names" "$work/actual-names"
sha256sum -c SHA256SUMS
# Validate the package identities independently of the staged filenames.
for deb in "$@"; do
    name="$(dpkg-deb -f "$deb" Package)"
    version="$(dpkg-deb -f "$deb" Version)"
    test "$(dpkg-deb -f "$deb" Architecture)" = "$arch"
    printf '%s\t%s\n' "$name" "$version"
done > "$work/debs-unsorted"
sort "$work/debs-unsorted" > "$work/debs"
cut -f1,3 versions.tsv | sort > "$work/targets"
cmp "$work/debs" "$work/targets"
installed() {
    dpkg-query -W -f='${db:Status-Status}\t${Package}\t${Version}\t${Essential}\t${Protected}\t${source:Package}\t${source:Version}\n' > "$work/status"
    awk -F '\t' '$1=="installed" {print $2 "\t" $3 "\t" $4 "\t" $5 "\t" $6 "\t" $7}' "$work/status" | sort
}
check_clean() {
    dpkg --audit > "$work/audit"
    test ! -s "$work/audit"
    local_apt_check "$work/apt"
    test ! -d /run/systemd/system
    test "$(dpkg-query -W -f='${db:Status-Status}' mount 2>/dev/null || true)" != installed
    for command in mount umount; do
        if command -v "$command" >/dev/null 2>&1; then exit 1; fi
        for prefix in /bin /sbin /usr/bin /usr/sbin /usr/local/bin /usr/local/sbin; do
            test ! -e "$prefix/$command"
            test ! -L "$prefix/$command"
        done
    done
}
config_evidence() {
    for path in /etc/pam.d/login /etc/pam.d/su /etc/pam.d/su-l /etc/pam.d/runuser /etc/pam.d/runuser-l \
        /etc/fstab /etc/mtab /etc/alternatives/pager /etc/systemd/system/timers.target.wants/fstrim.timer; do
        if [ -L "$path" ]; then
            printf 'config_link=%s target=%s\n' "$path" "$(readlink "$path")"
        elif [ -f "$path" ]; then
            stat -c 'config=%n mode=%a uid=%u gid=%g' "$path"
            sha256sum "$path"
        else
            printf 'config_absent=%s\n' "$path"
        fi
    done
}
check_clean
installed > "$work/before"
# Derive the complete expected post-transaction installed set. Require that
# exactly the eight reviewed packages comprise the original util-linux family.
awk -F '\t' '
    NR==FNR { old[$1]=$2; new[$1]=$3; sourceold[$1]=$4; sourcenew[$1]=$5; next }
    {
        if ($1 in old) {
            if (++seen[$1]!=1 || $2!=old[$1] || $5!="util-linux" || $6!=sourceold[$1]) bad=1
            print $1 "\t" new[$1] "\t" $3 "\t" $4 "\t" $5 "\t" sourcenew[$1]
        } else {
            if ($5=="util-linux") bad=1
            print
        }
    }
    END { for (p in old) if(seen[p]!=1) bad=1; exit bad?1:0 }
' versions.tsv "$work/before" > "$work/expected"
printf 'installed_before_begin\n'; cat "$work/before"; printf 'installed_before_end\n'
printf 'configuration_before_begin\n'; config_evidence; printf 'configuration_before_end\n'
local_apt_install "$work/apt" --simulate install "$@" > "$work/plan"
cat "$work/plan"
validate_plan versions.tsv "$arch" < "$work/plan"
local_apt_install "$work/apt" -y install "$@"
installed > "$work/after"
cmp "$work/expected" "$work/after"
check_clean
printf 'installed_after_begin\n'; cat "$work/after"; printf 'installed_after_end\n'
printf 'configuration_after_begin\n'; config_evidence; printf 'configuration_after_end\n'
test "$(wc -l < payload.tsv)" -eq 5
while IFS="$(printf '\t')" read -r path mode uid gid digest; do
    test -f "$path"
    test ! -L "$path"
    test "$(stat -c '%a %u %g' "$path")" = "$mode $uid $gid"
    printf '%s  %s\n' "$digest" "$path" | sha256sum -c -
    stat -c 'executable_or_library=%n mode=%a uid=%u gid=%g' "$path"
done < payload.tsv
printf 'reviewed_runtime_eight_package_upgrade_verified\n'
