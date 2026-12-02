#!/usr/bin/env python3
"""
SearXNG Engine Governance Validator

This script validates SearXNG engine configuration against governance rules.
"""

import yaml
import json
import sys
import os
from pathlib import Path
from typing import Dict, List, Any, Optional
from dataclasses import dataclass
from urllib.parse import urlparse

@dataclass
class EngineValidationResult:
    """Represents an engine validation result"""
    engine_name: str
    valid: bool
    issues: List[str]
    warnings: List[str]

class SearXNGEngineGovernance:
    """Validator for SearXNG engine configuration"""
    
    def __init__(self, settings_file: str, governed_file: str):
        self.settings_file = Path(settings_file)
        self.governed_file = Path(governed_file)
        self.results: List[EngineValidationResult] = []
        
        # Governance rules
        self.required_engines = [
            "wikipedia",
            "wikidata",
            "openstreetmap",
            "bing news",
            "reuters"
        ]
        
        self.problematic_engines = [
            "ahmia",
            "torch",
            "tor"
        ]
        
        self.max_timeout = 10.0
        self.min_timeout = 1.0
        
    def load_settings(self) -> Dict[str, Any]:
        """Load settings from YAML file"""
        try:
            with open(self.settings_file, 'r') as f:
                return yaml.safe_load(f)
        except Exception as e:
            raise Exception(f"Failed to load settings: {e}")
    
    def load_governed_settings(self) -> Dict[str, Any]:
        """Load governed settings from YAML file"""
        try:
            with open(self.governed_file, 'r') as f:
                return yaml.safe_load(f)
        except Exception as e:
            raise Exception(f"Failed to load governed settings: {e}")
    
    def validate_engine_config(self, engine_name: str, engine_config: Dict[str, Any]) -> EngineValidationResult:
        """Validate individual engine configuration"""
        issues = []
        warnings = []
        
        # Check if engine is enabled
        if not engine_config.get('enable_http', True):
            issues.append(f"Engine is disabled")
        
        # Check timeout settings
        timeout = engine_config.get('timeout', 0)
        if timeout > self.max_timeout:
            issues.append(f"Timeout ({timeout}s) exceeds maximum allowed ({self.max_timeout}s)")
        elif timeout < self.min_timeout:
            warnings.append(f"Timeout ({timeout}s) is below recommended minimum ({self.min_timeout}s)")
        
        # Check number of results
        num_results = engine_config.get('number_of_results', 0)
        if num_results <= 0:
            warnings.append(f"Number of results ({num_results}) is not set")
        elif num_results > 10:
            warnings.append(f"Number of results ({num_results}) is high")
        
        # Check contact_url requirement for specific engines
        contact_url_required = engine_name in self.required_engines
        if contact_url_required:
            contact_url = engine_config.get('contact_url', '')
            if not contact_url:
                issues.append("Contact URL is required for this engine")
            elif not self._validate_contact_url(contact_url):
                warnings.append("Contact URL format appears invalid")
        
        # Check for problematic engines
        if engine_name in self.problematic_engines:
            warnings.append(f"Engine {engine_name} may have security concerns")
        
        return EngineValidationResult(
            engine_name=engine_name,
            valid=len(issues) == 0,
            issues=issues,
            warnings=warnings
        )
    
    def _validate_contact_url(self, url: str) -> bool:
        """Validate contact URL format"""
        if not url:
            return False
        
        # Check if it's a mailto URL
        if url.startswith('mailto:'):
            email = url[7:]  # Remove 'mailto:'
            return '@' in email and '.' in email.split('@')[1]
        
        # Check if it's a valid HTTP/HTTPS URL
        try:
            parsed = urlparse(url)
            return parsed.scheme in ['http', 'https'] and parsed.netloc
        except:
            return False
    
    def validate_engine_categories(self, engines_config: Dict[str, Any]) -> List[str]:
        """Validate engine category configuration"""
        issues = []
        
        # Check for required categories
        required_categories = ['general', 'news']
        categories = set()
        
        for engine_name, engine_config in engines_config.items():
            if isinstance(engine_config, dict):
                engine_categories = engine_config.get('categories', [])
                if isinstance(engine_categories, list):
                    categories.update(engine_categories)
        
        for category in required_categories:
            if category not in categories:
                issues.append(f"Required category '{category}' not found in any engine")
        
        return issues
    
    def validate_settings_structure(self, settings: Dict[str, Any]) -> List[str]:
        """Validate overall settings structure"""
        issues = []
        
        # Check required top-level keys
        required_keys = ['server', 'search', 'engines']
        for key in required_keys:
            if key not in settings:
                issues.append(f"Required top-level key '{key}' missing")
        
        # Check server configuration
        if 'server' in settings:
            server_config = settings['server']
            if isinstance(server_config, dict):
                if 'port' not in server_config:
                    issues.append("Server port not configured")
                if 'secret_key' not in server_config:
                    issues.append("Server secret key not configured")
        
        # Check search configuration
        if 'search' in settings:
            search_config = settings['search']
            if isinstance(search_config, dict):
                if 'format' not in search_config:
                    issues.append("Search format not configured")
        
        return issues
    
    def run_validation(self) -> List[EngineValidationResult]:
        """Run complete validation"""
        self.results = []
        
        try:
            settings = self.load_settings()
            governed_settings = self.load_governed_settings()
        except Exception as e:
            print(f"Error loading configuration: {e}")
            return self.results
        
        # Validate settings structure
        structure_issues = self.validate_settings_structure(settings)
        if structure_issues:
            print("Settings structure issues:")
            for issue in structure_issues:
                print(f"  - {issue}")
        
        # Validate engine categories
        category_issues = self.validate_engine_categories(settings.get('engines', {}))
        if category_issues:
            print("Engine category issues:")
            for issue in category_issues:
                print(f"  - {issue}")
        
        # Validate individual engines
        engines_config = settings.get('engines', {})
        for engine_name, engine_config in engines_config.items():
            if isinstance(engine_config, dict):
                result = self.validate_engine_config(engine_name, engine_config)
                self.results.append(result)
        
        return self.results
    
    def generate_report(self) -> str:
        """Generate validation report"""
        report = []
        report.append("SearXNG Engine Governance Validation Report")
        report.append("=" * 50)
        report.append("")
        
        # Summary
        total_engines = len(self.results)
        valid_engines = sum(1 for r in self.results if r.valid)
        invalid_engines = total_engines - valid_engines
        
        report.append(f"Summary:")
        report.append(f"  Total Engines: {total_engines}")
        report.append(f"  Valid Engines: {valid_engines}")
        report.append(f"  Invalid Engines: {invalid_engines}")
        report.append("")
        
        # Engine details
        for result in self.results:
            status = "✓ VALID" if result.valid else "✗ INVALID"
            report.append(f"{status} {result.engine_name}")
            
            if result.issues:
                report.append("  Issues:")
                for issue in result.issues:
                    report.append(f"    - {issue}")
            
            if result.warnings:
                report.append("  Warnings:")
                for warning in result.warnings:
                    report.append(f"    - {warning}")
            
            report.append("")
        
        # Recommendations
        if invalid_engines > 0:
            report.append("Recommendations:")
            report.append("  1. Fix all issues marked as 'INVALID'")
            report.append("  2. Review warnings for potential improvements")
            report.append("  3. Use governed settings as reference: settings.governed.yml")
        
        return "\n".join(report)

def main():
    """Main function"""
    if len(sys.argv) != 3:
        print("Usage: python scripts/searxng_engine_governance.py <settings_file> <governed_file>")
        sys.exit(1)
    
    settings_file = sys.argv[1]
    governed_file = sys.argv[2]
    
    if not os.path.exists(settings_file):
        print(f"Settings file not found: {settings_file}")
        sys.exit(1)
    
    if not os.path.exists(governed_file):
        print(f"Governed settings file not found: {governed_file}")
        sys.exit(1)
    
    validator = SearXNGEngineGovernance(settings_file, governed_file)
    results = validator.run_validation()
    
    report = validator.generate_report()
    print(report)
    
    # Return appropriate exit code
    if any(not r.valid for r in results):
        sys.exit(1)
    else:
        sys.exit(0)

if __name__ == "__main__":
    main()