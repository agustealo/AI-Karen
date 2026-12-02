#!/usr/bin/env python3
"""
SearXNG Engine Governance Validator

This script validates the SearXNG engine configuration against governance
requirements and ensures compliance with Karen's consumer research needs.

Usage: python scripts/searxng_engine_governance.py
"""

import os
import sys
import yaml
import json
import logging
from pathlib import Path
from typing import Dict, List, Set, Any
from dataclasses import dataclass
from urllib.parse import urlparse

# Setup logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

@dataclass
class EngineGovernanceRule:
    """Represents an engine governance rule"""
    name: str
    description: str
    required: bool = False
    allowed_categories: List[str] = None
    max_timeout: float = None
    requires_contact: bool = False
    blocked: bool = False

class EngineGovernanceValidator:
    """Validates SearXNG engine configuration against governance rules"""
    
    def __init__(self, project_root: str):
        self.project_root = Path(project_root)
        self.searxng_dir = self.project_root / "docker" / "searxng"
        self.settings_file = self.searxng_dir / "settings.yml"
        self.governed_settings_file = self.searxng_dir / "settings.governed.yml"
        self.env_file = self.project_root / ".env"
        
        # Engine governance rules
        self.governance_rules = {
            "wikipedia": EngineGovernanceRule(
                name="wikipedia",
                description="General knowledge encyclopedia",
                required=True,
                requires_contact=True,
                allowed_categories=["general", "science"]
            ),
            "wikidata": EngineGovernanceRule(
                name="wikidata",
                description="Structured knowledge base",
                required=True,
                requires_contact=True,
                allowed_categories=["general", "science"]
            ),
            "openstreetmap": EngineGovernanceRule(
                name="openstreetmap",
                description="Map and location data",
                required=True,
                requires_contact=True,
                allowed_categories=["general"]
            ),
            "bing news": EngineGovernanceRule(
                name="bing news",
                description="News search engine",
                required=True,
                allowed_categories=["news"]
            ),
            "reuters": EngineGovernanceRule(
                name="reuters",
                description="News agency",
                required=True,
                allowed_categories=["news"]
            ),
            "independent": EngineGovernanceRule(
                name="independent",
                description="Independent news source",
                required=True,
                allowed_categories=["news"]
            ),
            "reddit": EngineGovernanceRule(
                name="reddit",
                description="Discussion forum",
                required=True,
                allowed_categories=["general"]
            ),
            "stackoverflow": EngineGovernanceRule(
                name="stackoverflow",
                description="Technical Q&A",
                required=True,
                allowed_categories=["it", "science"]
            ),
        }
        
        # Blocked engines (should not be present)
        self.blocked_engines = {
            "ahmia": "Dark web search - not suitable for consumer research",
            "torch": "Academic search - not needed for general consumer use",
            "yandex": "Russian search engine - privacy concerns",
            "google": "Google Search - privacy concerns and potential blocking",
            "duckduckgo": "Often blocked by CAPTCHA in automated environments",
        }
        
        # Required contact URL for certain engines
        self.engines_requiring_contact = {
            "wikipedia", "wikidata", "openstreetmap"
        }
    
    def load_settings(self) -> Dict[str, Any]:
        """Load SearXNG settings file"""
        try:
            with open(self.settings_file, 'r') as f:
                return yaml.safe_load(f)
        except FileNotFoundError:
            logger.error(f"Settings file not found: {self.settings_file}")
            return {}
        except yaml.YAMLError as e:
            logger.error(f"Error parsing settings file: {e}")
            return {}
    
    def load_env_config(self) -> Dict[str, str]:
        """Load environment configuration"""
        env_config = {}
        if self.env_file.exists():
            with open(self.env_file, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, value = line.split('=', 1)
                        env_config[key.strip()] = value.strip()
        return env_config
    
    def validate_contact_url(self) -> bool:
        """Validate that required contact URL is configured"""
        env_config = self.load_env_config()
        
        if "SEARXNG_CONTACT_URL" not in env_config:
            logger.error("Missing required SEARXNG_CONTACT_URL environment variable")
            return False
        
        contact_url = env_config["SEARXNG_CONTACT_URL"]
        if not contact_url:
            logger.error("SEARXNG_CONTACT_URL is empty")
            return False
        
        # Validate URL format
        if contact_url.startswith("mailto:"):
            # Email format
            email = contact_url[7:]  # Remove 'mailto:'
            if "@" not in email or "." not in email:
                logger.error(f"Invalid email format in contact URL: {email}")
                return False
        elif contact_url.startswith("http"):
            # HTTP URL format
            try:
                parsed = urlparse(contact_url)
                if not parsed.netloc:
                    logger.error(f"Invalid HTTP URL format: {contact_url}")
                    return False
            except Exception as e:
                logger.error(f"Error parsing contact URL: {e}")
                return False
        else:
            logger.error(f"Unsupported contact URL format: {contact_url}")
            return False
        
        logger.info(f"Contact URL validation passed: {contact_url}")
        return True
    
    def validate_engine_configuration(self, settings: Dict[str, Any]) -> List[str]:
        """Validate engine configuration against governance rules"""
        issues = []
        
        # Check use_default_settings configuration
        use_default = settings.get("use_default_settings", {})
        if isinstance(use_default, dict) and "engines" in use_default:
            remove_engines = use_default.get("engines", {}).get("remove", [])
            
            # Check for blocked engines
            for engine in remove_engines:
                if engine in self.blocked_engines:
                    issues.append(f"Good: Blocked engine '{engine}' removed: {self.blocked_engines[engine]}")
                else:
                    issues.append(f"Warning: Engine '{engine}' removed but not in blocked list")
        
        # Check individual engine configurations
        engines = settings.get("engines", {})
        
        for engine_name, engine_config in engines.items():
            if isinstance(engine_config, dict):
                # Check if engine is in governance rules
                if engine_name in self.governance_rules:
                    rule = self.governance_rules[engine_name]
                    
                    # Check if engine is enabled
                    if not engine_config.get("enabled", False):
                        issues.append(f"Warning: Required engine '{engine_name}' is disabled")
                    
                    # Check timeout
                    if rule.max_timeout and engine_config.get("timeout", 0) > rule.max_timeout:
                        issues.append(f"Warning: Engine '{engine_name}' timeout too high: {engine_config.get('timeout')}")
                    
                    # Check allowed categories
                    if rule.allowed_categories:
                        engine_categories = engine_config.get("categories", [])
                        if not any(cat in rule.allowed_categories for cat in engine_categories):
                            issues.append(f"Warning: Engine '{engine_name}' not in allowed categories: {engine_categories}")
                
                # Check for engines that require contact URL
                if engine_name in self.engines_requiring_contact:
                    if not engine_config.get("enabled", False):
                        issues.append(f"Warning: Engine requiring contact URL '{engine_name}' is disabled")
        
        return issues
    
    def validate_categories(self, settings: Dict[str, Any]) -> List[str]:
        """Validate category configuration"""
        issues = []
        categories = settings.get("categories", {})
        
        # Check for required categories
        required_categories = ["general", "news", "it", "science"]
        for category in required_categories:
            if not categories.get(category, {}).get("enabled", False):
                issues.append(f"Warning: Required category '{category}' is disabled")
        
        return issues
    
    def validate_search_formats(self, settings: Dict[str, Any]) -> List[str]:
        """Validate search format configuration"""
        issues = []
        search_config = settings.get("search", {})
        formats = search_config.get("formats", [])
        
        if "json" not in formats:
            issues.append("Error: JSON format is required for Karen integration")
        
        return issues
    
    def validate_server_config(self, settings: Dict[str, Any]) -> List[str]:
        """Validate server configuration"""
        issues = []
        server_config = settings.get("server", {})
        
        # Check limiter configuration
        if server_config.get("limiter", None) is not None:
            issues.append("Warning: Limiter is enabled - may cause issues in local deployment")
        
        return issues
    
    def perform_validation(self) -> Dict[str, Any]:
        """Perform complete validation"""
        logger.info("Starting SearXNG engine governance validation")
        
        results = {
            "valid": True,
            "issues": [],
            "recommendations": [],
            "engine_status": {},
            "contact_validation": False,
            "settings_loaded": False
        }
        
        # Load settings
        settings = self.load_settings()
        if not settings:
            results["valid"] = False
            results["issues"].append("Failed to load settings file")
            return results
        
        results["settings_loaded"] = True
        
        # Validate contact URL
        if not self.validate_contact_url():
            results["valid"] = False
            results["issues"].append("Contact URL validation failed")
        
        # Validate engine configuration
        engine_issues = self.validate_engine_configuration(settings)
        results["issues"].extend(engine_issues)
        
        # Validate categories
        category_issues = self.validate_categories(settings)
        results["issues"].extend(category_issues)
        
        # Validate search formats
        format_issues = self.validate_search_formats(settings)
        results["issues"].extend(format_issues)
        
        # Validate server configuration
        server_issues = self.validate_server_config(settings)
        results["issues"].extend(server_issues)
        
        # Analyze engine status
        engines = settings.get("engines", {})
        for engine_name, engine_config in engines.items():
            if isinstance(engine_config, dict):
                results["engine_status"][engine_name] = {
                    "enabled": engine_config.get("enabled", False),
                    "timeout": engine_config.get("timeout", 0),
                    "categories": engine_config.get("categories", [])
                }
        
        # Generate recommendations
        if results["valid"]:
            results["recommendations"].append("Configuration meets governance requirements")
        else:
            results["recommendations"].append("Fix the issues above to meet governance requirements")
        
        # Add general recommendations
        if not self.settings_file.exists():
            results["recommendations"].append("Create settings.yml from settings.governed.yml template")
        
        return results
    
    def generate_report(self, results: Dict[str, Any]) -> str:
        """Generate validation report"""
        report = []
        report.append("SearXNG Engine Governance Validation Report")
        report.append("=" * 50)
        report.append("")
        
        # Overall status
        status = "PASS" if results["valid"] else "FAIL"
        color = "\033[92m" if results["valid"] else "\033[91m"  # Green or Red
        report.append(f"Overall Status: {color}{status}\033[0m")
        report.append("")
        
        # Contact URL validation
        if results["contact_validation"]:
            report.append("✓ Contact URL: Valid")
        else:
            report.append("✗ Contact URL: Invalid or missing")
        report.append("")
        
        # Engine status
        report.append("Engine Status:")
        for engine_name, status_info in results["engine_status"].items():
            status_icon = "✓" if status_info["enabled"] else "✗"
            report.append(f"  {status_icon} {engine_name}: {'enabled' if status_info['enabled'] else 'disabled'}")
        report.append("")
        
        # Issues
        if results["issues"]:
            report.append("Issues Found:")
            for issue in results["issues"]:
                report.append(f"  - {issue}")
            report.append("")
        
        # Recommendations
        if results["recommendations"]:
            report.append("Recommendations:")
            for rec in results["recommendations"]:
                report.append(f"  - {rec}")
        
        return "\n".join(report)

def main():
    """Main function"""
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    
    validator = EngineGovernanceValidator(project_root)
    results = validator.perform_validation()
    
    # Generate and print report
    report = validator.generate_report(results)
    print(report)
    
    # Return appropriate exit code
    sys.exit(0 if results["valid"] else 1)

if __name__ == "__main__":
    main()