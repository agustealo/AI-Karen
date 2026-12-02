#!/bin/bash

# SearXNG Upgrade Workflow
# 
# This script manages SearXNG upgrades with proper version pinning,
# change detection, and validation.
#
# Usage:
#   ./scripts/searxng-upgrade.sh [version|check|rollback]
#
# Commands:
#   version - Show current and available versions
#   check   - Check for upgrades and show changes
#   upgrade - Perform upgrade to latest stable version
#   rollback - Rollback to previous version

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../" && pwd)"
SEARXNG_DIR="$PROJECT_ROOT/docker/searxng"
COMPOSE_FILE="$PROJECT_ROOT/docker-compose.yml"
ENV_FILE="$PROJECT_ROOT/.env"

# Color codes for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Configuration
CURRENT_IMAGE=""
CURRENT_DIGEST=""
PINNED_DIGEST="sha256:4b11b50bcc66a0967be484e1b6a00959384388f50840c8ccdb215945b2cea7dd"
BACKUP_DIR="$PROJECT_ROOT/backups/searxng"
LOG_FILE="$PROJECT_ROOT/logs/searxng-upgrade.log"

# Logging function
log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG_FILE"
}

error() {
    echo -e "${RED}[ERROR]${NC} $1" | tee -a "$LOG_FILE"
    exit 1
}

info() {
    echo -e "${BLUE}[INFO]${NC} $1" | tee -a "$LOG_FILE"
}

success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1" | tee -a "$LOG_FILE"
}

warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1" | tee -a "$LOG_FILE"
}

# Initialize backup directory
mkdir -p "$BACKUP_DIR" "$PROJECT_ROOT/logs"

# Load current configuration
load_current_config() {
    if [[ -f "$ENV_FILE" ]]; then
        CURRENT_IMAGE=$(grep "^SEARXNG_IMAGE=" "$ENV_FILE" | cut -d'=' -f2 || echo "")
        CURRENT_DIGEST=$(echo "$CURRENT_IMAGE" | grep -o 'sha256:[a-f0-9]\+' || echo "")
    fi
}

# Get latest SearXNG version information
get_latest_version() {
    local api_url="https://api.github.com/repos/searxng/searxng/releases/latest"
    local response
    
    if command -v curl >/dev/null 2>&1; then
        response=$(curl -s "$api_url")
    elif command -v wget >/dev/null 2>&1; then
        response=$(wget -q -O - "$api_url")
    else
        error "Neither curl nor wget is available"
    fi
    
    echo "$response" | jq -r '.tag_name // empty' | sed 's/^v//'
}

# Get image digest for a specific version
get_image_digest() {
    local version="$1"
    local image="searxng/searxng:$version"
    
    # Try to get digest from Docker Hub
    if command -v curl >/dev/null 2>&1; then
        local manifest
        manifest=$(curl -s "https://registry.hub.docker.com/v2/repositories/searxng/searxng/tags/$version" | jq -r '.images[0].digest // empty' 2>/dev/null || echo "")
        if [[ -n "$manifest" ]]; then
            echo "sha256:${manifest#sha256:}"
            return
        fi
    fi
    
    # Fallback: pull image and get digest
    warning "Falling back to local digest check for version $version"
    if docker pull "$image" >/dev/null 2>&1; then
        docker image inspect "$image" --format='{{.Id}}' | cut -d: -f2
    else
        error "Failed to get digest for version $version"
    fi
}

# Check for configuration changes
check_config_changes() {
    local old_config="$1"
    local new_config="$2"
    
    if ! diff -q "$old_config" "$new_config" >/dev/null 2>&1; then
        info "Configuration changes detected:"
        diff -u "$old_config" "$new_config" | tee -a "$LOG_FILE"
        return 0
    else
        info "No configuration changes detected"
        return 1
    fi
}

# Backup current configuration
backup_current_config() {
    local timestamp=$(date '+%Y%m%d_%H%M%S')
    local backup_path="$BACKUP_DIR/searxng-config-$timestamp"
    
    info "Backing up current configuration to $backup_path"
    
    mkdir -p "$backup_path"
    cp -r "$SEARXNG_DIR" "$backup_path/settings.yml" "$backup_path/" 2>/dev/null || true
    cp "$ENV_FILE" "$backup_path/.env" 2>/dev/null || true
    cp "$COMPOSE_FILE" "$backupPath/docker-compose.yml" 2>/dev/null || true
    
    # Backup current container state
    docker compose ps --filter "name=searxng" --format "table {{.Name}}\t{{.Status}}" > "$backupPath/container-status.txt" 2>/dev/null || true
    
    echo "$backup_path"
}

# Validate search functionality
validate_search_functionality() {
    info "Validating search functionality..."
    
    local max_attempts=30
    local attempt=1
    local success=false
    
    while [[ $attempt -le $max_attempts ]]; do
        if curl -fsS "http://localhost:8088/healthz" >/dev/null 2>&1; then
            info "Health check passed"
            
            # Test basic search
            if curl -fsSG "http://localhost:8088/search" \
                --data-urlencode "q=test" \
                --data-urlencode "format=json" | jq -e '.results' >/dev/null 2>&1; then
                success=true
                break
            fi
        fi
        
        info "Waiting for search service... (attempt $attempt/$max_attempts)"
        sleep 2
        ((attempt++))
    done
    
    if [[ "$success" == "true" ]]; then
        success "Search functionality validation passed"
        return 0
    else
        error "Search functionality validation failed after $max_attempts attempts"
        return 1
    fi
}

# Check engine registration
check_engine_registration() {
    info "Checking engine registration status..."
    
    local test_results=$(curl -fsSG "http://localhost:8088/search" \
        --data-urlencode "q=test" \
        --data-urlencode "format=json" 2>/dev/null || echo "")
    
    if [[ -n "$test_results" ]]; then
        local unresponsive_engines=$(echo "$test_results" | jq -r '.unresponsive_engines // empty' | wc -l)
        
        if [[ "$unresponsive_engines" -gt 0 ]]; then
            warning "Found $unresponsive_engines unresponsive engines"
            echo "$test_results" | jq -r '.unresponsive_engines[] | "\(.[0]): \(.[1])"' | tee -a "$LOG_FILE"
        else
            success "All engines registered successfully"
        fi
    else
        warning "Could not verify engine registration"
    fi
}

# Main command handlers
cmd_version() {
    load_current_config
    
    echo "SearXNG Version Information"
    echo "============================"
    echo "Current image: ${CURRENT_IMAGE:-Not configured}"
    echo "Current digest: ${CURRENT_DIGEST:-Not configured}"
    echo "Pinned digest: $PINNED_DIGEST"
    
    local latest_version
    latest_version=$(get_latest_version)
    if [[ -n "$latest_version" ]]; then
        echo "Latest available version: $latest_version"
        
        if command -v docker >/dev/null 2>&1; then
            local latest_digest
            latest_digest=$(get_image_digest "$latest_version")
            echo "Latest digest: $latest_digest"
            
            if [[ "$CURRENT_DIGEST" == "$latest_digest" ]]; then
                echo "Status: ${GREEN}Up to date${NC}"
            else
                echo "Status: ${YELLOW}Update available${NC}"
            fi
        fi
    else
        warning "Could not fetch latest version information"
    fi
}

cmd_check() {
    load_current_config
    
    echo "SearXNG Upgrade Check"
    echo "====================="
    
    if [[ -z "$CURRENT_IMAGE" ]]; then
        warning "SearXNG not configured"
        return 1
    fi
    
    # Check current service status
    echo "Current service status:"
    docker compose ps --filter "name=searxng" --format "table {{.Name}}\t{{.Status}}" 2>/dev/null || echo "Service not running"
    
    # Check for version updates
    local latest_version
    latest_version=$(get_latest_version)
    if [[ -n "$latest_version" ]]; then
        echo ""
        echo "Version information:"
        echo "Current: ${CURRENT_IMAGE}"
        echo "Latest: searxng/searxng:$latest_version"
        
        # Check if current version is pinned
        if [[ "$CURRENT_IMAGE" == *"$PINNED_DIGEST" ]]; then
            echo "Status: ${GREEN}Pinned version${NC}"
        else
            echo "Status: ${YELLOW}Floating tag - upgrade recommended${NC}"
        fi
    fi
    
    # Check search functionality
    echo ""
    echo "Functionality check:"
    if curl -fsS "http://localhost:8088/healthz" >/dev/null 2>&1; then
        success "Service is healthy"
        
        # Test search
        if curl -fsSG "http://localhost:8088/search" \
            --data-urlencode "q=test" \
            --data-urlencode "format=json" | jq -e '.results' >/dev/null 2>&1; then
            success "Search functionality working"
            check_engine_registration
        else
            warning "Search functionality issues detected"
        fi
    else
        error "Service is not healthy"
    fi
}

cmd_upgrade() {
    load_current_config
    
    if [[ -z "$CURRENT_IMAGE" ]]; then
        error "SearXNG not configured. Please check your .env file"
    fi
    
    echo "SearXNG Upgrade"
    echo "==============="
    
    # Get latest version
    local latest_version
    latest_version=$(get_latest_version)
    if [[ -z "$latest_version" ]]; then
        error "Could not fetch latest version information"
    fi
    
    local latest_digest
    latest_digest=$(get_image_digest "$latest_version")
    
    echo "Upgrade summary:"
    echo "  From: $CURRENT_IMAGE"
    echo "  To: searxng/searxng:$latest_version ($latest_digest)"
    
    if [[ "$CURRENT_DIGEST" == "$latest_digest" ]]; then
        echo "Status: ${GREEN}Already at latest version${NC}"
        return 0
    fi
    
    # Ask for confirmation
    read -p "Proceed with upgrade? (y/N): " -n 1 -r
    echo
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        info "Upgrade cancelled"
        return 0
    fi
    
    # Backup current configuration
    local backup_path
    backup_path=$(backup_current_config)
    info "Configuration backed up to: $backup_path"
    
    # Update .env file
    info "Updating .env file with new image version"
    sed -i.bak "s|^SEARXNG_IMAGE=.*|SEARXNG_IMAGE=searxng/searxng@$latest_digest|" "$ENV_FILE"
    
    # Recreate SearXNG container
    info "Recreating SearXNG container..."
    docker compose up -d --no-deps --force-recreate searxng
    
    # Wait for service to be ready
    info "Waiting for service to be ready..."
    sleep 10
    
    # Validate functionality
    if validate_search_functionality; then
        success "Upgrade completed successfully"
        info "Backup available at: $backup_path"
        
        # Log the upgrade
        log "UPGRADE COMPLETED: $CURRENT_IMAGE -> searxng/searxng:$latest_digest"
    else
        error "Upgrade validation failed"
        
        # Offer rollback
        read -p "Attempt rollback? (Y/n): " -n 1 -r
        echo
        if [[ ! $REPLY =~ ^[Nn]$ ]]; then
            info "Attempting rollback..."
            rollback_to_version "$backup_path"
        else
            error "Manual rollback required. Backup available at: $backup_path"
        fi
    fi
}

cmd_rollback() {
    if [[ $# -eq 0 ]]; then
        echo "Available rollbacks:"
        ls -1 "$BACKUP_DIR" | grep -E 'searxng-config-[0-9]{8}_[0-9]{6}' | sort -r | head -10
        return 0
    fi
    
    local backup_path="$BACKUP_DIR/$1"
    if [[ ! -d "$backup_path" ]]; then
        error "Backup not found: $backup_path"
    fi
    
    rollback_to_version "$backup_path"
}

rollback_to_version() {
    local backup_path="$1"
    
    echo "Rollback to: $backup_path"
    read -p "Proceed with rollback? (y/N): " -n 1 -r
    echo
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        info "Rollback cancelled"
        return 0
    fi
    
    info "Restoring configuration from backup..."
    
    # Restore configuration files
    if [[ -f "$backup_path/.env" ]]; then
        cp "$backup_path/.env" "$ENV_FILE"
        info "Restored .env file"
    fi
    
    if [[ -d "$backup_path/settings.yml" ]]; then
        cp "$backup_path/settings.yml" "$SEARXNG_DIR/"
        info "Restored settings.yml"
    fi
    
    # Recreate container
    info "Recreating SearXNG container..."
    docker compose up -d --no-deps --force-recreate searxng
    
    # Wait and validate
    sleep 10
    if validate_search_functionality; then
        success "Rollback completed successfully"
        log "ROLLBACK COMPLETED: Restored from $backup_path"
    else
        error "Rollback validation failed"
    fi
}

# Main script logic
main() {
    case "${1:-}" in
        "version")
            cmd_version
            ;;
        "check")
            cmd_check
            ;;
        "upgrade")
            cmd_upgrade
            ;;
        "rollback")
            cmd_rollback "${2:-}"
            ;;
        *)
            echo "SearXNG Upgrade Workflow"
            echo "========================="
            echo ""
            echo "Usage: $0 <command>"
            echo ""
            echo "Commands:"
            echo "  version   - Show current and available versions"
            echo "  check     - Check for upgrades and validate current state"
            echo "  upgrade   - Perform upgrade to latest stable version"
            echo "  rollback  - Rollback to previous version"
            echo ""
            echo "Examples:"
            echo "  $0 version"
            echo "  $0 check"
            echo "  $0 upgrade"
            echo "  $0 rollback 20261202_143000"
            exit 1
            ;;
    esac
}

# Run main function with all arguments
main "$@"