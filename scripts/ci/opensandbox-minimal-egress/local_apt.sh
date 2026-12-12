# Shared offline local-file acquisition policy for the admission lab.
# The enclosing Docker build has network=none. No archive repositories,
# pre-existing lists, or cached packages may participate in the transaction.
init_local_apt() {
    mkdir -p "$1/sources" "$1/lists/partial" "$1/archives/partial"
    : > "$1/sources.list"
}
local_apt() {
    local_state="$1"
    shift
    apt-get -o "Dir::Etc::sourcelist=$local_state/sources.list" \
        -o "Dir::Etc::sourceparts=$local_state/sources" \
        -o "Dir::State::lists=$local_state/lists" \
        -o "Dir::Cache::archives=$local_state/archives" \
        -o 'Dir::Cache::pkgcache=' -o 'Dir::Cache::srcpkgcache=' \
        --no-remove --no-auto-remove --no-install-recommends "$@"
}
