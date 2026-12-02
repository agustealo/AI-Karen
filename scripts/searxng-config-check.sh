#!/bin/bash

# SearXNG Configuration Change Detection
#
# This script monitors SearXNG configuration changes and provides
# analysis of potential impacts on search functionality.
#
# Usage: ./scripts/searxng-config-check.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../" && pwd)"
SEARXNG_DIR="$PROJECT_ROOT/docker/searxng"
COMPOSE_FILE="$PROJECT_ROOT/docker-compose.yml"
ENV_FILE="$PROJECT_ROOT/.env"

# Configuration templates for comparison
declare -A ENGINES_REQUIRED_CONTACT=(
    ["wikipedia"]="true"
    ["wikidata"]="true"
    ["openstreetmap"]="true"
)

declare -A ENGINES_RECOMMENDED_REMOVE=(
    ["ahmia"]="true"
    ["torch"]="true"
)

# Color codes
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1"
}

error() {
    echo -e "${RED}[ERROR]${NC} $1"
    exit 1
}

info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

# Check if SearXNG is running
check_service_status() {
    if ! docker compose ps --filter "name=searxng" --format "{{.Status}}" | grep -q "running\|healthy"; then
        warning "SearXNG service is not running"
        return 1
    fi
    success "SearXNG service is running"
    return 0
}

# Validate required configuration
validate_required_config() {
    info "Validating required configuration..."
    
    local missing_vars=()
    
    # Check for required environment variables
    if ! grep -q "^SEARXNG_CONTACT_URL=" "$ENV_FILE"; then
        missing_vars+=("SEARXNG_CONTACT_URL")
    fi
    
    if ! grep -q "^SEARXNG_SECRET=" "$ENV_FILE"; then
        missing_vars+=("SEARXNG_SECRET")
    fi
    
    if [[ ${#missing_vars[@]} -gt 0 ]]; then
        error "Missing required configuration variables: ${missing_vars[*]}"
        return 1
    fi
    
    success "All required configuration variables are present"
    return 0
}

# Check engine configuration
check_engine_configuration() {
    info "Checking engine configuration..."
    
    local settings_file="$SEARXNG_DIR/settings.yml"
    if [[ ! -f "$settings_file" ]]; then
        error "SearXNG settings file not found: $settings_file"
    fi
    
    # Check for removed engines
    local engines_to_remove=()
    for engine in "${!ENGINES_RECOMMENDED_REMOVE[@]}"; do
        if grep -q "$engine" "$settings_file"; then
            engines_to_remove+=("$engine")
        fi
    done
    
    if [[ ${#engines_to_remove[@]} -gt 0 ]]; then
        warning "Recommended engines for removal found: ${engines_to_remove[*]}"
        info "These engines may cause registration failures and are not needed for general search"
    fi
    
    # Check for use_default_settings configuration
    if grep -q "use_default_settings: true" "$settings_file"; then
        warning "Using default settings - this may include problematic engines"
        info "Consider using selective engine removal"
    fi
    
    return 0
}

# Test search functionality
test_search_functionality() {
    info "Testing search functionality..."
    
    if ! check_service_status; then
        warning "Skipping search tests - service not running"
        return 0
    fi
    
    # Test basic search
    if ! curl -fsS "http://localhost:8088/healthz" >/dev/null; then
        error "Health check failed"
    fi
    
    # Test search response
    local search_result
    search_result=$(curl -fsSG "http://localhost:8088/search" \
        --data-urlencode "q=test configuration" \
        --data-urlencode "format=json" 2>/dev/null || echo "")
    
    if [[ -z "$search_result" ]]; then
        error "Search functionality test failed - no response"
    fi
    
    # Parse response
    local result_count
    result_count=$(echo "$search_result" | jq -r '.results | length' 2>/dev/null || echo "0")
    
    if [[ "$result_count" -eq 0 ]]; then
        warning "Search returned no results"
    else
        success "Search returned $result_count results"
    fi
    
    # Check for unresponsive engines
    local unresponsive_count
    unresponsive_count=$(echo "$search_result" | jq -r '.unresponsive_engines | length' 2>/dev/null || echo "0")
    
    if [[ "$unresponsive_count" -gt 0 ]]; then
        warning "Found $unresponsive_count unresponsive engines:"
        echo "$search_result" | jq -r '.unresponsive_engines[] | "\(.[0]): \(.[1])"' 2>/dev/null || true
    fi
    
    return 0
}

# Validate image configuration
validate_image_config() {
    info "Validating Docker image configuration..."
    
    if ! grep -q "^SEARXNG_IMAGE=" "$ENV_FILE"; then
        warning "SEARXNG_IMAGE not configured - using floating tag"
        return 1
    fi
    
    local current_image
    current_image=$(grep "^SEARXNG_IMAGE=" "$ENV_FILE" | cut -d'=' -f2)
    
    if [[ "$current_image" == *":latest" ]]; then
        warning "Using floating 'latest' tag - upgrade recommended"
        info "Current: $current_image"
        return 1
    fi
    
    if [[ "$current_image" == *"@"* ]]; then
        success "Using pinned image: $current_image"
        return 0
    fi
    
    warning "Image not properly pinned: $current_image"
    return 1
}

# Check for configuration drift
check_config_drift() {
    info "Checking for configuration drift..."
    
    # Check if running image matches configured image
    if ! check_service_status; then
        return 0
    fi
    
    local configured_image
    configured_image=$(grep "^SEARXNG_IMAGE=" "$ENV_FILE" | cut -d'=' -f2)
    
    local running_image
    running_image=$(docker inspect ai-karen-searxng --format='{{.Config.Image}}' 2>/dev/null || echo "")
    
    if [[ "$configured_image" != "$running_image" ]]; then
        warning "Configuration drift detected:"
        echo "  Configured: $configured_image"
        echo "  Running: $running_image"
        info "Run 'docker compose up -d --no-deps --force-recreate searxng' to apply changes"
        return 1
    fi
    
    success "No configuration drift detected"
    return 0
}

# Generate configuration report
generate_report() {
    info "Generating configuration report..."
    
    local report_file="/tmp/searxng-config-report-$(date +%Y%m%d_%H%M%S).txt"
    
    {
        echo "SearXNG Configuration Report"
        echo "Generated: $(date)"
        echo "================================"
        echo ""
        
        echo "Service Status:"
        docker compose ps --filter "name=searxng" --format "table {{.Name}}\t{{.Status}}\t{{.Ports}}"
        echo ""
        
        echo "Configuration Variables:"
        grep "^SEARXNG_" "$ENV_FILE" | sort
        echo ""
        
        echo "Settings File:"
        cat "$SEARXNG_DIR/settings.yml"
        echo ""
        
        echo "Search Test Results:"
        curl -fsSG "http://localhost:8088/search" \
            --data-urlencode "q=test report" \
            --data-urlencode "format=json" | jq -r '
                "Results: \(.results | length)",
                "Unresponsive engines: \(.unresponsive_engines | length)",
                .unresponsive_engines[] | "  - \(.[0]): \(.[1])"
            ' 2>/dev/null || echo "Search test failed"
        
    } > "$report_file"
    
    echo "Report generated: $report_file"
    return 0
}

# Main function
main() {
    echo "SearXNG Configuration Change Detection"
    echo "====================================="
    echo ""
    
    local all_passed=true
    
    # Run all checks
    validate_required_config || all_passed=false
    check_engine_configuration || all_passed=false
    validate_image_config || all_passed=false
    check_config_drift || all_passed=false
    test_search_functionality || all_passed=false
    
    echo ""
    if [[ "$all_passed" == "true" ]]; then
        success "All checks passed - configuration is healthy"
        generate_report
        exit 0
    else
        warning "Some checks failed - review the issues above"
        echo ""
        info "Recommended actions:"
        echo "1. Fix any missing required configuration"
        echo "2. Remove problematic engines if present"
        echo "3. Pin the Docker image to a specific digest"
        echo "4. Recreate the container if there's configuration drift"
        echo "5. Run './scripts/searxng-upgrade.sh upgrade' if using floating tags"
        exit 1
    fi
}

main "$@"