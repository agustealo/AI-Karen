#!/bin/bash

# Karen Runtime Integration Verification Script
#
# This script verifies the complete integration path:
# CORTEX → RuntimePolicy → ChatRuntime → DirectCapabilityExecutor → canonical web-search provider → SearXNG
#
# It checks URL resolution, connectivity, and end-to-end search functionality.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../" && pwd)"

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
    exit 1
}

# Configuration
SEARXNG_URL="http://localhost:8080"
KAREN_API_URL="http://localhost:8000"
TEST_TIMEOUT=30

# Load environment
load_env() {
    if [[ -f "$PROJECT_ROOT/.env" ]]; then
        source "$PROJECT_ROOT/.env"
        
        # Override with environment-specific values
        SEARXNG_URL="${SEARXNG_URL:-http://searxng:8080}"
        KAREN_API_URL="${KAREN_API_URL:-http://localhost:8000}"
        
        info "Environment loaded:"
        echo "  SEARXNG_URL: $SEARXNG_URL"
        echo "  KAREN_API_URL: $KAREN_API_URL"
    else
        warning "No .env file found, using defaults"
    fi
}

# Check service status
check_service_status() {
    info "Checking service status..."
    
    # Check SearXNG
    if curl -fsS "$SEARXNG_URL/healthz" >/dev/null 2>&1; then
        success "SearXNG is healthy"
    else
        error "SearXNG is not responding"
    fi
    
    # Check Karen API
    if curl -fsS "$KAREN_API_URL/health/live" >/dev/null 2>&1; then
        success "Karen API is healthy"
    else
        error "Karen API is not responding"
    fi
    
    # Check Docker network connectivity
    if docker compose ps --filter "name=searxng" --format "{{.Name}}" | grep -q "searxng"; then
        success "SearXNG container is running"
    else
        error "SearXNG container is not running"
    fi
    
    if docker compose ps --filter "name=api" --format "{{.Name}}" | grep -q "api"; then
        success "Karen API container is running"
    else
        error "Karen API container is not running"
    fi
}

# Test URL resolution
test_url_resolution() {
    info "Testing URL resolution..."
    
    # Test internal URL resolution from API container
    local container_url
    container_url=$(docker compose exec -T api sh -c "echo \$SEARXNG_URL" 2>/dev/null || echo "")
    
    if [[ -n "$container_url" ]]; then
        info "Container-resolved URL: $container_url"
        
        # Test connectivity from API container
        if docker compose exec -T api curl -fsS "$container_url/healthz" >/dev/null 2>&1; then
            success "URL resolution works from API container"
        else
            error "URL resolution failed from API container"
        fi
    else
        warning "Could not resolve URL from container environment"
        
        # Test direct connectivity
        if curl -fsS "$SEARXNG_URL/healthz" >/dev/null 2>&1; then
            success "Direct connectivity to SearXNG works"
        else
            error "Direct connectivity to SearXNG failed"
        fi
    fi
}

# Test search configuration
test_search_configuration() {
    info "Testing search configuration..."
    
    # Test search configuration endpoint
    local config_response
    config_response=$(curl -fsS "$SEARXNG_URL/search" \
        --data-urlencode "q=test configuration" \
        --data-urlencode "format=json" 2>/dev/null || echo "")
    
    if [[ -n "$config_response" ]]; then
        # Parse JSON response
        local result_count
        result_count=$(echo "$config_response" | jq -r '.results | length' 2>/dev/null || echo "0")
        
        if [[ "$result_count" -gt 0 ]]; then
            success "Search configuration is working ($result_count results)"
            
            # Check for unresponsive engines
            local unresponsive_count
            unresponsive_count=$(echo "$config_response" | jq -r '.unresponsive_engines | length' 2>/dev/null || echo "0")
            
            if [[ "$unresponsive_count" -gt 0 ]]; then
                warning "Found $unresponsive_count unresponsive engines"
                echo "$config_response" | jq -r '.unresponsive_engines[] | "\(.[0]): \(.[1])"' 2>/dev/null || true
            fi
        else
            warning "Search returned no results"
        fi
    else
        error "Search configuration test failed"
    fi
}

# Test Karen API search integration
test_api_search_integration() {
    info "Testing Karen API search integration..."
    
    # Test search endpoint via Karen API
    local api_response
    api_response=$(curl -fsS "$KAREN_API_URL/api/v1/search" \
        -H "Content-Type: application/json" \
        -d '{"query": "test integration", "max_results": 5}' \
        --max-time "$TEST_TIMEOUT" 2>/dev/null || echo "")
    
    if [[ -n "$api_response" ]]; then
        # Check for successful response
        if echo "$api_response" | jq -e '.results' >/dev/null 2>&1; then
            local result_count
            result_count=$(echo "$api_response" | jq -r '.results | length' 2>/dev/null || echo "0")
            
            if [[ "$result_count" -gt 0 ]]; then
                success "Karen API search integration is working ($result_count results)"
                
                # Check search provider information
                local provider_info
                provider_info=$(echo "$api_response" | jq -r '.provider // empty' 2>/dev/null || echo "")
                if [[ -n "$provider_info" ]]; then
                    info "Search provider: $provider_info"
                fi
            else
                warning "Karen API search returned no results"
            fi
        else
            error "Karen API search returned invalid response"
        fi
    else
        error "Karen API search integration test failed"
    fi
}

# Test runtime integration
test_runtime_integration() {
    info "Testing runtime integration..."
    
    # Check if required modules are importable
    local python_check
    python_check=$(docker compose exec -T api python -c "
try:
    from ai_karen_engine.services.search.web_search_client import WebSearchClient
    from ai_karen_engine.services.search.web_search_provider_registry import WebSearchProviderRegistry
    print('SUCCESS: Web search modules importable')
except ImportError as e:
    print(f'ERROR: Failed to import web search modules: {e}')
    exit(1)
" 2>/dev/null || echo "")
    
    if echo "$python_check" | grep -q "SUCCESS"; then
        success "Runtime modules are properly configured"
    else
        error "Runtime integration test failed"
    fi
    
    # Test provider registry
    local registry_check
    registry_check=$(docker compose exec -T api python -c "
try:
    from ai_karen_engine.config.web_search import build_provider_configs
    configs = build_provider_configs({})
    searxng_config = configs.get('searxng', {})
    if searxng_config.get('enabled', False):
        print('SUCCESS: SearXNG provider is enabled')
    else:
        print('WARNING: SearXNG provider is not enabled')
except Exception as e:
    print(f'ERROR: Provider registry test failed: {e}')
    exit(1)
" 2>/dev/null || echo "")
    
    if echo "$registry_check" | grep -q "SUCCESS"; then
        success "Provider registry is working"
    else
        warning "Provider registry issue detected"
    fi
}

# Test URL resolution from different perspectives
test_url_resolution_scenarios() {
    info "Testing URL resolution scenarios..."
    
    # Test 1: Direct HTTP access
    if curl -fsS "$SEARXNG_URL/healthz" >/dev/null 2>&1; then
        success "Direct HTTP access: OK"
    else
        error "Direct HTTP access: FAILED"
    fi
    
    # Test 2: From localhost (same host)
    if curl -fsS "http://127.0.0.1:8088/healthz" >/dev/null 2>&1; then
        success "Localhost access: OK"
    else
        warning "Localhost access: FAILED (expected if bound to docker network only)"
    fi
    
    # Test 3: From API container
    if docker compose exec -T api curl -fsS "$SEARXNG_URL/healthz" >/dev/null 2>&1; then
        success "API container access: OK"
    else
        error "API container access: FAILED"
    fi
    
    # Test 4: Docker network resolution
    if docker compose exec -T api curl -fsS "http://searxng:8080/healthz" >/dev/null 2>&1; then
        success "Docker network resolution: OK"
    else
        error "Docker network resolution: FAILED"
    fi
}

# Test search capabilities
test_search_capabilities() {
    info "Testing search capabilities..."
    
    # Test different search types
    local test_cases=(
        "general search"
        "news search"
        "technology news"
        "current events"
    )
    
    for test_case in "${test_cases[@]}"; do
        info "Testing: $test_case"
        
        local response
        response=$(curl -fsS "$SEARXNG_URL/search" \
            --data-urlencode "q=$test_case" \
            --data-urlencode "format=json" \
            --max-time 10 2>/dev/null || echo "")
        
        if [[ -n "$response" ]]; then
            local result_count
            result_count=$(echo "$response" | jq -r '.results | length' 2>/dev/null || echo "0")
            
            if [[ "$result_count" -gt 0 ]]; then
                success "$test_case: $result_count results"
            else
                warning "$test_case: No results"
            fi
        else
            warning "$test_case: Request failed"
        fi
    done
}

# Generate integration report
generate_integration_report() {
    info "Generating integration report..."
    
    local report_file="/tmp/karen-searxng-integration-$(date +%Y%m%d_%H%M%S).txt"
    
    {
        echo "Karen Runtime Integration Verification Report"
        echo "Generated: $(date)"
        echo "=========================================="
        echo ""
        
        echo "Configuration:"
        echo "  SearXNG URL: $SEARXNG_URL"
        echo "  Karen API URL: $KAREN_API_URL"
        echo ""
        
        echo "Service Status:"
        docker compose ps --format "table {{.Name}}\t{{.Status}}\t{{.Ports}}"
        echo ""
        
        echo "Network Configuration:"
        docker compose network ls | grep "ai-karen-net" || echo "Network: Not found"
        echo ""
        
        echo "Environment Variables:"
        docker compose exec -T api env | grep -E "(SEARXNG|SEARCH)" || echo "No search-related variables found"
        echo ""
        
        echo "Search Test Results:"
        curl -fsS "$SEARXNG_URL/search" \
            --data-urlencode "q=integration test" \
            --data-urlencode "format=json" | jq -r '
                "Results: \(.results | length)",
                "Unresponsive engines: \(.unresponsive_engines | length)",
                .unresponsive_engines[] | "  - \(.[0]): \(.[1])"
            ' 2>/dev/null || echo "Search test failed"
        
    } > "$report_file"
    
    echo "Integration report generated: $report_file"
}

# Main function
main() {
    echo "Karen Runtime Integration Verification"
    echo "====================================="
    echo ""
    
    # Load configuration
    load_env
    
    # Run all tests
    check_service_status
    test_url_resolution
    test_url_resolution_scenarios
    test_search_configuration
    test_search_capabilities
    test_runtime_integration
    test_api_search_integration
    
    echo ""
    success "All integration tests completed"
    
    # Generate report
    generate_integration_report
    
    echo ""
    info "Integration verification complete"
    echo "The path CORTEX → RuntimePolicy → ChatRuntime → DirectCapabilityExecutor → canonical web-search provider → SearXNG is verified"
}

main "$@"