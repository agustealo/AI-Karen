#!/bin/bash

# SearXNG Upgrade Workflow Script
#
# Handles SearXNG upgrades with image version pinning, configuration backup,
# validation, service restart, and post-upgrade verification.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# Color codes
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

info()    { echo -e "${BLUE}[INFO]${NC} $1"; }
success() { echo -e "${GREEN}[OK]${NC} $1"; }
warning() { echo -e "${YELLOW}[WARN]${NC} $1"; }
error()   { echo -e "${RED}[ERROR]${NC} $1"; }

# Configuration
SEARXNG_DIR="$PROJECT_ROOT/docker/searxng"
SETTINGS_FILE="$SEARXNG_DIR/settings.yml"
COMPOSE_FILE="$PROJECT_ROOT/docker-compose.yml"

# Default pinned image digest (update deliberately, never float on :latest)
DEFAULT_IMAGE="searxng/searxng@sha256:4b11b50bcc66a0967be484e1b6a00959384388f50840c8ccdb215945b2cea7dd"

usage() {
    echo "Usage: $0 [OPTIONS]"
    echo ""
    echo "Options:"
    echo "  --image IMAGE   Pin SearXNG to a specific image (name@digest recommended)"
    echo "  --backup        Only back up the current configuration, then exit"
    echo "  --validate      Only validate configuration, then exit"
    echo "  --help          Show this help message"
}

load_env() {
    if [[ -f "$PROJECT_ROOT/.env" ]]; then
        # shellcheck disable=SC1091
        set -a; source "$PROJECT_ROOT/.env"; set +a
        info "Loaded environment from .env"
    else
        warning "No .env file found, using defaults"
    fi
}

check_prerequisites() {
    info "Checking prerequisites..."
    command -v docker >/dev/null 2>&1 || { error "Docker is not installed"; exit 1; }
    docker compose version >/dev/null 2>&1 || { error "Docker Compose is not available"; exit 1; }
    [[ -f "$COMPOSE_FILE" ]] || { error "Docker Compose file not found: $COMPOSE_FILE"; exit 1; }
    success "Prerequisites satisfied"
}

backup_config() {
    info "Backing up current configuration..."
    local backup_dir="$SEARXNG_DIR/backup-$(date +%Y%m%d_%H%M%S)"
    mkdir -p "$backup_dir"

    for f in "$SETTINGS_FILE" "$SEARXNG_DIR/settings.governed.yml"; do
        [[ -f "$f" ]] && cp "$f" "$backup_dir/" && info "Backed up: $(basename "$f")"
    done

    if [[ -f "$PROJECT_ROOT/.env" ]]; then
        grep -E "^(SEARXNG|KAREN_LOCAL_ONLY)" "$PROJECT_ROOT/.env" > "$backup_dir/env-searxng.txt" || true
    fi

    success "Configuration backed up to: $backup_dir"
    echo "$backup_dir"
}

update_docker_image() {
    local image="${1:-$DEFAULT_IMAGE}"
    info "Pinning SearXNG image to: $image"

    if grep -q "image: \${SEARXNG_IMAGE" "$COMPOSE_FILE"; then
        # docker-compose.yml reads the image from SEARXNG_IMAGE
        if grep -q "^SEARXNG_IMAGE=" "$PROJECT_ROOT/.env"; then
            sed -i "s|^SEARXNG_IMAGE=.*|SEARXNG_IMAGE=$image|" "$PROJECT_ROOT/.env"
            success "Updated SEARXNG_IMAGE in .env"
        else
            echo "SEARXNG_IMAGE=$image" >> "$PROJECT_ROOT/.env"
            success "Added SEARXNG_IMAGE to .env"
        fi
    else
        sed -i "s|image: searxng/searxng.*|image: $image|" "$COMPOSE_FILE"
        success "Updated image in docker-compose.yml"
    fi
}

validate_config() {
    info "Validating configuration..."

    [[ -f "$SETTINGS_FILE" ]] || { error "Settings file not found: $SETTINGS_FILE"; return 1; }

    if grep -q "limiter: true" "$SETTINGS_FILE"; then
        warning "limiter is enabled but this stack has no Valkey; set limiter: false or deploy Valkey"
    fi

    if grep -qE '\$\{[A-Z_]+[:}]' "$SETTINGS_FILE"; then
        warning "Unresolved \${VAR} placeholders found; SearXNG does not interpolate env vars in settings.yml"
    fi

    local required_vars=("SEARXNG_SECRET")
    for var in "${required_vars[@]}"; do
        [[ -n "${!var:-}" ]] || warning "Missing recommended environment variable: $var"
    done

    success "Configuration validation completed"
}

verify_upgrade() {
    info "Verifying upgrade..."
    local base_url="${SEARXNG_BASE_URL:-http://localhost:8088}"

    local timeout=45 elapsed=0
    while (( elapsed < timeout )); do
        if curl -fsS "$base_url/healthz" >/dev/null 2>&1; then
            success "SearXNG is healthy"
            break
        fi
        sleep 3; elapsed=$((elapsed + 3))
    done
    (( elapsed < timeout )) || { error "SearXNG failed to become healthy within ${timeout}s"; return 1; }

    local response
    response=$(curl -fsS "$base_url/search" --data-urlencode "q=upgrade verification" --data-urlencode "format=json" || echo "")
    if [[ -n "$response" ]]; then
        local result_count unresponsive_count
        result_count=$(echo "$response" | jq -r '.results | length' 2>/dev/null || echo 0)
        unresponsive_count=$(echo "$response" | jq -r '(.unresponsive_engines // []) | length' 2>/dev/null || echo 0)
        success "Search returned ${result_count} results (${unresponsive_count} unresponsive engines)"
        (( result_count > 0 )) || { warning "Search returned no results"; return 1; }
    else
        error "Search verification request failed"
        return 1
    fi
}

main() {
    local custom_image="" backup_only=false validate_only=false

    while [[ $# -gt 0 ]]; do
        case $1 in
            --image)    custom_image="$2"; shift 2 ;;
            --backup)   backup_only=true; shift ;;
            --validate) validate_only=true; shift ;;
            --help|-h)  usage; exit 0 ;;
            *)          error "Unknown option: $1"; usage; exit 1 ;;
        esac
    done

    echo "SearXNG Upgrade Workflow"
    echo "========================"
    echo ""

    load_env
    check_prerequisites

    local backup_dir
    backup_dir=$(backup_config)
    [[ "$backup_only" == true ]] && exit 0

    update_docker_image "$custom_image"
    validate_config
    [[ "$validate_only" == true ]] && exit 0

    info "Recreating SearXNG service..."
    docker compose up -d --force-recreate searxng

    if verify_upgrade; then
        success "Upgrade completed successfully"
        echo "Backup location: $backup_dir"
    else
        error "Upgrade verification failed; inspect: docker compose logs searxng"
        echo "Roll back by restoring: $backup_dir"
        exit 1
    fi
}

main "$@"
