#!/bin/bash

# SearXNG Configuration Change Detection Script
#
# This script detects configuration changes in SearXNG and provides
# guidance on necessary updates.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../" && pwd)"

# Configuration files
SETTINGS_FILE="$PROJECT_ROOT/docker/searxng/settings.yml"
GOVERNED_SETTINGS_FILE="$PROJECT_ROOT/docker/searxng/settings.governed.yml"
ENV_FILE="$PROJECT_ROOT/.env"

# Color codes
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1"
}

info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# Check if files exist
check_files() {
    info "Checking configuration files..."
    
    if [[ ! -f "$SETTINGS_FILE" ]]; then
        error "Settings file not found: $SETTINGS_FILE"
        exit 1
    fi
    
    if [[ ! -f "$GOVERNED_SETTINGS_FILE" ]]; then
        error "Governed settings file not found: $GOVERNED_SETTINGS_FILE"
        exit 1
    fi
    
    if [[ ! -f "$ENV_FILE" ]]; then
        warning "Environment file not found: $ENV_FILE"
    fi
    
    success "All configuration files found"
}

# Check for required environment variables
check_env_vars() {
    info "Checking environment variables..."
    
    required_vars=("SEARXNG_CONTACT_URL" "SEARXNG_SECRET" "SEARXNG_IMAGE")
    missing_vars=()
    
    for var in "${required_vars[@]}"; do
        if [[ -z "${!var:-}" ]]; then
            missing_vars+=("$var")
        fi
    done
    
    if [[ ${#missing_vars[@]} -gt 0 ]]; then
        warning "Missing required environment variables:"
        for var in "${missing_vars[@]}"; do
            echo "  - $var"
        done
        echo ""
        info "Add these variables to your .env file:"
        for var in "${missing_vars[@]}"; do
            echo "  $var=your_value_here"
        done
    else
        success "All required environment variables are set"
    fi
}

# Check Docker image version
check_docker_image() {
    info "Checking Docker image version..."
    
    # Check if SEARXNG_IMAGE is pinned
    if [[ -n "${SEARXNG_IMAGE:-}" ]]; then
        if [[ "$SEARXNG_IMAGE" == *"@"* ]]; then
            success "Docker image is pinned to specific digest"
        else
            warning "Docker image is not pinned - consider using a specific digest"
            echo "  Current: $SEARXNG_IMAGE"
            echo "  Recommended: searxng/searxng@sha256:specific-digest"
        fi
    else
        warning "SEARXNG_IMAGE not set - using default"
    fi
}

# Check engine configuration
check_engine_config() {
    info "Checking engine configuration..."
    
    # Check for problematic engines
    problematic_engines=("ahmia" "torch" "tor")
    
    if [[ -f "$SETTINGS_FILE" ]]; then
        for engine in "${problematic_engines[@]}"; do
            if grep -q "$engine" "$SETTINGS_FILE"; then
                warning "Potentially problematic engine found: $engine"
                echo "  Consider removing or disabling this engine for security"
            fi
        done
    fi
    
    # Check for contact_url requirements
    if grep -q "contact_url:" "$SETTINGS_FILE" && ! grep -q "\${SEARXNG_CONTACT_URL}" "$SETTINGS_FILE"; then
        warning "Hardcoded contact_url found - should use environment variable"
    fi
}

# Check for configuration drift
check_config_drift() {
    info "Checking for configuration drift..."
    
    if [[ -f "$SETTINGS_FILE" && -f "$GOVERNED_SETTINGS_FILE" ]]; then
        # Compare engine lists
        settings_engines=$(grep "engine:" "$SETTINGS_FILE" | wc -l)
        governed_engines=$(grep "engine:" "$GOVERNED_SETTINGS_FILE" | wc -l)
        
        if [[ "$settings_engines" -ne "$governed_engines" ]]; then
            warning "Engine count differs between settings files"
            echo "  Settings file: $settings_engines engines"
            echo "  Governed file: $governed_engines engines"
        fi
        
        # Check for missing contact_url
        if ! grep -q "contact_url:" "$SETTINGS_FILE"; then
            error "contact_url not found in settings - required for some engines"
        fi
    fi
}

# Generate configuration report
generate_report() {
    info "Generating configuration report..."
    
    local report_file="/tmp/searxng-config-report-$(date +%Y%m%d_%H%M%S).txt"
    
    {
        echo "SearXNG Configuration Report"
        echo "Generated: $(date)"
        echo "========================="
        echo ""
        
        echo "Configuration Files:"
        echo "  Settings: $SETTINGS_FILE"
        echo "  Governed: $GOVERNED_SETTINGS_FILE"
        echo "  Environment: $ENV_FILE"
        echo ""
        
        echo "Environment Variables:"
        if [[ -f "$ENV_FILE" ]]; then
            grep -E "(SEARXNG|SEARCH)" "$ENV_FILE" || echo "  No search-related variables found"
        else
            echo "  Environment file not found"
        fi
        echo ""
        
        echo "Docker Configuration:"
        if [[ -n "${SEARXNG_IMAGE:-}" ]]; then
            echo "  Image: $SEARXNG_IMAGE"
            if [[ "$SEARXNG_IMAGE" == *"@"* ]]; then
                echo "  Status: PINNED"
            else
                echo "  Status: FLOATING"
            fi
        else
            echo "  Image: Not specified"
        fi
        echo ""
        
        echo "Engine Configuration:"
        if [[ -f "$SETTINGS_FILE" ]]; then
            engine_count=$(grep "engine:" "$SETTINGS_FILE" | wc -l)
            echo "  Total engines: $engine_count"
            
            # Check for problematic engines
            for engine in "ahmia" "torch" "tor"; do
                if grep -q "$engine" "$SETTINGS_FILE"; then
                    echo "  ⚠️  Potentially problematic: $engine"
                fi
            done
        fi
        echo ""
        
        echo "Recommendations:"
        echo "  1. Use pinned Docker image for stability"
        echo "  2. Set contact_url via environment variable"
        echo "  3. Review engine list for security considerations"
        echo "  4. Enable rate limiting in production"
        echo "  5. Monitor for configuration drift"
        
    } > "$report_file"
    
    echo "Configuration report generated: $report_file"
}

# Main function
main() {
    echo "SearXNG Configuration Change Detection"
    echo "====================================="
    echo ""
    
    # Run all checks
    check_files
    check_env_vars
    check_docker_image
    check_engine_config
    check_config_drift
    
    echo ""
    success "Configuration check completed"
    
    # Generate report
    generate_report
    
    echo ""
    info "Use the upgrade script (scripts/searxng-upgrade.sh) to update configuration"
}

main "$@"